"""只在显式调用时访问分发站。暂存区位于安装目录旁，保证替换不跨卷。"""

from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass, replace
import errno
from functools import partial
import hashlib
from http.client import BadStatusLine, HTTPException, HTTPSConnection, IncompleteRead, RemoteDisconnected
import io
import json
import logging
import re
import os
from pathlib import Path
import shutil
import socket
import ssl
import stat
import sys
import tempfile
from threading import Event, Lock, Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from zipfile import ZipFile

from .manifest import (
    GITHUB_HOSTS, GITHUB_RELEASES, LAYERS, MAX_MANIFEST, checked_path, content_hash,
    describe, layer_for, normalize_source, origin, parse_manifest, version_key,
)

from .transaction import RECEIPT, install_lock, locked_install, stage_identity

DEFAULT_MANIFEST_URL = "https://downloads.clayclay.cc/stable/manifest.json"
MANIFEST_URL = f"{GITHUB_RELEASES}/latest/download/manifest.json"
NETWORK_ERRORS = (URLError, TimeoutError, ConnectionError, IncompleteRead)
RETRY_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
CHECK_ATTEMPTS = 3
MANIFEST_TIMEOUT = 12
# 默认 2 MiB 分块配 8 并发与 30s 超时，兼顾高延迟长连接复用与企业代理首字节扫描；遇超时自动降级回 512 KiB。
CHUNK_SIZE = 2 * 1024 * 1024
FALLBACK_CHUNK_SIZE = 512 * 1024
DOWNLOAD_WORKERS = 8
CHUNK_TIMEOUT = 30
RETRY_BACKOFF = 0.5


class UpdateChanged(ValueError):
    """安装或已确认的更新计划已变化。"""


class InvalidUpdateAddress(ValueError):
    """请求开始前发现更新地址不合法。"""


class UpdateStorageError(OSError):
    """更新前置目录探针失败，保留脱敏角色和底层 OSError。"""

    def __init__(self, role, error):
        self.role = role
        self.original = error
        super().__init__(f"{role}不可用：{type(error).__name__} errno={getattr(error, 'errno', None)}")


class HashMismatch(ValueError):
    """下载的更新包或解压文件与清单摘要不一致。"""


class RangeMismatch(ValueError):
    """服务端返回了其他位置的数据。"""


class DownloadIncomplete(ValueError):
    def __init__(self, received, expected):
        super().__init__(f"更新文件下载不完整，收到 {received}/{expected} 字节")
        self.received = received
        self.expected = expected


def manifest_url(*, cleared=False):
    default = MANIFEST_URL if cleared else DEFAULT_MANIFEST_URL
    return os.environ.get("GRIDSTRUCT_UPDATE_URL", default)


def _check_cancelled(events):
    if any(event.is_set() for event in events):
        raise CancelledError


class _Redirect(HTTPRedirectHandler):
    def __init__(self, url, events=()):
        self.events = events
        try:
            host = origin(url)
        except ValueError as error:
            raise InvalidUpdateAddress("更新地址格式不正确") from error
        self.hops = 0
        self.hosts = GITHUB_HOSTS if host == "github.com" and url.startswith(GITHUB_RELEASES + "/") else {host}
        self.asset = url.rsplit("/", 1)[-1]

    def https_request(self, request):
        # urllib 在重定向时会先读完旧响应，再通过同一 opener 发起新请求。
        _check_cancelled(self.events)
        return request

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > 5:
            raise ValueError("更新重定向超过 5 次")
        host = origin(newurl)
        if host == "github.com" and self.hosts == GITHUB_HOSTS:
            base, _, asset = newurl.rpartition("/")
            prefix = GITHUB_RELEASES + "/download/v"
            if asset != self.asset or not base.startswith(prefix):
                raise ValueError("拒绝非本仓库的发行文件重定向")
            version_key(base.removeprefix(prefix))
        if host not in self.hosts:
            raise ValueError("拒绝跨站更新重定向")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # urllib 默认会把 HEAD 改成 GET，发布探测不应下载整个离线包。
        if req.get_method() == "HEAD":
            redirected.method = "HEAD"
        # 重定向到新目标（尤其是 NO_PROXY 直连 CDN）前必须剥离代理认证头，避免泄漏凭据。
        for header_map in (redirected.headers, redirected.unredirected_hdrs):
            for key in [k for k in header_map if k.lower() == "proxy-authorization"]:
                del header_map[key]
        return redirected


_ORIG_HTTPS_CONNECT = HTTPSConnection.connect
_ORIG_CREATE_CONNECTION = socket.create_connection
_POLL_SLICE = 0.05


