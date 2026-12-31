"""10WH PR #2：真实本地 TLS 1.3 Mock HTTPS 下载性能、连接复用、容错降级与安全门禁验证。"""

from contextlib import ExitStack
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from unittest.mock import patch

import pytest

from translation import download as tr_download, package as tr_package, transport as tr_transport
from translation.cache import PART, open_cache
from update import client as up_client
from update.manifest import GITHUB_HOSTS


def _find_openssl():
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Git\usr\bin\openssl.exe",
        r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe",
        r"C:\Program Files\OpenSSL\bin\openssl.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError("未找到 openssl 可执行文件")


@pytest.fixture(scope="module")
def tls_cert(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tls-cert")
    cert = folder / "cert.pem"
    key = folder / "key.pem"
    subprocess.run(
        [
            _find_openssl(), "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert),
            "-days", "1", "-nodes", "-subj", "/CN=mock.local",
            "-addext",
            "subjectAltName=DNS:downloads.clayclay.cc,DNS:github.com,"
            "DNS:objects.githubusercontent.com,DNS:release-assets.githubusercontent.com,IP:127.0.0.1",
        ],
        check=True, capture_output=True,
    )
    return cert, key


class _MockTLSServer:
    """支持 HTTP/1.1 Keep-Alive、RTT、302 签名过期、10% 故障、队头卡顿与代理超时的真实 TLS 服务端。"""

    def __init__(
        self, cert, key, body, *, rtt_s=0.0, redirect_targets=None,
        expire_on_chunk=None, expire_status=403, fault_period=0,
        stall_offset=None, stall_s=0.0, timeout_over=None, timeout_after_offset=0,
    ):
        self.body = memoryview(body)
        self.rtt_s = rtt_s
        self.redirect_targets = list(redirect_targets or [])
        self.expire_on_chunk = expire_on_chunk
        self.expire_status = expire_status
        self.fault_period = fault_period
        self.stall_offset = stall_offset
        self.stall_s = stall_s
        self.timeout_over = timeout_over
        self.timeout_after_offset = timeout_after_offset

        self.lock = threading.Lock()
        self.conns = 0
        self.reqs = 0
        self.github_reqs = 0
        self.data_reqs = 0
        self.faults = 0
        self.faulted_offsets = set()
        self.expired_once = False
        self.stalled_once = False
        self.stall_entered = threading.Event()
        self.requests_during_stall = 0
        self.stall_active = False
        self.range_lengths = []
        self.conn_events = {}
        self._start(cert, key)

    def _start(self, cert, key):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                return

            def setup(self):
                if srv.rtt_s:
                    time.sleep(srv.rtt_s * 2.0)
                super().setup()
                with srv.lock:
                    srv.conns += 1
                    self._conn_id = srv.conns
                    srv.conn_events[self._conn_id] = []

            def _record(self, event):
                with srv.lock:
                    srv.conn_events[self._conn_id].append(event)

            def do_GET(self):
                if srv.rtt_s:
                    time.sleep(srv.rtt_s)
                with srv.lock:
                    srv.reqs += 1

                if srv.redirect_targets and self.path.startswith("/Clayprocess/"):
                    with srv.lock:
                        srv.github_reqs += 1
                        idx = min(srv.github_reqs - 1, len(srv.redirect_targets) - 1)
                        target = srv.redirect_targets[idx]
                    self._record("302")
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                hdr = self.headers.get("Range")
                if hdr:
                    match = re.fullmatch(r"bytes=(\d+)-(\d*)", hdr)
                    start = int(match[1])
                    end = int(match[2]) if match[2] else len(srv.body) - 1
                else:
                    start, end = 0, len(srv.body) - 1
                length = end - start + 1

                with srv.lock:
                    srv.data_reqs += 1
                    data_idx = srv.data_reqs
                    srv.range_lengths.append(length)
                    if srv.stall_active and start != srv.stall_offset:
                        srv.requests_during_stall += 1

                if (srv.expire_on_chunk is not None and data_idx >= srv.expire_on_chunk
                        and "sig=old" in self.path):
                    with srv.lock:
                        srv.expired_once = True
                    self._record(f"expired-{srv.expire_status}")
                    self.send_response(srv.expire_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                if srv.timeout_over is not None and start >= srv.timeout_after_offset and length > srv.timeout_over:
                    self._record("timeout")
                    time.sleep(0.45)
                    self.close_connection = True
                    return

                if srv.stall_offset is not None and start == srv.stall_offset:
                    do_stall = False
                    with srv.lock:
                        if not srv.stalled_once:
                            srv.stalled_once = True
                            srv.stall_active = True
                            do_stall = True
                    if do_stall:
                        srv.stall_entered.set()
                        time.sleep(srv.stall_s)
                        with srv.lock:
                            srv.stall_active = False

                if srv.fault_period and data_idx % srv.fault_period == 0:
                    fnum = 0
                    with srv.lock:
                        if start not in srv.faulted_offsets:
                            srv.faulted_offsets.add(start)
                            srv.faults += 1
                            fnum = srv.faults
                    if fnum:
                        if fnum % 3 == 1:
                            self._record("503")
                            self.send_response(503)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        if fnum % 3 == 2:
                            self._record("range-mismatch")
                            self.send_response(206)
                            self.send_header("Content-Type", "application/zip")
                            self.send_header("ETag", '"v1"')
                            self.send_header("Content-Range", f"bytes {start + 1}-{end + 1}/{len(srv.body)}")
                            self.send_header("Content-Length", str(length))
                            self.end_headers()
                            try:
                                self.wfile.write(srv.body[start:end + 1])
                                self.wfile.flush()
                            except OSError:
                                pass
                            return
                        self._record("eof")
                        self.send_response(206)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("ETag", '"v1"')
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(srv.body)}")
                        self.send_header("Content-Length", str(length))
                        self.end_headers()
                        try:
                            self.wfile.write(srv.body[start:start + min(1024, length // 2)])
                            self.wfile.flush()
                        except OSError:
                            pass
                        self.close_connection = True
                        return

                data = srv.body[start:end + 1]
                self._record("206")
                self.send_response(206)
                self.send_header("Content-Type", "application/zip")
                self.send_header("ETag", '"v1"')
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(srv.body)}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except OSError:
                    self.close_connection = True

        class TLSServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = TLSServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _run_update(tmp_path, cert, srv, body, digest, url, *, timeout=None):
    real_ctx = ssl.create_default_context
    real_conn = socket.create_connection
    ctx_count = 0

    def fake_ctx(*args, **kwargs):
        nonlocal ctx_count
        ctx_count += 1
        return real_ctx(cafile=str(cert))

    def fake_conn(address, *args, **kwargs):
        return real_conn(("127.0.0.1", srv.port), *args, **kwargs)

    archive = tmp_path / "layer.zip"
    layer = {"url": url, "size": len(body), "sha256": digest}
    with ExitStack() as stack:
        stack.enter_context(patch("urllib.request.getproxies", return_value={}))
        stack.enter_context(patch("ssl.create_default_context", side_effect=fake_ctx))
        stack.enter_context(patch("http.client._create_https_context", side_effect=fake_ctx))
        stack.enter_context(patch("socket.create_connection", side_effect=fake_conn))
        stack.enter_context(patch.object(up_client, "RETRY_BACKOFF", 0))
        if timeout is not None:
            stack.enter_context(patch.object(up_client, "CHUNK_TIMEOUT", timeout))
        up_client._fetch_archive(layer, archive, None)
    assert sha256(archive.read_bytes()).hexdigest() == digest
    return ctx_count


def _run_translation(tmp_path, cert, srv, body, digest, url, hosts, *, timeout=None, count_verify=False):
    real_ctx = ssl.create_default_context
    ctx_count = 0

    def fake_ctx(*args, **kwargs):
        nonlocal ctx_count
        ctx_count += 1
        return real_ctx(cafile=str(cert))

    local_addr = socket.getaddrinfo("127.0.0.1", srv.port, type=socket.SOCK_STREAM)
    root = tmp_path / "translation"
    root.mkdir(exist_ok=True)
    verify_calls = 0
    with ExitStack() as stack:
        stack.enter_context(patch("urllib.request.getproxies", return_value={}))
        stack.enter_context(patch("ssl.create_default_context", side_effect=fake_ctx))
        stack.enter_context(patch("socket.getaddrinfo", return_value=local_addr))
        stack.enter_context(patch.object(tr_package, "ARCHIVE_BYTES", len(body)))
        stack.enter_context(patch.object(tr_package, "ARCHIVE_SHA256", digest))
        stack.enter_context(patch.object(tr_download, "_BACKOFF", 0))
        if timeout is not None:
            stack.enter_context(patch.object(tr_transport, "_HEADER_TIMEOUT", timeout))
            stack.enter_context(patch.object(tr_download, "_READ_TIMEOUT", timeout))
        with open_cache(root, writable=True, create=True) as cache:
            if count_verify:
                orig_verify = cache.verify

                def counted():
                    nonlocal verify_calls
                    verify_calls += 1
                    return orig_verify()

                cache.verify = counted
            tr_download._transfer(cache, None, None, (url, hosts), "perf")
            stream = cache.files[PART]
            stream.seek(0)
            assert sha256(stream.read()).hexdigest() == digest
    return (ctx_count, verify_calls) if count_verify else ctx_count


def test_default_zscaler_tuned_parameters():
    """主更新与离线翻译包统一采用 2 MiB 分片、8 并发、16 块窗口、30s 超时与 512 KiB 降级底线。"""
    assert up_client.CHUNK_SIZE == 2 * 1024 * 1024
    assert up_client.FALLBACK_CHUNK_SIZE == 512 * 1024
    assert up_client.DOWNLOAD_WORKERS == 8
    assert up_client.CHUNK_TIMEOUT == 30
    assert tr_download._CHUNK == 2 * 1024 * 1024
    assert tr_download._FALLBACK_CHUNK == 512 * 1024
    assert tr_download._WORKERS == 8
    assert tr_download._WINDOW == 16
    assert tr_download._CONNECT_TIMEOUT == 30
    assert tr_download._READ_TIMEOUT == 30
    assert tr_transport._HEADER_TIMEOUT == 30


@pytest.mark.parametrize("engine", ["update", "translation"])
def test_tls_keepalive_reuse_and_shared_ssl_context(tmp_path, tls_cert, engine):
    """32 MiB（16×2 MiB）仅创建 1 次 SSLContext 并复用 ≤8 条 Keep-Alive 连接。"""
    cert, key = tls_cert
    body = os.urandom(32 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body, rtt_s=0.02) as srv:
        if engine == "update":
            ctx_count = _run_update(tmp_path, cert, srv, body, digest, url)
        else:
            ctx_count = _run_translation(tmp_path, cert, srv, body, digest, url, {"downloads.clayclay.cc"})
        assert ctx_count == 1
        assert srv.reqs == 16
        assert srv.conns <= 8
        assert any(len(events) >= 2 for events in srv.conn_events.values())


@pytest.mark.parametrize("engine", ["update", "translation"])
@pytest.mark.parametrize("status", [403, 410])
def test_tls_redirect_cache_and_signature_expiry_fallback(tmp_path, tls_cert, engine, status):
    """首块 302 过白名单后缓存 CDN 地址；遇 403/410 清缓存回退原始地址重过白名单并续传。"""
    cert, key = tls_cert
    body = os.urandom(20 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://github.com/Clayprocess/GridStruct-v2/releases/download/v2.0/layer.zip"
    targets = [
        "https://objects.githubusercontent.com/cdn/layer.zip?sig=old",
        "https://objects.githubusercontent.com/cdn/layer.zip?sig=new",
    ]
    with _MockTLSServer(
        cert, key, body, rtt_s=0.01, redirect_targets=targets,
        expire_on_chunk=3, expire_status=status,
    ) as srv:
        if engine == "update":
            ctx_count = _run_update(tmp_path, cert, srv, body, digest, url)
        else:
            ctx_count = _run_translation(tmp_path, cert, srv, body, digest, url, GITHUB_HOSTS)
        assert ctx_count == 1
        assert srv.expired_once
        # 首块 1 次 + 过期后在途工作线程回源刷新并重新缓存，避免后续分块反复回源。
        assert 2 <= srv.github_reqs <= 1 + up_client.DOWNLOAD_WORKERS


@pytest.mark.parametrize("engine", ["update", "translation"])
def test_tls_redirect_expiry_still_enforces_whitelist(tmp_path, tls_cert, engine):
    """403 签名过期回退原始地址后，若再次重定向到非白名单站点必须立即拒绝。"""
    cert, key = tls_cert
    body = os.urandom(12 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://github.com/Clayprocess/GridStruct-v2/releases/download/v2.0/layer.zip"
    targets = [
        "https://objects.githubusercontent.com/cdn/layer.zip?sig=old",
        "https://evil.example.org/hijacked.zip",
    ]
    with _MockTLSServer(
        cert, key, body, redirect_targets=targets, expire_on_chunk=2, expire_status=403,
    ) as srv:
        if engine == "update":
            with pytest.raises(ValueError, match="跨站"):
                _run_update(tmp_path, cert, srv, body, digest, url)
        else:
            with pytest.raises(tr_package.TranslationError, match="不受信"):
                _run_translation(tmp_path, cert, srv, body, digest, url, GITHUB_HOSTS)


@pytest.mark.parametrize("engine", ["update", "translation"])
def test_tls_faults_never_reuse_dirty_connection(tmp_path, tls_cert, engine):
    """503、Range 错位与中途 EOF 断流后立即销毁连接，绝不在脏连接上发后续请求。"""
    cert, key = tls_cert
    body = os.urandom(24 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body, fault_period=3) as srv:
        if engine == "update":
            ctx_count = _run_update(tmp_path, cert, srv, body, digest, url)
        else:
            ctx_count = _run_translation(tmp_path, cert, srv, body, digest, url, {"downloads.clayclay.cc"})
        assert ctx_count == 1
        assert srv.faults >= 3
        for events in srv.conn_events.values():
            for idx, event in enumerate(events):
                if event in ("503", "range-mismatch", "eof"):
                    assert idx == len(events) - 1, f"脏连接 {event} 后被复用: {events}"


@pytest.mark.parametrize("engine", ["update", "translation"])
@pytest.mark.parametrize("trigger", ["first_chunk", "mid_chunk"])
def test_tls_proxy_timeout_downgrades_to_512kib(tmp_path, tls_cert, engine, trigger):
    """严格代理扫描 2 MiB 超时时，无论首块还是中途块均自动降级为 512 KiB 并完成 SHA-256 校验。"""
    cert, key = tls_cert
    body = os.urandom(8 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    after = 0 if trigger == "first_chunk" else 2 * 1024 * 1024
    with _MockTLSServer(
        cert, key, body, timeout_over=512 * 1024, timeout_after_offset=after,
    ) as srv:
        if engine == "update":
            ctx_count = _run_update(tmp_path, cert, srv, body, digest, url, timeout=0.2)
        else:
            ctx_count = _run_translation(
                tmp_path, cert, srv, body, digest, url, {"downloads.clayclay.cc"}, timeout=0.2
            )
        assert ctx_count == 1
        assert 2 * 1024 * 1024 in srv.range_lengths
        assert 512 * 1024 in srv.range_lengths
        # 降级后的尾部请求长度全部不超过 512 KiB。
        assert all(length <= 512 * 1024 for length in srv.range_lengths[-8:])


def test_tls_hol_window_and_cache_verify_reduction(tmp_path, tls_cert):
    """单块卡顿时 16 块滑动窗口允许其余工作线程继续并发拉取，且 2 MiB 分片显著降低 cache.verify 次数。"""
    cert, key = tls_cert
    body = os.urandom(32 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body, stall_offset=2 * 1024 * 1024, stall_s=0.4) as srv:
        ctx_count, verify_calls = _run_translation(
            tmp_path, cert, srv, body, digest, url, {"downloads.clayclay.cc"}, count_verify=True
        )
        assert ctx_count == 1
        assert srv.stall_entered.is_set()
        # 卡顿期间其余工作线程持续拉取后续分块，未发生队头阻塞。
        assert srv.requests_during_stall >= 6
        # 32 MiB 按 2 MiB 分片仅 16 块写入（原 512 KiB 为 64 块写入），verify 次数同步降 4×。
        assert verify_calls <= 24


def test_tls_security_and_system_cert_store_invariants(tmp_path, tls_cert):
    """保留系统证书库校验（拒绝不受信任自签证书、禁止 certifi）与严格 SHA-256 校验。"""
    cert, key = tls_cert
    body = os.urandom(1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body) as srv:
        real_conn = socket.create_connection
        local_addr = socket.getaddrinfo("127.0.0.1", srv.port, type=socket.SOCK_STREAM)
        with (
            patch("urllib.request.getproxies", return_value={}),
            patch("socket.create_connection", side_effect=lambda a, *ar, **kw: real_conn(("127.0.0.1", srv.port), *ar, **kw)),
            pytest.raises(up_client.URLError) as up_err,
        ):
            up_client._fetch_archive({"url": url, "size": len(body), "sha256": digest}, tmp_path / "u.zip", None)
        assert isinstance(up_err.value.reason, ssl.SSLCertVerificationError)

        root = tmp_path / "tr"
        root.mkdir()
        with (
            patch("urllib.request.getproxies", return_value={}),
            patch("socket.getaddrinfo", return_value=local_addr),
            patch.object(tr_package, "ARCHIVE_BYTES", len(body)),
            patch.object(tr_package, "ARCHIVE_SHA256", digest),
            open_cache(root, writable=True, create=True) as cache,
            pytest.raises(tr_package.TranslationError, match="证书"),
        ):
            tr_download._transfer(cache, None, None, (url, {"downloads.clayclay.cc"}), "sec")

    # 严禁引入 certifi，继续使用系统证书库 ssl.create_default_context()。
    repo = Path(__file__).resolve().parents[1]
    for rel in ("update/client.py", "translation/transport.py", "translation/download.py"):
        source = (repo / rel).read_text(encoding="utf-8")
        assert "certifi" not in source
        if rel != "translation/download.py":
            assert "ssl.create_default_context()" in source


def test_redirect_to_no_proxy_strips_proxy_authorization(tmp_path, tls_cert):
    """P1-①：经认证代理 302 跳转至 NO_PROXY CDN 时，直连请求绝不携带 Proxy-Authorization。"""
    cert, key = tls_cert
    body = os.urandom(128 * 1024)
    digest = sha256(body).hexdigest()
    cdn_headers = []
    connect_auths = []

    class CdnHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            cdn_headers.append({k.lower(): v for k, v in self.headers.items()})
            self.send_response(206)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Range", f"bytes 0-{len(body) - 1}/{len(body)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class OriginHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "https://objects.githubusercontent.com/cdn/layer.zip?sig=ok")
            self.send_header("Content-Length", "0")
            self.end_headers()

    real_ctx = ssl.create_default_context
    real_conn = socket.create_connection

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_CONNECT(self):
            connect_auths.append(self.headers.get("Proxy-Authorization"))
            upstream = real_conn(("127.0.0.1", origin_srv.server_port), timeout=5)
            self.send_response(200, "Connection Established")
            self.end_headers()

            def relay(src, dst):
                try:
                    while chunk := src.recv(16384):
                        dst.sendall(chunk)
                except OSError:
                    pass
                finally:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            t1 = threading.Thread(target=relay, args=(self.connection, upstream), daemon=True)
            t2 = threading.Thread(target=relay, args=(upstream, self.connection), daemon=True)
            t1.start()
            t2.start()
            t1.join(5)
            t2.join(5)
            upstream.close()

    class TLSServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cert, key)

    origin_srv = TLSServer(("127.0.0.1", 0), OriginHandler)
    origin_srv.socket = sctx.wrap_socket(origin_srv.socket, server_side=True)
    cdn_srv = TLSServer(("127.0.0.1", 0), CdnHandler)
    cdn_srv.socket = sctx.wrap_socket(cdn_srv.socket, server_side=True)
    proxy_srv = TLSServer(("127.0.0.1", 0), ProxyHandler)
    for srv in (origin_srv, cdn_srv, proxy_srv):
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()

    def route_conn(address, *args, **kwargs):
        host, port = address
        if host == "127.0.0.1" and port == proxy_srv.server_port:
            return real_conn(address, *args, **kwargs)
        assert host == "objects.githubusercontent.com"
        return real_conn(("127.0.0.1", cdn_srv.server_port), *args, **kwargs)

    proxy_url = f"http://alice:topsecret@127.0.0.1:{proxy_srv.server_port}"
    url = "https://github.com/Clayprocess/GridStruct-v2/releases/download/v2.0/layer.zip"
    layer = {"url": url, "size": len(body), "sha256": digest}
    archive = tmp_path / "layer.zip"
    try:
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={"https": proxy_url}))
            stack.enter_context(
                patch("urllib.request.proxy_bypass", side_effect=lambda h: h == "objects.githubusercontent.com")
            )
            stack.enter_context(
                patch("ssl.create_default_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("http.client._create_https_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(patch("socket.create_connection", side_effect=route_conn))
            up_client._fetch_archive(layer, archive, None)
        assert sha256(archive.read_bytes()).hexdigest() == digest
        assert connect_auths == ["Basic YWxpY2U6dG9wc2VjcmV0"]
        assert len(cdn_headers) == 1
        assert "proxy-authorization" not in cdn_headers[0]
    finally:
        for srv in (origin_srv, cdn_srv, proxy_srv):
            srv.shutdown()
            srv.server_close()


def test_update_cancel_interrupts_stalled_first_chunk_immediately(tmp_path, tls_cert):
    """P1-②a：首块在途读取停顿时，取消应即时中断底层 socket，不等待服务端超时或停顿结束。"""
    from concurrent.futures import CancelledError

    cert, key = tls_cert
    body = os.urandom(128 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body, stall_offset=0, stall_s=0.8) as srv:
        cancelled = threading.Event()
        real_ctx = ssl.create_default_context
        real_conn = socket.create_connection

        def cancel_after_stall():
            if srv.stall_entered.wait(2.0):
                time.sleep(0.03)
                cancelled.set()

        trigger = threading.Thread(target=cancel_after_stall, daemon=True)
        trigger.start()
        archive = tmp_path / "layer.zip"
        t0 = time.monotonic()
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={}))
            stack.enter_context(
                patch("ssl.create_default_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("http.client._create_https_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("socket.create_connection", side_effect=lambda a, *ar, **kw: real_conn(("127.0.0.1", srv.port), *ar, **kw))
            )
            with pytest.raises(CancelledError):
                up_client._fetch_archive({"url": url, "size": len(body), "sha256": digest}, archive, None, cancelled)
        elapsed = time.monotonic() - t0
        trigger.join(1.0)
        assert elapsed < 0.35, f"取消首块停顿耗时过长: {elapsed:.3f}s"
        assert not archive.exists()


def test_update_cancel_reaps_all_workers_during_parallel_download(tmp_path, tls_cert):
    """P1-②b：8 并发分块下载中途取消时，必须中断在途 I/O 并彻底回收全部 worker 线程。"""
    from concurrent.futures import CancelledError

    cert, key = tls_cert
    body = os.urandom(32 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    with _MockTLSServer(cert, key, body, stall_offset=2 * 1024 * 1024, stall_s=1.0) as srv:
        cancelled = threading.Event()
        real_ctx = ssl.create_default_context
        real_conn = socket.create_connection

        def cancel_when_parallel():
            if srv.stall_entered.wait(2.0):
                time.sleep(0.03)
                cancelled.set()

        trigger = threading.Thread(target=cancel_when_parallel, daemon=True)
        trigger.start()
        archive = tmp_path / "layer.zip"
        t0 = time.monotonic()
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={}))
            stack.enter_context(
                patch("ssl.create_default_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("http.client._create_https_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("socket.create_connection", side_effect=lambda a, *ar, **kw: real_conn(("127.0.0.1", srv.port), *ar, **kw))
            )
            with pytest.raises(CancelledError):
                up_client._fetch_archive({"url": url, "size": len(body), "sha256": digest}, archive, None, cancelled)
        elapsed = time.monotonic() - t0
        alive = [t for t in threading.enumerate() if t.name.startswith("update-download")]
        trigger.join(1.0)
        assert elapsed < 0.5, f"取消并发下载耗时过长: {elapsed:.3f}s"
        assert not alive, f"取消后仍残留 worker 线程: {alive}"
        assert not archive.exists()


def test_update_cancel_interrupts_tls_handshake_first_chunk(tmp_path):
    """P1-②d：首块 TLS ClientHello 后对端停顿 700ms，30ms 后取消应在 <350ms 内中断且零活跃 worker。"""
    from concurrent.futures import CancelledError

    client_hello = threading.Event()
    stop_srv = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.05)
    port = listener.getsockname()[1]

    def accept_loop():
        while not stop_srv.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break

            def handle(sock):
                try:
                    sock.settimeout(2.0)
                    if sock.recv(4096):
                        client_hello.set()
                        stop_srv.wait(0.7)
                except OSError:
                    pass
                finally:
                    sock.close()

            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    srv_thread = threading.Thread(target=accept_loop, daemon=True)
    srv_thread.start()

    cancelled = threading.Event()
    real_conn = socket.create_connection

    def cancel_after_hello():
        if client_hello.wait(2.0):
            time.sleep(0.03)
            cancelled.set()

    trigger = threading.Thread(target=cancel_after_hello, daemon=True)
    trigger.start()
    archive = tmp_path / "layer.zip"
    layer = {"url": "https://downloads.clayclay.cc/stable/layer.zip", "size": 128 * 1024, "sha256": "0" * 64}
    t0 = time.monotonic()
    try:
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={}))
            stack.enter_context(
                patch("socket.create_connection", side_effect=lambda a, *ar, **kw: real_conn(("127.0.0.1", port), *ar, **kw))
            )
            with pytest.raises(CancelledError):
                up_client._fetch_archive(layer, archive, None, cancelled)
        elapsed = time.monotonic() - t0
        alive = [t for t in threading.enumerate() if t.name.startswith("update-download")]
        assert client_hello.is_set()
        assert elapsed < 0.35, f"TLS 握手首块取消耗时过长: {elapsed:.3f}s"
        assert not alive, f"取消后仍残留 worker 线程: {alive}"
        assert not archive.exists()
    finally:
        stop_srv.set()
        listener.close()
        trigger.join(1.0)
        srv_thread.join(1.0)


def test_update_cancel_interrupts_tls_handshake_parallel_workers(tmp_path, tls_cert):
    """P1-②e：8 路并发全部卡在 TLS ClientHello 后停顿 700ms，30ms 后取消应在 <350ms 返回且零活跃 worker。"""
    from concurrent.futures import CancelledError

    cert, key = tls_cert
    body = os.urandom(32 * 1024 * 1024)
    digest = sha256(body).hexdigest()

    class FirstChunkOnlyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-"))
            start, end = int(match[1]), int(match[2])
            data = body[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(len(data)))
            # 首块主动关闭连接，迫使后续 8 个并发 worker 全部执行全新 TLS 握手。
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            self.close_connection = True

    class TLSServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    first_srv = TLSServer(("127.0.0.1", 0), FirstChunkOnlyHandler)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cert, key)
    first_srv.socket = sctx.wrap_socket(first_srv.socket, server_side=True)
    threading.Thread(target=first_srv.serve_forever, args=(0.01,), daemon=True).start()

    hello_lock = threading.Lock()
    hello_count = 0
    hellos_ready = threading.Event()
    stop_stall = threading.Event()
    stall_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    stall_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    stall_listener.bind(("127.0.0.1", 0))
    stall_listener.listen(16)
    stall_listener.settimeout(0.05)
    stall_port = stall_listener.getsockname()[1]

    def stall_accept():
        nonlocal hello_count
        while not stop_stall.is_set():
            try:
                conn, _ = stall_listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break

            def handle(sock):
                nonlocal hello_count
                try:
                    sock.settimeout(2.0)
                    if sock.recv(4096):
                        with hello_lock:
                            hello_count += 1
                            if hello_count >= up_client.DOWNLOAD_WORKERS:
                                hellos_ready.set()
                        stop_stall.wait(0.7)
                except OSError:
                    pass
                finally:
                    sock.close()

            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    stall_thread = threading.Thread(target=stall_accept, daemon=True)
    stall_thread.start()

    cancelled = threading.Event()
    cancel_t0 = []
    real_ctx = ssl.create_default_context
    real_conn = socket.create_connection
    conn_lock = threading.Lock()
    conn_seq = 0

    def route_conn(address, *args, **kwargs):
        nonlocal conn_seq
        with conn_lock:
            conn_seq += 1
            seq = conn_seq
        port = first_srv.server_port if seq == 1 else stall_port
        return real_conn(("127.0.0.1", port), *args, **kwargs)

    def cancel_after_hellos():
        if hellos_ready.wait(3.0):
            time.sleep(0.03)
            cancel_t0.append(time.monotonic())
            cancelled.set()

    trigger = threading.Thread(target=cancel_after_hellos, daemon=True)
    trigger.start()
    archive = tmp_path / "layer.zip"
    layer = {"url": "https://downloads.clayclay.cc/stable/layer.zip", "size": len(body), "sha256": digest}
    try:
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={}))
            stack.enter_context(
                patch("ssl.create_default_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("http.client._create_https_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(patch("socket.create_connection", side_effect=route_conn))
            with pytest.raises(CancelledError):
                up_client._fetch_archive(layer, archive, None, cancelled)
        elapsed = time.monotonic() - cancel_t0[0]
        alive = [t for t in threading.enumerate() if t.name.startswith("update-download")]
        assert hellos_ready.is_set()
        assert elapsed < 0.35, f"8 路 TLS 握手取消耗时过长: {elapsed:.3f}s"
        assert not alive, f"取消后仍残留 worker 线程: {alive}"
        assert not archive.exists()
    finally:
        stop_stall.set()
        stall_listener.close()
        first_srv.shutdown()
        first_srv.server_close()
        trigger.join(1.0)
        stall_thread.join(1.0)


def test_update_416_terminal_error_closes_response_fd(tmp_path, tls_cert):
    """P1-②c：HTTP 416 终态异常抛出前必须关闭底层响应对象释放 fd。"""
    from urllib.error import HTTPError

    cert, key = tls_cert

    class Handler416(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            self.send_response(416)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"nope")

    class TLSServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = TLSServer(("127.0.0.1", 0), Handler416)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cert, key)
    srv.socket = sctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()

    real_ctx = ssl.create_default_context
    real_conn = socket.create_connection
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    layer = {"url": url, "size": 1024, "sha256": "0" * 64}
    archive = tmp_path / "layer.zip"
    try:
        with ExitStack() as stack:
            stack.enter_context(patch("urllib.request.getproxies", return_value={}))
            stack.enter_context(
                patch("ssl.create_default_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("http.client._create_https_context", side_effect=lambda *a, **kw: real_ctx(cafile=str(cert)))
            )
            stack.enter_context(
                patch("socket.create_connection", side_effect=lambda a, *ar, **kw: real_conn(("127.0.0.1", srv.server_port), *ar, **kw))
            )
            with pytest.raises(HTTPError) as raised:
                up_client._fetch_archive(layer, archive, None)
        assert raised.value.code == 416
        assert raised.value.fp is None or raised.value.fp.closed
        assert not archive.exists()
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("engine", ["update", "translation"])
@pytest.mark.parametrize("target_offset", [0, 2 * 1024 * 1024])
def test_disconnect_then_timeout_downgrades_to_512kib(tmp_path, tls_cert, engine, target_offset):
    """P1-③：2 MiB 分块首次遇断连、随后重试再遇超时时，仍自动降级为 512 KiB 并全量通过 SHA-256。"""
    cert, key = tls_cert
    body = os.urandom(8 * 1024 * 1024)
    digest = sha256(body).hexdigest()
    url = "https://downloads.clayclay.cc/stable/layer.zip"
    lock = threading.Lock()
    big_attempts = 0
    lengths = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            nonlocal big_attempts
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-"))
            start = int(match[1])
            end = int(match[2]) if match[2] else len(body) - 1
            length = end - start + 1
            with lock:
                lengths.append(length)
                if start == target_offset and length > 512 * 1024:
                    big_attempts += 1
                    attempt = big_attempts
                else:
                    attempt = 0
            if attempt == 1:
                # 第 1 次大块：发完响应头与部分字节后中途断流（非超时，且不走空闲连接透明重连）
                self.send_response(206)
                self.send_header("Content-Type", "application/zip")
                self.send_header("ETag", '"v1"')
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                try:
                    self.wfile.write(body[start:start + 1024])
                    self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True
                return
            if attempt >= 2:
                # 第 2 次及之后大块：模拟代理扫描超时
                time.sleep(0.45)
                self.close_connection = True
                return
            data = body[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "application/zip")
            self.send_header("ETag", '"v1"')
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

    class TLSServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = TLSServer(("127.0.0.1", 0), Handler)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cert, key)
    srv.socket = sctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()

    class _PortRef:
        port = srv.server_port

    try:
        if engine == "update":
            _run_update(tmp_path, cert, _PortRef(), body, digest, url, timeout=0.2)
        else:
            _run_translation(tmp_path, cert, _PortRef(), body, digest, url, {"downloads.clayclay.cc"}, timeout=0.2)
        assert big_attempts == 2
        assert 512 * 1024 in lengths
        assert all(n <= 512 * 1024 for n in lengths[-4:])
    finally:
        srv.shutdown()
        srv.server_close()
