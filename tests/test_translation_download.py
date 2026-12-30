"""在 transport.get 边界模拟下载源，覆盖分块续传、重试、换源、取消与内存上界。HTTP 解析见 check_translation_download。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPMessage
import json
import re
import threading
from time import monotonic, sleep
import tracemalloc

import pytest

from tests.test_update_manifest import APP, DLL, DOCUMENT, MODELS, UPDATER, write
import translation as tr
from translation import download, package, transport

BASE = "https://downloads.example.org/stable"
MANIFEST_URL = f"{BASE}/manifest.json"
ASSET = "https://release-assets.githubusercontent.com/asset?sig=1"
CHUNK = 512


class Reply:
    def __init__(self, status, body=b"", headers=(), step=64):
        self.status = status
        self.headers = HTTPMessage()
        for key, value in headers:
            self.headers[key] = value
        self.body = memoryview(body)
        self.position = 0
        self.step = step

    def _take(self, size):
        size = min(size, self.step, len(self.body) - self.position)
        self.position += size
        return self.body[self.position - size:self.position]

    def read1(self, size):
        return bytes(self._take(size))

    def readinto(self, buffer):
        data = self._take(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class Site:
    """自有源与 GitHub 共用同一份内容，faults 按 (主机, 起点) 逐次消耗。"""

    def __init__(self, body, manifest, part):
        self.body, self.manifest, self.part = memoryview(body), manifest, part
        self.etag = '"v1"'
        self.ranges = True
        self.ignore_range = False
        self.step = 64
        self.calls = []
        self.faults = {}
        self.ahead = 0
        self.lock = threading.Lock()

    @contextmanager
    def get(self, target, headers, deadline, timeout, cancel):
        # 与真实传输一致：已取消的请求在建连前即被拒绝，不算网络请求。
        transport.check(cancel)
        path = target.path + ("?" + target.query if target.query else "")
        with self.lock:
            self.calls.append((target.hostname, path, dict(headers)))
        yield self.route(target, headers, cancel)

    def requests(self, host=None):
        return [call for call in self.calls if host in (None, call[0]) and not call[1].endswith("manifest.json")]

    def route(self, target, headers, cancel):
        if target.path.endswith("manifest.json"):
            fault = self.faults.get("manifest")
            if fault:
                return fault.pop(0)(self, cancel)
            return Reply(200, self.manifest, step=1 << 20) if self.manifest else Reply(404)
        if target.hostname == "github.com":
            return Reply(302, headers=[("Location", ASSET)])
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", headers.get("Range", "bytes=0-"))
        start = int(match[1])
        end = int(match[2]) if match[2] else len(self.body) - 1
        if self.part.exists():
            # 在途窗口：已发出请求的起点与已落盘前缀的距离。
            with self.lock:
                self.ahead = max(self.ahead, start - self.part.stat().st_size)
        fault = self.faults.get((target.hostname, start))
        if fault:
            return fault.pop(0)(self, start, end, cancel)
        return self.slice(start, end, headers)

    def slice(self, start, end, headers, etag=None):
        etag = etag or self.etag
        common = [("Content-Type", "application/zip"), ("ETag", etag)]
        if (not self.ranges or self.ignore_range or "Range" not in headers
                or headers.get("If-Range", etag) != etag):
            extra = [("Accept-Ranges", "bytes")] if self.ranges else []
            return Reply(200, self.body, [*common, *extra, ("Content-Length", str(len(self.body)))], self.step)
        data = self.body[start:end + 1]
        return Reply(206, data, [*common, ("Content-Range", f"bytes {start}-{end}/{len(self.body)}"),
                                 ("Content-Length", str(len(data)))], self.step)


def disconnect(site, start, end, cancel):
    raise ConnectionResetError


def short(site, start, end, cancel):
    reply = site.slice(start, end, {"Range": ""})
    reply.body = reply.body[:-7]
    return reply


def misaligned(site, start, end, cancel):
    reply = site.slice(start + 1, end + 1, {"Range": ""})
    return reply


def unavailable(site, start, end, cancel):
    return Reply(503)


def missing_range(site, start, end, cancel):
    reply = site.slice(start, end, {"Range": f"bytes={start}-{end}"})
    del reply.headers["Content-Range"]
    return reply


def changed(site, start, end, cancel):
    return site.slice(start, end, {"Range": ""}, etag='"v2"')


@pytest.fixture
def site(tmp_path, monkeypatch):
    from tools import check_translation_package as fixtures
    from tools.build_release_manifest import build_release

    fixture = fixtures.OfflineInstall()
    fixture.setUp()
    bundle = tmp_path / "bundle"
    for path in (APP, DOCUMENT, UPDATER, DLL, *MODELS):
        write(bundle, path, path.encode())
    data = build_release(bundle, tmp_path / "site", "2.0", "更新", BASE, fixture.source)
    monkeypatch.setattr(download, "_CHUNK", CHUNK)
    monkeypatch.setattr(download, "_BACKOFF", 0)
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    part = fixture.data / "translation" / ".download" / "package.part"
    result = Site(fixture.original, json.dumps(data).encode(), part)
    result.pack = data["translation"]["url"]
    result.data = fixture.data
    monkeypatch.setattr(transport, "get", result.get)
    yield result
    fixture.doCleanups()


def run(site, **options):
    return tr.download_package(site.data, update_url=MANIFEST_URL, **options)


def chunk_starts(site, host):
    return [int(re.match(r"bytes=(\d+)", h["Range"])[1]) for _, _, h in site.requests(host) if "Range" in h]


def test_parallel_chunks_retry_and_install(site):
    size = len(site.body)
    site.faults = {("downloads.example.org", CHUNK * n): [fault]
                   for n, fault in enumerate((disconnect, short, misaligned, unavailable, missing_range), 2)}
    stages = []
    assert run(site, on_stage=stages.append)
    tr.verify_install(site.data)
    assert tr.download_state(site.data) == (False, False)
    calls = site.requests()
    assert {host for host, _, _ in calls} == {"downloads.example.org"}
    first, *chunks = calls
    assert first[2]["Range"] == f"bytes=0-{CHUNK - 1}" and "If-Range" not in first[2]
    for host, path, headers in calls:
        assert headers["User-Agent"] == "GridStruct-V2" and headers["Accept-Encoding"] == "identity"
    for _, path, headers in chunks:
        start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
        assert start % CHUNK == 0 and end == min(start + CHUNK, size) - 1 and "If-Range" not in headers
    # 只重试失败块，且自有源所有尝试（含重试）均不拼查询参数。
    pack_path = site.pack.removeprefix("https://downloads.example.org")
    assert all("?" not in path for _, path, _ in calls)
    for n in (2, 3, 4, 5, 6):
        paths = [path for _, path, h in chunks if h["Range"].startswith(f"bytes={CHUNK * n}-")]
        assert paths == [pack_path, pack_path]
    assert sorted(set(chunk_starts(site, None))) == list(range(0, size, CHUNK))
    assert site.ahead <= download._WINDOW * CHUNK
    assert stages[-1].endswith("（100%）") or any("100%" in s for s in stages)


def test_beta_source_normalizes_manifest_path(site):
    site.calls.clear()
    source = download._source("https://downloads.example.org/beta", lambda: False)
    assert source and site.calls[0][1] == "/beta/manifest.json"


def test_first_range_retries_without_query(site):
    site.faults["downloads.example.org", 0] = [disconnect, short]
    stages = []
    assert run(site, on_stage=stages.append)
    tr.verify_install(site.data)
    calls = site.requests()
    assert calls[:3] == [calls[0]] * 3
    assert calls[0][2]["Range"] == f"bytes=0-{CHUNK - 1}"
    assert all(host == "downloads.example.org" and "?" not in path for host, path, _ in calls)
    assert not any("备用源" in stage or "GitHub" in stage for stage in stages)


def test_cancel_before_first_retry(site):
    cancelled = threading.Event()

    def interrupt(*args):
        cancelled.set()
        return Reply(503)

    site.faults["downloads.example.org", 0] = [interrupt]
    with pytest.raises(tr.TranslationCancelled):
        run(site, cancel=cancelled.is_set)
    assert len(site.requests()) == 1 and tr.download_state(site.data) == (False, False)


@pytest.mark.parametrize("bad", ["start", "end", "total", "duplicate", "length"])
def test_first_range_rejects_invalid_response(site, bad):
    def malformed(site, start, end, cancel):
        reply = site.slice(start, end, {"Range": ""})
        if bad == "length":
            reply.headers.replace_header("Content-Length", str(CHUNK + 1))
        else:
            if bad != "duplicate":
                del reply.headers["Content-Range"]
            start = 1 if bad == "start" else start
            end = end + 1 if bad == "end" else end
            size = len(site.body) + 1 if bad == "total" else len(site.body)
            reply.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return reply

    site.faults["downloads.example.org", 0] = [malformed] * 3
    with pytest.raises(tr.TranslationError, match="校验"):
        run(site)
    assert tr.download_state(site.data) == (False, False) and not tr.is_installed(site.data)
    assert {host for host, _, _ in site.calls} == {"downloads.example.org"}


def test_fallback_diagnostics_redact_both_sources(site, caplog):
    def timeout(*args):
        raise TimeoutError("https://user:secret@downloads.example.org/pack?sig=private")

    site.faults["downloads.example.org", 0] = [timeout] * 3
    site.faults["release-assets.githubusercontent.com", 0] = [unavailable] * 3
    stages = []
    with pytest.raises(tr.TranslationError) as failure:
        run(site, on_stage=stages.append)
    assert len(site.requests("downloads.example.org")) == len(site.requests("github.com")) == 3
    assert "主源首段" in caplog.text and "连接或响应头：TimeoutError" in caplog.text
    assert "备用源首段" in caplog.text and "HTTP 503" in caplog.text
    assert stages == ["已切换到备用源下载翻译包…"]
    for secret in ("secret", "sig=", "example.org", "github", "private"):
        assert secret not in (caplog.text + str(failure.value)).lower()


def test_manifest_retry_and_github_fallback(site):
    # 清单超时重试后仍走自有源；明确的错误状态立即换到 GitHub。
    site.faults["manifest"] = [lambda s, c: (_ for _ in ()).throw(TimeoutError)] * 2
    assert run(site)
    manifests = [c for c in site.calls if c[1].endswith("manifest.json")]
    assert len(manifests) == 3 and all("?" not in path for _, path, _ in manifests)
    assert {c[0] for c in site.requests()} == {"downloads.example.org"}

    tr.uninstall_package(site.data)
    site.calls.clear()
    site.faults = {"manifest": [lambda s, c: Reply(503)],
                   ("release-assets.githubusercontent.com", CHUNK * 3): [disconnect]}
    stages = []
    assert run(site, on_stage=stages.append)
    assert "已切换到备用源下载翻译包…" in stages
    assert len([c for c in site.calls if c[1].endswith("manifest.json")]) == 1
    hosts = [host for host, _, _ in site.requests()]
    # 首块通过 github.com 白名单校验后缓存签名 CDN 地址，后续分块（含单块重试）直连 CDN 且不拼额外参数。
    assert set(hosts) == {"github.com", "release-assets.githubusercontent.com"}
    assert hosts.count("github.com") == 1
    assert hosts.count("release-assets.githubusercontent.com") > 1
    assert not any("?" in path for host, path, _ in site.calls if host != "release-assets.githubusercontent.com")
    assert chunk_starts(site, "release-assets.githubusercontent.com").count(CHUNK * 3) == 2


def test_no_range_support_streams_whole_file(site):
    site.ranges = False
    assert run(site)
    assert len(site.requests()) == 1 and site.requests()[0][2]["Range"] == f"bytes=0-{CHUNK - 1}"


def test_proxy_ignoring_range_falls_back_to_stream(site):
    # 即便 200 声明 Accept-Ranges: bytes，也应直接读完这条流。
    site.ignore_range = True
    assert run(site)
    tr.verify_install(site.data)
    assert tr.download_state(site.data) == (False, False)
    calls = site.requests()
    assert all("?" not in path for _, path, _ in calls)
    assert {host for host, _, _ in calls} == {"downloads.example.org"}
    assert len(calls) == 1 and calls[0][2]["Range"] == f"bytes=0-{CHUNK - 1}"

    # 若只有后续请求被忽略，停止并发并清除前缀，只再请求一次顺序流。
    tr.uninstall_package(site.data)
    site.calls.clear()
    site.ignore_range = False
    site.faults["downloads.example.org", CHUNK] = [lambda s, *a: s.slice(0, len(s.body) - 1, {})]
    assert run(site)
    tr.verify_install(site.data)
    calls = site.requests()
    assert 2 <= len(calls) - 1 <= download._WINDOW + 1
    assert all("Range" in headers for _, _, headers in calls[:-1]) and "Range" not in calls[-1][2]

    # 即使已有续传残件且代理持续忽略 Range，也能平滑清空并完整流式下载成功。
    tr.uninstall_package(site.data)
    site.ignore_range = False
    site.faults[("downloads.example.org", CHUNK * 4)] = [disconnect] * 3
    with pytest.raises(tr.TranslationError, match="中断"):
        run(site)
    assert tr.can_resume_download(site.data)
    site.calls.clear()
    site.ignore_range = True
    assert run(site)
    tr.verify_install(site.data)
    calls = site.requests()
    assert len(calls) == 1 and calls[0][2]["Range"] == f"bytes={CHUNK * 4}-{CHUNK * 5 - 1}"
    assert all("?" not in path for _, path, _ in calls)


def test_resume_prefix_and_etag_change(site):
    site.faults[("downloads.example.org", CHUNK * 6)] = [disconnect] * 3
    with pytest.raises(tr.TranslationError, match="中断"):
        run(site)
    assert tr.can_resume_download(site.data)
    assert site.part.stat().st_size == CHUNK * 6
    site.calls.clear()
    assert run(site)
    _, path, headers = site.requests()[0]
    assert (headers["Range"], headers["If-Range"]) == (f"bytes={CHUNK * 6}-{CHUNK * 7 - 1}", '"v1"')
    assert min(chunk_starts(site, None)) == CHUNK * 6

    # ETag 变化：If-Range 不匹配时整包从头写入，残件不会混入旧版本字节。
    tr.uninstall_package(site.data)
    site.faults[("downloads.example.org", CHUNK * 6)] = [disconnect] * 3
    with pytest.raises(tr.TranslationError, match="中断"):
        run(site)
    site.etag = '"v2"'
    site.calls.clear()
    assert run(site)
    first = site.requests()[0][2]
    assert first["If-Range"] == '"v1"' and len(site.requests()) == 1


@pytest.mark.parametrize("fault", [changed, misaligned, missing_range])
def test_bad_resume_response_discards_prefix(site, fault):
    site.faults["downloads.example.org", CHUNK] = [disconnect] * 3
    with pytest.raises(tr.TranslationError, match="中断"):
        run(site)
    assert tr.can_resume_download(site.data)
    site.faults["downloads.example.org", CHUNK] = [fault]
    with pytest.raises(tr.TranslationError, match="已变化|续传校验"):
        run(site)
    assert tr.download_state(site.data) == (False, False) and not tr.is_installed(site.data)


def test_changed_mid_download_and_bad_digest_clear_cache(site):
    site.faults[("downloads.example.org", CHUNK * 4)] = [changed]
    with pytest.raises(tr.TranslationError, match="已变化"):
        run(site)
    assert tr.download_state(site.data) == (False, False)

    site.body = memoryview(bytes(len(site.body)))
    with pytest.raises(tr.TranslationError, match="安装包不完整"):
        run(site)
    assert tr.download_state(site.data) == (False, False) and not tr.is_installed(site.data)


def test_untrusted_redirects_rejected(site):
    evil = [(lambda s, *a: Reply(302, headers=[("Location", "https://evil.example.org/x")]))]
    site.faults[("downloads.example.org", CHUNK * 2)] = evil * 3
    with pytest.raises(tr.TranslationError, match="不受信"):
        run(site)
    site.faults = {"manifest": [lambda s, c: Reply(404)],
                   ("release-assets.githubusercontent.com", CHUNK): evil}
    with pytest.raises(tr.TranslationError, match="不受信"):
        run(site)
    assert "evil.example.org" not in {host for host, _, _ in site.calls}


def test_cancel_stops_new_requests(site):
    cancel, blocked = threading.Event(), threading.Event()

    def stall(site, start, end, cancel_check):
        blocked.set()
        while True:
            transport.check(cancel_check)
            sleep(.01)

    for n in range(2, 20):
        site.faults[("downloads.example.org", CHUNK * n)] = [stall]
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(run, site, cancel=cancel.is_set)
        assert blocked.wait(5)
        cancel.set()
        start = monotonic()
        with pytest.raises(tr.TranslationCancelled):
            task.result(timeout=2)
        assert monotonic() - start < 1
    count = len(site.calls)
    sleep(.3)
    assert len(site.calls) == count
    assert not [t for t in threading.enumerate() if t.name.startswith("translation-download")]
    assert tr.download_state(site.data) == (False, False)


@pytest.mark.parametrize("expired_status", [403, 410])
def test_github_redirect_cache_expiry_refreshes_through_whitelist(site, expired_status):
    """缓存的签名 CDN 地址遇到 403/410 时清缓存，回退 github.com 重过白名单并更新缓存。"""
    site.faults = {
        "manifest": [lambda s, c: Reply(404)],
        ("release-assets.githubusercontent.com", CHUNK * 2): [lambda s, *a: Reply(expired_status)],
    }
    assert run(site)
    tr.verify_install(site.data)
    hosts = [host for host, _, _ in site.requests()]
    assert 2 <= hosts.count("github.com") <= 1 + download._WORKERS
    assert hosts.count("github.com") < hosts.count("release-assets.githubusercontent.com")
    assert chunk_starts(site, "release-assets.githubusercontent.com").count(CHUNK * 2) == 2


def test_memory_stays_bounded(tmp_path, monkeypatch):
    # 真实 4 MiB 分块参数下合成 64 MiB 包（16 块 > 窗口 12）：内存只随在途窗口增长，与文件大小无关。
    size = 64 * 1024 * 1024
    body = bytes(range(256)) * (size // 256)
    monkeypatch.setattr(package, "ARCHIVE_BYTES", size)
    monkeypatch.setattr(package, "ARCHIVE_SHA256", sha256(body).hexdigest())
    monkeypatch.setattr("socket.socket.connect", lambda *a: pytest.fail("意外联网"))
    data = tmp_path / "user-data"
    digests = []

    def install(stream, *args, **kwargs):
        digest = sha256()
        while block := stream.read(1 << 20):
            digest.update(block)
        digests.append(digest.hexdigest())
        return True

    monkeypatch.setattr(package, "install_package", install)
    site = Site(body, None, data / "translation" / ".download" / "package.part")
    site.step = 64 * 1024
    monkeypatch.setattr(transport, "get", site.get)
    tracemalloc.start()
    try:
        assert tr.download_package(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert digests == [package.ARCHIVE_SHA256]
    calls = site.requests("release-assets.githubusercontent.com")
    assert len(calls) == 16 and calls[0][2]["Range"] == f"bytes=0-{download._CHUNK - 1}"
    assert peak < (download._WINDOW + 3) * download._CHUNK, peak