def _abort_socket(sock):
    """中断阻塞中的 TCP/TLS socket。POSIX 已连 socket 只 shutdown 避免 XNU close() 吞掉 poll() 唤醒；Windows 同步关闭句柄。"""
    unconnected = False
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError as err:
        unconnected = err.errno == errno.ENOTCONN
    if os.name == "nt":
        with suppress(OSError):
            sock.close()
        with suppress(OSError):
            if sock.fileno() != -1:
                socket.socket._real_close(sock)
    elif unconnected:
        with suppress(OSError):
            sock.close()


def _handshake(tls_sock, session, timeout):
    """带 50ms 取消轮询切片的 TLS 握手，防止跨平台阻塞在 poll/select 上。"""
    deadline = None if timeout in (None, socket._GLOBAL_DEFAULT_TIMEOUT) else monotonic() + timeout
    while True:
        session.check_open()
        if deadline is None:
            tls_sock.settimeout(_POLL_SLICE)
        else:
            left = deadline - monotonic()
            if left <= 0:
                raise TimeoutError("timed out")
            tls_sock.settimeout(min(_POLL_SLICE, left))
        try:
            tls_sock.do_handshake()
            return
        except TimeoutError:
            session.check_open()


class _CancelSocket:
    """为同步 urllib socket 加上 50ms 取消轮询切片，确保 Windows/macOS 阻塞读写均可即时中断。"""

    def __init__(self, sock, session, timeout):
        self._sock = sock
        self._session = session
        self._timeout = None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout

    def settimeout(self, timeout):
        self._timeout = None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout

    def _deadline(self):
        return None if self._timeout is None else monotonic() + self._timeout

    def _slice(self, deadline):
        if deadline is None:
            return _POLL_SLICE
        left = deadline - monotonic()
        if left <= 0:
            raise TimeoutError("timed out")
        return min(_POLL_SLICE, left)

    def sendall(self, data):
        view = memoryview(data)
        deadline = self._deadline()
        while view:
            self._session.check_open()
            self._sock.settimeout(self._slice(deadline))
            try:
                sent = self._sock.send(view)
            except TimeoutError:
                self._session.check_open()
                continue
            except OSError:
                self._session.check_open()
                raise
            if not sent:
                raise ConnectionError
            view = view[sent:]

    def makefile(self, mode, buffering=None):
        raw = self._sock.makefile(mode, buffering=0)
        sock = self._sock
        session = self._session

        def readinto(buffer):
            deadline = self._deadline()
            while True:
                session.check_open()
                sock.settimeout(self._slice(deadline))
                try:
                    return sock.recv_into(buffer)
                except TimeoutError:
                    session.check_open()
                except OSError:
                    session.check_open()
                    raise

        raw.readinto = readinto
        return io.BufferedReader(raw)

    def shutdown(self, how):
        self._sock.shutdown(how)

    def close(self):
        self._sock.close()


class _TrackedHTTPSConnection(HTTPSConnection):
    """在建连、代理隧道与 TLS 握手前即登记原始/TLS socket，取消时可毫秒级中断全部阻塞阶段。"""

    def __init__(self, *args, session, **kwargs):
        super().__init__(*args, **kwargs)
        self._session = session

    def _connect_tcp(self):
        if self._create_connection is not _ORIG_CREATE_CONNECTION:
            sock = self._create_connection((self.host, self.port), self.timeout, self.source_address)
            self._session.register_socket(sock)
            return sock
        err = None
        for af, socktype, proto, _, sa in socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_STREAM):
            self._session.check_open()
            sock = None
            try:
                sock = socket.socket(af, socktype, proto)
                if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                self._session.register_socket(sock)
                sock.connect(sa)
                return sock
            except OSError as exc:
                err = exc
                if sock is not None:
                    self._session.untrack_socket(sock)
                    with suppress(OSError):
                        sock.close()
                self._session.check_open()
        if err is not None:
            raise err
        raise OSError("getaddrinfo returns an empty list")

    def connect(self):
        self._session.check_open()
        if HTTPSConnection.connect is not _ORIG_HTTPS_CONNECT:
            HTTPSConnection.connect(self)
            self._session.register_socket(self.sock)
            return
        sys.audit("http.client.connect", self, self.host, self.port)
        raw_sock = self._connect_tcp()
        self.sock = raw_sock
        try:
            try:
                raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError as err:
                if err.errno != errno.ENOPROTOOPT:
                    raise
            if self._tunnel_host:
                self.sock = _CancelSocket(raw_sock, self._session, self.timeout)
                self._tunnel()
                self.sock = raw_sock
            server_hostname = self._tunnel_host if self._tunnel_host else self.host
            # 先 wrap_socket(do_handshake_on_connect=False) 接管 fd 并登记，再握手，
            # 防止 wrap_socket 内部 detach raw_sock 后在 do_handshake() 期间无法中断。
            tls_sock = self._context.wrap_socket(
                raw_sock, server_hostname=server_hostname, do_handshake_on_connect=False
            )
            self._session.untrack_socket(raw_sock)
            self.sock = tls_sock
            self._session.register_socket(tls_sock)
            _handshake(tls_sock, self._session, self.timeout)
            self.sock = _CancelSocket(tls_sock, self._session, self.timeout)
        except BaseException:
            sock = getattr(self.sock, "_sock", self.sock)
            self.sock = None
            self._session.untrack_socket(raw_sock)
            self._session.untrack_socket(sock)
            with suppress(OSError):
                if sock is not None:
                    sock.close()
            self._session.check_open()
            raise


class _TransferSession:
    """单次文件传输内复用系统证书库 SSLContext、HTTP/1.1 长连接池与已校验重定向目标。"""

    def __init__(self, origin_url, cancelled=None):
        self.origin_url = origin_url
        self.context = ssl.create_default_context()
        self._cancelled = cancelled
        self._done = Event()
        self._watcher = None
        self._lock = Lock()
        self._idle = {}
        self._sockets = set()
        self._aborted = False
        self._closed = False
        self._resolved_url = None
        self._chunk_size = CHUNK_SIZE
        self.fallback_chunk_size = min(CHUNK_SIZE, FALLBACK_CHUNK_SIZE)

    @property
    def chunk_size(self):
        return self._chunk_size

    def check_open(self):
        with self._lock:
            if self._aborted or self._closed:
                raise CancelledError

    def register_socket(self, sock):
        if sock is None:
            return
        with self._lock:
            if self._aborted or self._closed:
                aborted = True
            else:
                self._sockets.add(sock)
                aborted = False
        if aborted:
            _abort_socket(sock)
            raise CancelledError

    def untrack_socket(self, sock):
        if sock is None:
            return
        with self._lock:
            self._sockets.discard(sock)

    def downgrade_chunk_size(self):
        with self._lock:
            if self._chunk_size > self.fallback_chunk_size:
                self._chunk_size = self.fallback_chunk_size
            return self._chunk_size

    def target_url(self):
        with self._lock:
            return self._resolved_url or self.origin_url

    def cache_url(self, final_url):
        if not final_url or final_url == self.origin_url:
            return
        with self._lock:
            self._resolved_url = final_url

    def invalidate_url(self, stale_url):
        with self._lock:
            if self._resolved_url == stale_url:
                self._resolved_url = None

    def acquire(self, key, http_class, timeout, conn_args, tunnel_host, tunnel_headers, *, fresh=False):
        with self._lock:
            if self._aborted or self._closed:
                raise CancelledError
            if not fresh:
                pool = self._idle.get(key)
                while pool:
                    conn = pool.pop()
                    if conn.sock is not None:
                        conn.timeout = timeout
                        if hasattr(conn.sock, "settimeout"):
                            conn.sock.settimeout(timeout)
                        return conn, True
        if http_class is HTTPSConnection:
            conn = _TrackedHTTPSConnection(key[0], timeout=timeout, session=self, **conn_args)
        else:
            conn = http_class(key[0], timeout=timeout, **conn_args)
        if tunnel_host:
            conn.set_tunnel(tunnel_host, headers=tunnel_headers)
        return conn, False

    def release(self, key, conn):
        with self._lock:
            if self._aborted or self._closed or conn.sock is None:
                self._sockets.discard(getattr(conn.sock, "_sock", conn.sock))
                close = True
            else:
                self._idle.setdefault(key, []).append(conn)
                close = False
        if close:
            with suppress(OSError):
                conn.close()

    def abort(self):
        with self._lock:
            self._aborted = True
            idle = [conn for pool in self._idle.values() for conn in pool]
            self._idle.clear()
            sockets = list(self._sockets)
            self._sockets.clear()
        for sock in sockets:
            _abort_socket(sock)
        for conn in idle:
            with suppress(OSError):
                conn.close()

    def close(self):
        with self._lock:
            self._closed = True
            conns = [conn for pool in self._idle.values() for conn in pool]
            self._idle.clear()
            self._sockets.clear()
        for conn in conns:
            with suppress(OSError):
                conn.close()

    def __enter__(self):
        if self._cancelled is not None:
            def _watch():
                while not self._done.is_set():
                    if self._cancelled.wait(0.005):
                        self.abort()
                        return

            self._watcher = Thread(target=_watch, name="update-cancel-watch", daemon=True)
            self._watcher.start()
        return self

    def __exit__(self, *args):
        self._done.set()
        self.close()
        if self._watcher is not None:
            self._watcher.join(timeout=0.1)


class _KeepAliveHTTPSHandler(HTTPSHandler):
    """在标准 urllib 管线内复用共享 SSLContext 与 HTTP/1.1 长连接，仅回收干净读尽的 206 连接。"""

    def __init__(self, session, events=()):
        super().__init__(context=session.context)
        self._session = session
        self._events = events

    def do_open(self, http_class, req, **http_conn_args):
        host = req.host
        if not host:
            raise URLError("no host given")
        headers = dict(req.unredirected_hdrs)
        headers.update({k: v for k, v in req.headers.items() if k not in headers})
        headers["Connection"] = "keep-alive"
        headers = {name.title(): val for name, val in headers.items()}
        tunnel_host = req._tunnel_host
        tunnel_headers = {}
        # 无论是否走代理，直连请求绝不发送 Proxy-Authorization；仅在建立 CONNECT 隧道时使用。
        proxy_auth = headers.pop("Proxy-Authorization", None)
        if tunnel_host and proxy_auth is not None:
            tunnel_headers["Proxy-Authorization"] = proxy_auth
        else:
            proxy_auth = None
        key = (host, tunnel_host, proxy_auth)
        encode_chunked = req.has_header("Transfer-encoding")

        for attempt in range(2):
            _check_cancelled(self._events)
            conn, reused = self._session.acquire(
                key, http_class, req.timeout, http_conn_args, tunnel_host, tunnel_headers,
                fresh=attempt > 0,
            )
            try:
                try:
                    conn.request(req.get_method(), req.selector, req.data, headers,
                                 encode_chunked=encode_chunked)
                except OSError as err:
                    raise URLError(err) from err
                response = conn.getresponse()
                break
            except (URLError, HTTPException, OSError) as err:
                raw_sock = getattr(conn.sock, "_sock", conn.sock)
                conn.close()
                self._session.untrack_socket(raw_sock)
                _check_cancelled(self._events)
                cause = err.reason if isinstance(err, URLError) else err
                # 服务端关闭空闲长连接时仅透明重建一次，绝不复用脏连接。
                if reused and attempt == 0 and isinstance(
                    cause, (RemoteDisconnected, BadStatusLine, ConnectionResetError, BrokenPipeError, ssl.SSLEOFError)
                ):
                    continue
                raise
            except BaseException:
                raw_sock = getattr(conn.sock, "_sock", conn.sock)
                conn.close()
                self._session.untrack_socket(raw_sock)
                raise

        response.url = req.get_full_url()
        response.msg = response.reason
        raw_sock = getattr(conn.sock, "_sock", conn.sock)
        session = self._session
        close_response = response.close
        if response.status != 206 or response.will_close:
            if conn.sock:
                conn.sock.close()
                conn.sock = None

            def close_non_reusable():
                try:
                    close_response()
                finally:
                    session.untrack_socket(raw_sock)

            response.close = close_non_reusable
            return response

        released = False

        def close():
            nonlocal released
            if released:
                return
            released = True
            try:
                # 必须在 close_response() 清空 fp 之前确认正文已读尽且调用方校验通过。
                reusable = (
                    getattr(response, "_reusable", False)
                    and response.status == 206
                    and response.isclosed()
                    and response.length == 0
                    and not response.will_close
                    and not response.chunked
                    and conn.sock is not None
                )
            finally:
                close_response()
            if reusable:
                session.release(key, conn)
            else:
                conn.close()
                session.untrack_socket(raw_sock)

        response.close = close
        return response


def _get(url, *, head=False, headers=None, timeout=30, partial_content=False, events=(), session=None):
    # Cloudflare 会把默认 Python-urllib UA 当作自动化流量拦截（1010），需使用应用标识。
    fields = {"User-Agent": "GridStruct-V2", **(headers or {})}
    request = Request(url, method="HEAD" if head else "GET", headers=fields)
    handlers = [_Redirect(url, events)]
    if session is not None:
        handlers.append(_KeepAliveHTTPSHandler(session, events))
    opener = build_opener(*handlers)
    _check_cancelled(events)
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as error:
        error.close()
        _check_cancelled(events)
        raise
    except Exception:
        _check_cancelled(events)
        raise
    if any(event.is_set() for event in events):
        response.close()
        raise CancelledError
    allowed = (200, 206) if partial_content else (200,)
    if response.status not in allowed:
        status = response.status
        response.close()
        raise HTTPError(url, status, "更新服务不可用", None, None)
    return response


def _is_timeout(error):
    return isinstance(error, TimeoutError) or (isinstance(error, URLError) and isinstance(error.reason, TimeoutError))


def _retryable(error):
    if isinstance(error, HTTPError):
        return error.code in RETRY_HTTP_CODES
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLError):
        return isinstance(reason, ssl.SSLEOFError)
    return isinstance(error, (*NETWORK_ERRORS, ssl.SSLEOFError, DownloadIncomplete, RangeMismatch))


def _retry(action, attempts, events):
    for attempt in range(attempts):
        try:
            _check_cancelled(events)
            result = action(attempt)
            _check_cancelled(events)
            return result
        except Exception as error:
            if isinstance(error, HTTPError):
                error.close()
            _check_cancelled(events)
            if attempt + 1 >= attempts or not _retryable(error):
                raise
            # 分块在本轮结束时也须唤醒，不能只等待用户取消。
            events[-1].wait(RETRY_BACKOFF * (attempt + 1))


def _read_range(url, start, end, size, events, session=None):
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    target = session.target_url() if session is not None else url
    try:
        with _get(target, headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True,
                  events=events, session=session) as response:
            if response.status != 206:
                raise ValueError("更新服务不支持分段下载")
            data = _read_range_body(response, start, end, size, events)
            if session is not None and target == session.origin_url:
                session.cache_url(getattr(response, "url", None))
            return data
    except HTTPError as error:
        # 缓存的签名 CDN 地址过期（403/410）时清缓存，回退原始地址重新走完整重定向白名单。
        if session is not None and target != session.origin_url and error.code in (403, 410):
            error.close()
            session.invalidate_url(target)
            with _get(session.origin_url, headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True,
                      events=events, session=session) as response:
                if response.status != 206:
                    raise ValueError("更新服务不支持分段下载")
                data = _read_range_body(response, start, end, size, events)
                session.cache_url(getattr(response, "url", None))
                return data
        raise


def _fetch_subchunks(url, start, end, size, events, session, step):
    parts = []
    for sub_start in range(start, end + 1, step):
        sub_end = min(end, sub_start + step - 1)
        parts.append(_retry(
            lambda _a, s=sub_start, e=sub_end: _read_range(url, s, e, size, events, session=session),
            3, events,
        ))
    return b"".join(parts)


def _fetch_chunk(url, start, end, size, events, session=None):
    # 自有源和企业网关可能只放行无参数的固定路径：重试始终用原地址，只靠 Range 头定位。
    def fetch(_attempt):
        if session is None:
            return _read_range(url, start, end, size, events)
        return _read_range(url, start, end, size, events, session=session)

    if session is None or end - start + 1 <= session.fallback_chunk_size:
        return _retry(fetch, 3, events)

    for attempt in range(3):
        if session.chunk_size < end - start + 1:
            return _fetch_subchunks(url, start, end, size, events, session, session.chunk_size)
        try:
            _check_cancelled(events)
            result = fetch(attempt)
            _check_cancelled(events)
            return result
        except Exception as error:
            if isinstance(error, HTTPError):
                error.close()
            _check_cancelled(events)
            if _is_timeout(error):
                # 任意一次重试遇代理扫描超时均立即降级至 512 KiB 拆分子块，不再重复超时大块。
                step = session.downgrade_chunk_size()
                return _fetch_subchunks(url, start, end, size, events, session, step)
            if attempt + 1 >= 3 or not _retryable(error):
                raise
            events[-1].wait(RETRY_BACKOFF * (attempt + 1))


def _download_ranges(layer, dest, start, report, cancelled, session):
    size = layer["size"]
    offset = start
    stop = Event()
    executor = ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS, thread_name_prefix="update-download")
    pending = {}
    try:
        while True:
            _check_cancelled((cancelled,))
            while len(pending) < DOWNLOAD_WORKERS * 2 and offset < size:
                first = offset
                last = min(size, first + session.chunk_size) - 1
                offset = last + 1
                future = executor.submit(
                    _fetch_chunk, layer["url"], first, last, size, (cancelled, stop), session
                )
                pending[future] = first
            if not pending:
                return
            # 所有连接都阻塞时也能及时结束任务，唤醒正在退避的线程。
            done, _ = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
            while done:
                future = done.pop()
                dest.seek(pending.pop(future))
                data = future.result()
                dest.write(data)
                report(len(data))
    finally:
        stop.set()
        if cancelled.is_set() or pending:
            session.abort()
        for future in pending:
            future.cancel()
        _, still_running = wait(pending, timeout=0.5)
        executor.shutdown(wait=not still_running, cancel_futures=True)


def _fallback(url, error, progress):
    # 证书、重定向及内容校验失败必须原样报错。仅网络不可达或 HTTP 服务不可用可换源。
    if (url == MANIFEST_URL or isinstance(getattr(error, "reason", error), ssl.SSLError)
            or isinstance(error, HTTPError) and not 400 <= error.code < 600):
        raise error
    logging.info("自有更新源不可达，已切换到 GitHub")
    if progress:
        progress("fallback", 0)


def _manifest(url, cancelled, attempts=1):
    def read(_attempt):
        with _get(url, timeout=MANIFEST_TIMEOUT, events=(cancelled,)) as response:
            raw = response.read(MAX_MANIFEST + 1)
            # HTTPResponse.read(n) 遇到提前断流时也可能正常返回短数据。
            if len(raw) <= MAX_MANIFEST and getattr(response, "length", None):
                raise IncompleteRead(raw, response.length)
        return raw, parse_manifest(raw, url)
    return _retry(read, attempts, (cancelled,))


def inspect_install(root, data, current_version, progress=None):
    """一次读取收据和新旧清单涉及的实际文件，覆盖没有收据的首次升级。"""
    receipt = checked_path(root, RECEIPT)
    raw = receipt.read_bytes() if receipt.exists() else b""
    previous = json.loads(raw) if raw else {}
    minimum = version_key(current_version)
    if "version" in previous:
        minimum = max(minimum, version_key(previous["version"]))
        previous = previous["files"]
    target = version_key(data["version"])
    if target < minimum:
        raise UpdateChanged("禁止安装较旧版本")

    files = {path for layer in data["layers"].values() for path in layer["files"]}
    installed = {}
    for path in files.union(previous):
        if progress:
            progress("checking", 0)
        layer_for(path)
        file = checked_path(root, path)
        if file.exists():
            if not file.is_file():
                raise UpdateChanged(f"目标不是普通文件 {file}")
            with file.open("rb") as stream:
                installed[path] = describe(stream)
    # 只能删除旧收据中仍与安装时完全相同的下架文件。
    retained = {path.casefold() for path in files}
    removed = [path for path, info in previous.items()
               if path.casefold() not in retained and path in installed and installed[path] == info]
    changed = {layer_for(path) for path in removed}
    for name, layer in data["layers"].items():
        local = {path: installed[path] for path in layer["files"] if path in installed}
        if content_hash(local) != layer["content_sha256"]:
            changed.add(name)
    if changed and target == minimum:
        raise UpdateChanged("禁止同版本覆盖安装")
    baseline = content_hash({"receipt": hashlib.sha256(raw).hexdigest(), "files": installed})
    return tuple(name for name in LAYERS if name in changed), baseline, removed


@dataclass(frozen=True)
class UpdatePlan:
    root: Path
    url: str
    current_version: str
    version: str
    notes: str
    layers: tuple[str, ...]
    size: int
    digest: str
    baseline: str
    layers_digest: str


def _plan(root, url, current_version, raw, data, progress):
    layers, baseline, _ = inspect_install(root, data, current_version, progress)
    if not layers:
        return None
    size = sum(data["layers"][name]["size"] for name in layers)
    # 换站后清单地址和原文摘要会变化，但三层 ZIP 及文件明细必须与用户确认时一致。
    payload = {name: {k: v for k, v in layer.items() if k != "url"}
               for name, layer in data["layers"].items()}
    return UpdatePlan(root, url, current_version, data["version"], data["notes"], layers, size,
                      hashlib.sha256(raw).hexdigest(), baseline, content_hash(payload))


def _probe_directory(path: Path, role: str) -> None:
    if not path.exists() or not path.is_dir():
        raise UpdateStorageError(role, NotADirectoryError(str(path)))
    probe = None
    original_times = path.stat().st_atime_ns, path.stat().st_mtime_ns
    try:
        fd, name = tempfile.mkstemp(prefix=".gridstruct-write-probe-", dir=path)
        probe = Path(name)
        os.close(fd)
        probe.unlink()
    except OSError as error:
        if probe is not None:
            try:
                probe.unlink()
            except OSError:
                pass
        raise UpdateStorageError(role, error) from error
    finally:
        # 探针不应让安装目录指纹看起来发生变化。
        try:
            os.utime(path, ns=original_times)
        except OSError:
            pass


def _cleanup_interrupted_downloads(root: Path) -> None:
    # 只读安装目录内的下载凭据。拿到安装锁后，仍未移交的下载才确定已中断。
    for marker in root.glob(".gridstruct-update-*.downloading"):
        if not re.fullmatch(r"\.gridstruct-update-[a-z0-9_]+", marker.stem):
            continue
        try:
            directory = checked_path(root.parent.resolve(), marker.stem)
            checked_path(root, marker.name)
            if (not directory.is_dir() or directory.samefile(root) or not marker.is_file()
                    or os.path.lexists(directory / ".owner") or os.path.lexists(directory / "backup")
                    or marker.stat().st_size != 32 or marker.read_bytes() != stage_identity(root, directory)):
                continue
            shutil.rmtree(directory)
            marker.unlink()
        except (OSError, ValueError):
            logging.warning("无法核对或清理中断的更新下载，已保留现场")


def _check_update_storage(root: Path) -> None:
    _probe_directory(root, "安装目录")
    _probe_directory(root.parent, "上一级暂存目录")
    data = root / "user-data"
    # 首次运行可能还没有 user-data，不能为了探针改变安装目录时间戳。
    if data.exists():
        _probe_directory(data, "数据目录")


def check_update(root, url=None, *, current_version, progress=None, cancelled=None):
    """以当前运行版本为最低版本。向用户展示返回计划的版本、说明、分层及总字节数。"""
    cancelled = cancelled or Event()
    root = Path(root).absolute()
    try:
        url = normalize_source(url or manifest_url(cleared=url == ""))
    except ValueError as error:
        raise InvalidUpdateAddress("更新地址格式不正确") from error
    if progress:
        progress("checking", 0)
    with locked_install(root):
        _check_update_storage(root)
        _cleanup_interrupted_downloads(root)
        try:
            raw, data = _manifest(url, cancelled, CHECK_ATTEMPTS)
        except NETWORK_ERRORS as error:
            _fallback(url, error, progress)
            url = MANIFEST_URL
            raw, data = _manifest(url, cancelled)
        return _plan(root, url, current_version, raw, data, progress)


def verify(stream, expected, dest=None, on_chunk=None):
    actual = describe(stream, dest, limit=expected["size"], on_chunk=on_chunk)
    if actual["size"] < expected["size"]:
        raise DownloadIncomplete(actual["size"], expected["size"])
    if actual["sha256"] != expected["sha256"]:
        raise HashMismatch("更新文件 SHA-256 不符")


def _fetch_archive(layer, archive, progress, cancelled=None):
    cancelled = cancelled or Event()
    size = layer["size"]
    reported = 0
    first_end = 0

    def report(count):
        nonlocal reported
        reported += count
        if progress:
            progress("downloading", count)

    dest = archive.open("xb")
    try:
        with _TransferSession(layer["url"], cancelled) as session:
            downgraded = False

            def first_request(attempt):
                nonlocal first_end, downgraded
                # 仅未分段的响应可能在中途断流后需要回退进度。
                if attempt or reported:
                    dest.seek(0)
                    dest.truncate()
                    report(-reported)
                report(0)
                first_end = min(session.chunk_size, size) - 1
                headers = {"Range": f"bytes=0-{first_end}", "Accept-Encoding": "identity"}
                try:
                    with _get(layer["url"], headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True,
                              events=(cancelled,), session=session) as response:
                        if response.status == 200:
                            verify(response, layer, dest, report)
                            return None
                        first = _read_range_body(response, 0, first_end, size, (cancelled,))
                        session.cache_url(getattr(response, "url", None))
                except Exception as error:
                    _check_cancelled((cancelled,))
                    if _is_timeout(error) and first_end + 1 > session.fallback_chunk_size:
                        session.downgrade_chunk_size()
                        downgraded = True
                    raise
                dest.write(first)
                report(len(first))
                return attempt

            with dest:
                try:
                    attempt = _retry(first_request, 3, (cancelled,))
                except Exception as error:
                    # 即便前两次遇断连、第 3 次才遇大块超时，也必须给降级后的 512 KiB 重试机会。
                    if not (_is_timeout(error) and downgraded):
                        raise
                    downgraded = False
                    attempt = _retry(first_request, 3, (cancelled,))
                if attempt is not None and first_end + 1 < size:
                    _download_ranges(layer, dest, first_end + 1, report, cancelled, session)
        if attempt is not None:
            with archive.open("rb") as stream:
                verify(stream, layer)
    except BaseException:
        archive.unlink()
        raise


def _read_range_body(response, start, end, size, events=()):
    # 206 缺少 Content-Range 无法确认数据位置，与错位同样按分块失败重试。
    content_range = getattr(response, "headers", {}).get("Content-Range")
    if content_range is None or not re.fullmatch(
        rf"bytes {start}-{end}/{size}", content_range, re.IGNORECASE
    ):
        raise RangeMismatch("更新服务返回的字节范围与请求不符")
    length = end - start + 1
    chunks = []
    remaining = length
    while remaining > 0:
        _check_cancelled(events)
        try:
            part = response.read(min(262144, remaining))
        except Exception:
            _check_cancelled(events)
            raise
        if not part:
            break
        chunks.append(part)
        remaining -= len(part)
    _check_cancelled(events)
    received = length - remaining
    if received != length or getattr(response, "length", None) not in (None, 0):
        raise DownloadIncomplete(received, length)
    response._reusable = True
    return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _download(layer, directory, progress, cancelled):
    archive = directory / "layer.zip"
    _fetch_archive(layer, archive, progress, cancelled)
    if progress:
        progress("verifying", 0)
    files = layer["files"]
    with ZipFile(archive) as zipped:
        if len(zipped.filelist) != len(files) or set(zipped.namelist()) != files.keys():
            raise ValueError("ZIP 条目与清单不符")
        for info in zipped.infolist():
            entry = files[info.filename]
            if (info.orig_filename != info.filename or info.file_size != entry["size"]
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                    or info.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)):
                raise ValueError(f"ZIP 条目类型或大小无效 {info.filename}")
            path = checked_path(directory, "files/" + info.filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipped.open(info) as source, path.open("xb") as dest:
                verify(source, entry, dest, partial(progress, "verifying") if progress else None)
    archive.unlink()


@dataclass(frozen=True)
class StagedUpdate:
    root: Path
    directory: Path
    url: str
    digest: str
    layers: tuple[str, ...]
    baseline: str
    current_version: str

    def __post_init__(self):
        if (self.directory.parent != self.root.parent or self.directory == self.root
                or not self.directory.name.startswith(".gridstruct-update-")):
            raise ValueError("暂存目录无效")

    def discard(self):
        with install_lock(self.root):
            # 已开始备份的包只能由安装事务回滚或提交，不能从设置窗口撤销。
            if not os.path.lexists(self.directory / "backup"):
                self.discard_locked()

    def discard_locked(self):
        marker = checked_path(self.directory, ".owner")
        if marker.is_file() and marker.read_bytes() == stage_identity(self.root, self.directory):
            shutil.rmtree(self.directory)


def stage_update(plan: UpdatePlan, *, progress=None, cancelled=None):
    """只接受用户确认过的计划。复核失败时不下载任何 ZIP，必须重新确认。"""
    cancelled = cancelled or Event()
    try:
        return _stage(plan, plan.url, progress, cancelled)
    except NETWORK_ERRORS as error:
        _fallback(plan.url, error, progress)
        return _stage(plan, MANIFEST_URL, progress, cancelled)


def _stage(plan, url, progress, cancelled):
    if progress:
        progress("checking", 0)
    with locked_install(plan.root):
        raw, data = _manifest(url, cancelled, CHECK_ATTEMPTS if url != MANIFEST_URL else 1)
        if url != plan.url:
            plan = replace(plan, url=url, digest=hashlib.sha256(raw).hexdigest())
        if _plan(plan.root, url, plan.current_version, raw, data, progress) != plan:
            raise UpdateChanged("发布清单或本机安装已变化，请重新确认")
        directory = Path(tempfile.mkdtemp(prefix=".gridstruct-update-", dir=plan.root.parent))
        marker = plan.root / (directory.name + ".downloading")
        try:
            with marker.open("xb") as stream:
                stream.write(stage_identity(plan.root, directory))
            for name in plan.layers:
                _download(data["layers"][name], directory, progress, cancelled)
            (directory / "manifest.json").write_bytes(raw)
            # 等待重启时已不再持锁，凭据随包移交，其他入口不得把它当作下载残留。
            os.replace(marker, directory / ".owner")
            return StagedUpdate(plan.root, directory, plan.url, plan.digest, plan.layers,
                                plan.baseline, plan.current_version)
        except BaseException:
            if directory.exists() and not marker.exists():
                with suppress(OSError):
                    directory.rmdir()
            _cleanup_interrupted_downloads(plan.root)
            raise
