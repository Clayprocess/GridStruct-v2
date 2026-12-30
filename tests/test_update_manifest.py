"""真实 onedir 布局、发布 CLI 和安装目录断言，全程不连接实际分发站。"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://updates.example.org/releases"
APP = "GridStruct-V2.exe"
DOCUMENT = "GridStruct-Doc.exe"
UPDATER = "GridStruct-Updater.exe"
QML = "_internal/qml/Settings.qml"
MODELS = [
    f"_internal/assets/models/{name}.onnx"
    for name in ("PP-OCRv6_rec_small", "PP-OCRv6_det_small", "slanet-plus")
]
DLL = "_internal/PySide6/Qt6Core.dll"
USER = "user-data/translation/pack/model.gguf"


def request_url(url):
    return url.full_url if hasattr(url, "full_url") else url


def test_prerelease_version_order_and_rejection():
    from update import version_key

    versions = ["0.5.3", "0.5.4-alpha", "0.5.4-alpha.1", "0.5.4-beta.1", "0.5.4-nightly.3",
                "0.5.4-pre.1.2", "0.5.4-pre.1.10", "0.5.4-rc.1", "0.5.4-rc.2", "0.5.4-rc.10", "0.5.4"]
    keys = list(map(version_key, versions))
    assert all(left < right for left, right in zip(keys, keys[1:]))
    for invalid in ("0.5.4-", "0.5.4-rc.", "0.5-beta.1", "0.5.4-rc..1", "0.5.4-../x", "0.5.4-pre.-1"):
        with pytest.raises(ValueError):
            version_key(invalid)


@pytest.mark.parametrize("current", ["2.0.0-pre.2", "2.0.0-pre.10", "2.0.0"])
def test_prerelease_version_floor(bundle, site, current):
    from update import UpdateChanged, check_update

    publish_next(bundle, site, "2.0.0-pre.2")
    write(bundle, APP, b"different")
    with pytest.raises(UpdateChanged):
        check_update(bundle, current_version=current)
    assert site[2] == [BASE + "/manifest.json"]


def test_prerelease_manifest_roundtrip(bundle, tmp_path):
    from tools.build_release_manifest import build_release
    from update import parse_manifest

    version = "0.5.4-preview.1.2"
    data = build_release(bundle, tmp_path / "release", version, "预发布", BASE)
    parsed = parse_manifest((tmp_path / "release/manifest.json").read_bytes(), BASE + "/manifest.json")
    assert parsed["version"] == version
    assert all(entry["url"].startswith(f"{BASE}/") for entry in data["layers"].values())


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("https://downloads.clayclay.cc", "https://downloads.clayclay.cc/stable/manifest.json"),
        ("https://downloads.clayclay.cc/", "https://downloads.clayclay.cc/stable/manifest.json"),
        ("https://downloads.clayclay.cc/beta", "https://downloads.clayclay.cc/beta/manifest.json"),
        ("https://downloads.clayclay.cc/beta/", "https://downloads.clayclay.cc/beta/manifest.json"),
        ("https://downloads.clayclay.cc/stable", "https://downloads.clayclay.cc/stable/manifest.json"),
        (BASE, BASE + "/manifest.json"),
        (BASE + "/manifest.json", BASE + "/manifest.json"),
        (BASE + "/dev-2/app_1.0/", BASE + "/dev-2/app_1.0/manifest.json"),
        (BASE + "/%E4%B8%AD/manifest.json", BASE + "/%E4%B8%AD/manifest.json"),
        ("HTTPS://DOWNLOADS.CLAYCLAY.CC/beta/manifest.json", "https://downloads.clayclay.cc/beta/manifest.json"),
    ],
)
def test_normalize_update_source(source, expected):
    from update import normalize_source

    assert normalize_source(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "https://-bad.example/beta", "https://bad-.example/", "https://bad..example/",
        "https://bad_host/beta", "https://999.1.2.3/stable", "https://user@example.org/",
        BASE + "/../x", BASE + "/./x", BASE + "//a", BASE + "/%2E%2e", BASE + "/%5c",
        BASE + "/%252f", BASE + "/%2F", BASE + "/%00", BASE + "/%GG", BASE + "/bad\\path",
        BASE + "/a b", BASE + "/<bad>", BASE + "/manifest.json/", BASE + "?",
        "https://downloads.clayclay.cc/beta?channel=1",
        "https://downloads.clayclay.cc/beta#fragment",
        "http://downloads.clayclay.cc/beta",
    ],
)
def test_reject_invalid_update_source(source):
    from update import normalize_source

    with pytest.raises(ValueError):
        normalize_source(source)


def write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "便携版"
    for name in (APP, DOCUMENT, UPDATER, QML, *MODELS, DLL, USER, "user-data/settings.ini"):
        write(root, name, name.encode())
    return root


def build(bundle, output):
    subprocess.run(
        [sys.executable, ROOT / "tools/build_release_manifest.py", bundle,
         "--output", output, "--version", "2.1.0", "--notes", "修订识别",
         "--base-url", BASE],
        check=True,
    )
    return json.loads((output / "manifest.json").read_bytes())


def stage_site(root):
    from update import check_update, stage_update

    plan = check_update(root, current_version="1.0")
    return stage_update(plan) if plan else None


def test_reproducible_base_library_and_legacy_layers(bundle, tmp_path):
    import py_compile
    from zipfile import ZipInfo, ZIP_DEFLATED
    from tools.build_portable import normalize_runtime, sha256
    from tools.build_release_manifest import build_release
    from update import parse_manifest

    archive = bundle / "_internal/base_library.zip"
    record = "_internal/numpy.dist-info/RECORD"
    hashes = []
    releases = []
    for index, names in enumerate((("sample", "other"), ("other", "sample"))):
        with ZipFile(archive, "w") as library:
            for name in names:
                source = tmp_path / f"{name}.py"
                source.write_text("answer = 42")
                pyc = py_compile.compile(str(source), dfile=source.name, doraise=True,
                                         invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
                info = ZipInfo(f"{name}.pyc", (2024 + index, 1, 1, 0, 0, 0))
                library.writestr(info, Path(pyc).read_bytes(), compress_type=ZIP_DEFLATED)
        write(bundle, record, (f"../../Scripts/f2py.exe,sha256={index},1\r\n"
                               '"numpy/a,b.py",sha256=abc,2\r\n').encode())
        normalize_runtime(bundle / "_internal")
        assert (bundle / record).read_bytes() == b'"numpy/a,b.py",sha256=abc,2\r\n'
        hashes.append(sha256(archive))
        subprocess.run([sys.executable, "-I", "-c",
                        "import sys; sys.path.insert(0, sys.argv[1]); import sample; assert sample.answer == 42",
                        archive], check=True)
        output = tmp_path / f"release-{index}"
        write(bundle, APP, bytes([index]))
        build_release(bundle, output, f"0.3.{index + 2}", "", BASE)
        # 增加应用入口后仍沿用协议 1 的分层规则，基础库必须留在 runtime。
        data = parse_manifest((output / "manifest.json").read_bytes(), BASE + "/manifest.json")
        assert data["schema"] == 1
        assert set(data["layers"]["runtime"]["files"]) == {DLL, "_internal/base_library.zip", record}
        releases.append(data["layers"])
    assert hashes[0] == hashes[1]
    assert releases[0]["runtime"] == releases[1]["runtime"]
    assert releases[0]["app"] != releases[1]["app"]


@pytest.mark.parametrize("fault", ["short", "reset", "incomplete", "timeout", "ssl_eof"])
def test_retry_only_failed_layer(bundle, site, monkeypatch, fault):
    from http.client import IncompleteRead
    from ssl import SSLEOFError
    from update import check_update, stage_update
    from urllib.request import OpenerDirector

    _, data, requests = site
    write(bundle, APP, b"old")
    write(bundle, DLL, b"old")
    plan = check_update(bundle, current_version="1")
    write(bundle, "user-data/settings.ini", b"new settings")
    write(bundle, "user-data/update.log", b"previous failure")
    write(bundle, "extra.txt", b"unmanaged")
    (bundle / DOCUMENT).touch()
    runtime = data["layers"]["runtime"]["url"]
    original = OpenerDirector.open

    def fetch(self, url, **kwargs):
        response = original(self, url, **kwargs)
        url = request_url(url)
        if url == runtime and requests.count(url) == 1:
            if fault == "short":
                response.truncate(10)
            else:
                def fail(size):
                    raise {"reset": ConnectionResetError(), "timeout": TimeoutError(), "ssl_eof": SSLEOFError(),
                           "incomplete": IncompleteRead(b"partial")}[fault]
                response.read = fail
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    progress = []
    stage = stage_update(plan, progress=lambda phase, size: progress.append((phase, size)))
    # 自有源重试保持原地址，不拼查询参数，避免被只放行固定路径的网关拒绝。
    assert requests[2:] == [data["layers"]["app"]["url"], runtime, runtime]
    assert sum(count for phase, count in progress if phase == "downloading") == plan.size
    assert (stage.directory / "files" / DLL).read_bytes() == DLL.encode()
    stage.discard()


def test_manifest_retry_recovers_before_fallback(bundle, site, monkeypatch):
    from urllib.request import OpenerDirector
    from update import check_update
    from update.client import MANIFEST_TIMEOUT

    _, _, requests = site
    custom = BASE + "/manifest.json"
    original = OpenerDirector.open
    failures = []
    timeouts = []

    def fetch(self, url, **kwargs):
        timeouts.append(kwargs["timeout"])
        target = request_url(url)
        if target == custom and not failures:
            failures.append(target)
            raise TimeoutError
        return original(self, url, **kwargs)

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    write(bundle, APP, b"old")
    plan = check_update(bundle, custom, current_version="1")
    assert plan.url == custom and failures == [custom] and requests == [custom]
    assert timeouts == [MANIFEST_TIMEOUT] * 2
    assert 0 < MANIFEST_TIMEOUT <= 15


def test_retry_closes_http_error_before_next_request(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from update import client

    body = BytesIO()
    error = HTTPError(BASE, 503, "busy", {}, body)
    event = client.Event()
    monkeypatch.setattr(event, "wait", lambda seconds: False)

    def fetch(attempt):
        if not attempt:
            raise error
        assert body.closed

    client._retry(fetch, 2, (event,))


@pytest.mark.parametrize("host", ["updates.example.org", "github.com", "release-assets.githubusercontent.com"])
def test_chunk_retry_keeps_url(monkeypatch, host):
    from update import client

    urls = []

    def read(url, start, end, size, events):
        urls.append(url)
        if len(urls) < 3:
            raise TimeoutError
        return b"ok"

    monkeypatch.setattr(client, "_read_range", read)
    event = client.Event()
    monkeypatch.setattr(event, "wait", lambda seconds: False)
    url = f"https://{host}/layer.zip"
    assert client._fetch_chunk(url, 2, 3, 4, (event,)) == b"ok"
    assert urls == [url] * 3


@pytest.mark.parametrize("fault, offset", [("reset", 8), ("short", 8), ("range", 8), ("range", 0), ("total", 0), ("total", 8),
                                           ("missing", 0), ("missing", 8)])
def test_ranged_download_retries_chunk(bundle, site, monkeypatch, fault, offset):
    from io import BytesIO
    from urllib.request import OpenerDirector
    from update import check_update, stage_update
    from update import client as update_client

    output, data, _ = site
    monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", BASE + "/manifest.json")
    monkeypatch.setattr(update_client, "CHUNK_SIZE", 8)
    monkeypatch.setattr(update_client, "DOWNLOAD_WORKERS", 2)
    write(bundle, APP, b"old")
    archive_body = (output / data["layers"]["app"]["url"].split("/")[-1]).read_bytes()
    ranges = []
    failed = set()
    original = OpenerDirector.open

    def fetch(self, url, **kwargs):
        target = request_url(url)
        if target == BASE + "/manifest.json":
            return original(self, url, **kwargs)
        assert any(key.lower() == "user-agent" and value == "GridStruct-V2" for key, value in url.headers.items())
        header = url.headers.get("Range")
        first, last = map(int, header.removeprefix("bytes=").split("-"))
        ranges.append((first, last))
        body = archive_body[first:last + 1]
        response = BytesIO(body)
        response.status = 206
        response.headers = {"Content-Range": f"bytes {first}-{last}/{len(archive_body)}"}
        if first == offset and first not in failed:
            failed.add(first)
            if fault == "reset":
                raise ConnectionResetError
            if fault == "short":
                response.truncate(len(body) - 1)
            if fault == "total":
                response.headers = {"Content-Range": f"bytes {first}-{last}/{len(archive_body) + 1}"}
                response.read = lambda size: pytest.fail("总长错误不应读取正文")
            if fault == "range":
                response.headers["Content-Range"] = f"bytes {first + 1}-{last + 1}/{len(archive_body)}"
                response.read = lambda size: pytest.fail("错误范围不应读取正文")
            if fault == "missing":
                # 206 缺少 Content-Range 时长度吻合也不能放行。
                response.headers = {}
                response.read = lambda size: pytest.fail("缺少字节范围不应读取正文")
        assert "?" not in target
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    plan = check_update(bundle, current_version="1")
    progress = []
    stage = stage_update(plan, progress=lambda phase, size: progress.append((phase, size)))
    assert ranges.count((offset, offset + 7)) == 2
    assert len(ranges) == len(set(ranges)) + 1
    assert {first for first, _ in ranges} == set(range(0, plan.size, 8))
    assert all(last == min(plan.size, first + 8) - 1 for first, last in ranges)
    assert stage.directory.joinpath("files", APP).read_bytes() == APP.encode()
    assert sum(size for phase, size in progress if phase == "downloading") == plan.size
    stage.discard()


def test_cancel_during_backoff(monkeypatch):
    from concurrent.futures import CancelledError
    from threading import Event
    from update import client

    cancelled = Event()
    calls = []

    def fail(attempt):
        calls.append(attempt)
        raise TimeoutError

    def cancel(seconds):
        cancelled.set()
        return True

    monkeypatch.setattr(cancelled, "wait", cancel)
    with pytest.raises(CancelledError):
        client._retry(fail, 3, (cancelled,))
    assert calls == [0]


def test_cancel_manifest_job_stops_retries(bundle, monkeypatch):
    from threading import Event
    from urllib.request import OpenerDirector
    from settings.dialog import _UpdateJob

    started, release = Event(), Event()
    requests = []

    def fetch(self, request, **kwargs):
        requests.append(request.full_url)
        started.set()
        assert release.wait(5)
        raise TimeoutError

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    job = _UpdateJob(bundle, BASE + "/manifest.json", None)
    assert started.wait(5)
    job.cancel()
    release.set()
    assert job.future.result(timeout=5) is None
    assert requests == [BASE + "/manifest.json"]


@pytest.mark.parametrize("cancel", [True, False])
def test_job_exit_stops_blocked_chunk(bundle, site, monkeypatch, cancel):
    from io import BytesIO
    from threading import Event
    from urllib.request import OpenerDirector
    from settings.dialog import _UpdateJob
    from update import client

    output, data, _ = site
    layer = data["layers"]["app"]
    body = (output / layer["url"].split("/")[-1]).read_bytes()
    write(bundle, APP, b"old")
    plan = client.check_update(bundle, current_version="1")
    width = (len(body) + 2) // 3
    monkeypatch.setattr(client, "CHUNK_SIZE", width)
    original = OpenerDirector.open
    blocked, third, release, finish = (Event() for _ in range(4))
    urls = []
    futures = []
    submit = client.ThreadPoolExecutor.submit

    def track(pool, *args):
        future = submit(pool, *args)
        futures.append(future)
        return future

    def fetch(self, request, **kwargs):
        if request.full_url == plan.url:
            return original(self, request, **kwargs)
        urls.append(request.full_url)
        start = int(request.headers["Range"].split("=")[1].split("-")[0])
        if start == width:
            blocked.set()
            assert release.wait(5)
            raise TimeoutError
        if start:
            third.set()
            assert finish.wait(5)
            if not cancel:
                raise ValueError("分块响应无效")
        response = BytesIO(body[start:start + width])
        response.status = 206
        response.headers = {"Content-Range": f"bytes {start}-{min(start + width, len(body)) - 1}/{len(body)}"}
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    monkeypatch.setattr(client.ThreadPoolExecutor, "submit", track)
    job = _UpdateJob(bundle, plan.url, plan)
    try:
        assert blocked.wait(5) and third.wait(5)
        if cancel:
            job.cancel()
        finish.set()
        result = job.future.result(timeout=3)
        assert result is None if cancel else isinstance(result, str)
    finally:
        release.set()
        finish.set()
    for future in futures:
        if not future.cancelled():
            future.exception(timeout=5)
    assert urls == [layer["url"]] * 3
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


@pytest.mark.parametrize("corrupt", [False, True])
def test_chunk_window_and_outer_retry(tmp_path, monkeypatch, corrupt):
    from io import BytesIO
    from urllib.request import OpenerDirector
    from update import client

    body = bytes(range(64))
    layer = dict(size=len(body), sha256=hashlib.sha256(body).hexdigest(), url=BASE + "/app.zip")
    archive = tmp_path / "layer.zip"
    monkeypatch.setattr(client, "CHUNK_SIZE", 1)
    monkeypatch.setattr(client, "DOWNLOAD_WORKERS", 2)
    submit = client.ThreadPoolExecutor.submit
    pending = peak = 0
    requests = []

    def track(pool, *args):
        nonlocal pending, peak
        pending += 1
        peak = max(peak, pending)
        return submit(pool, *args)

    def progress(phase, count):
        nonlocal pending
        if count and pending:
            pending -= 1

    def fetch(self, request, **kwargs):
        start = int(request.headers["Range"].split("=")[1].split("-")[0])
        requests.append((start, request.full_url))
        if start == 1 and [s for s, _ in requests].count(1) < 3:
            raise TimeoutError
        response = BytesIO(b"x" if corrupt and start == 2 else body[start:start + 1])
        response.status = 206
        response.headers = {"Content-Range": f"bytes {start}-{start}/{len(body)}"}
        return response

    monkeypatch.setattr(client.ThreadPoolExecutor, "submit", track)
    monkeypatch.setattr(OpenerDirector, "open", fetch)
    if corrupt:
        with pytest.raises(ValueError, match="SHA-256"):
            client._fetch_archive(layer, archive, progress)
        assert not archive.exists()
    else:
        client._fetch_archive(layer, archive, progress)
        assert archive.read_bytes() == body
    assert 1 <= peak <= 4
    assert sorted(start for start, _ in requests) == sorted([*range(64), 1, 1])
    assert {url for _, url in requests} == {layer["url"]}


def test_chunk_retry_no_nested_amplification(tmp_path, monkeypatch):
    """移除重复外层重试后，单块持续失败只重试 3 次，不再放大到 3×3=9 次。"""
    from io import BytesIO
    from urllib.request import OpenerDirector
    from update import client

    body = bytes(range(16))
    layer = dict(size=len(body), sha256=hashlib.sha256(body).hexdigest(), url=BASE + "/app.zip")
    archive = tmp_path / "layer.zip"
    monkeypatch.setattr(client, "CHUNK_SIZE", 4)
    monkeypatch.setattr(client, "DOWNLOAD_WORKERS", 2)
    monkeypatch.setattr(client.Event, "wait", lambda self, timeout=None: False)
    attempts = []

    def fetch(self, request, **kwargs):
        start = int(request.headers["Range"].split("=")[1].split("-")[0])
        if start == 4:
            attempts.append(request.full_url)
            raise TimeoutError
        response = BytesIO(body[start:start + 4])
        response.status = 206
        response.headers = {"Content-Range": f"bytes {start}-{start + 3}/{len(body)}"}
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    with pytest.raises(TimeoutError):
        client._fetch_archive(layer, archive, None)
    assert attempts == [layer["url"]] * 3
    assert not archive.exists()


def test_cancel_before_retry(bundle, site):
    from concurrent.futures import CancelledError
    from update import check_update, stage_update

    output, data, requests = site
    layer = data["layers"]["app"]
    write(bundle, APP, b"old")
    plan = check_update(bundle, current_version="1")
    (output / layer["url"].split("/")[-1]).write_bytes(b"short")

    def cancel(phase, count):
        if phase == "downloading" and count < 0:
            raise CancelledError

    with pytest.raises(CancelledError):
        stage_update(plan, progress=cancel)
    assert requests.count(layer["url"]) == 1
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


@pytest.mark.parametrize("fault", ["short", "sha", "json", "schema", "tls", "changed", "address"])
def test_update_error_and_private_log(bundle, site, monkeypatch, fault, caplog):
    from ssl import SSLCertVerificationError
    from urllib.error import URLError
    from urllib.request import OpenerDirector
    from settings.dialog import _UpdateJob
    from update import check_update

    output, data, requests = site
    layer = data["layers"]["app"]
    archive = output / layer["url"].split("/")[-1]
    write(bundle, APP, b"old")
    plan = check_update(bundle, current_version="1")
    url = plan.url
    log = bundle / "user-data/update.log"
    log.write_bytes(b"x" * (256 * 1024) + b"\nprevious\n")
    if fault == "short":
        archive.write_bytes(b"short")
        expected = "下载中断，文件不完整，请检查网络后重试"
        detail = f"downloading DownloadIncomplete 下载不完整，收到 5/{layer['size']}"
    elif fault == "sha":
        archive.write_bytes(bytes(layer["size"]))
        expected = "更新文件 SHA-256 校验失败"
        detail = "downloading HashMismatch 更新文件 SHA-256 不符"
    elif fault in ("json", "schema"):
        data["schema"] = 2
        raw = b"private-key" if fault == "json" else json.dumps(data).encode()
        (output / "manifest.json").write_bytes(raw)
        expected = "更新清单格式错误或协议版本不兼容"
        detail = "checking ManifestError"
    elif fault == "tls":
        original = OpenerDirector.open

        def fetch(self, url, **kwargs):
            if request_url(url) == layer["url"]:
                requests.append(layer["url"])
                raise URLError(SSLCertVerificationError("https://proxy/?token=private-key"))
            return original(self, url, **kwargs)
        monkeypatch.setattr(OpenerDirector, "open", fetch)
        expected = "无法建立安全连接"
        detail = "downloading URLError SSLCertVerificationError"
    elif fault == "changed":
        write(bundle, APP, b"another edit")
        expected = "本机文件或更新清单已变化"
        detail = "checking UpdateChanged"
    else:
        plan = None
        url = "http://invalid/?token=private-key"
        expected = "更新地址格式不正确"
        detail = "checking InvalidUpdateAddress"

    message = _UpdateJob(bundle, url, plan).future.result(timeout=5)
    assert expected in message
    attempts = [url for url in requests if url.split("?", 1)[0] == layer["url"]]
    assert len(attempts) == {"short": 3, "sha": 1, "tls": 1}.get(fault, 0)
    assert log.stat().st_size <= 256 * 1024
    text = log.read_text(encoding="utf-8")
    assert text.startswith("previous\n") and detail in text
    assert "private-key" not in text + message + caplog.text
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


def test_update_log_does_not_overwrite_linked_files(bundle):
    from settings.update_errors import report_update_error

    path = bundle / "user-data/update.log"
    path.hardlink_to(bundle / APP)
    assert "网络" in report_update_error(bundle, "checking", TimeoutError())
    assert (bundle / APP).read_bytes() == APP.encode()


def test_release_cli(bundle, tmp_path):
    output = tmp_path / "release"
    data = build(bundle, output)
    assert (data["version"], data["notes"]) == ("2.1.0", "修订识别")
    expected = {"app": {APP, DOCUMENT, UPDATER, QML}, "models": set(MODELS), "runtime": {DLL}}
    assert data["layers"].keys() == expected.keys()
    for name, paths in expected.items():
        layer = data["layers"][name]
        archive = output / layer["url"].removeprefix(BASE + "/")
        assert archive.stat().st_size == layer["size"]
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == layer["sha256"]
        with ZipFile(archive) as zipped:
            assert set(zipped.namelist()) == layer["files"].keys() == paths
            for path in paths:
                content = (bundle / path).read_bytes()
                assert zipped.read(path) == content
                assert layer["files"][path] == {
                    "size": len(content), "sha256": hashlib.sha256(content).hexdigest()
                }


def test_missing_updater_rejected(bundle, site, tmp_path):
    from tools import build_portable
    from tools.build_release_manifest import build_release
    from update import content_hash, layer_for, parse_manifest

    assert layer_for(UPDATER) == "app"
    (bundle / UPDATER).unlink()
    with pytest.raises(RuntimeError, match=UPDATER):
        build_portable.verify_executables(bundle, "3.0")
    with pytest.raises(ValueError, match=UPDATER):
        build_release(bundle, tmp_path / "bad", "3.0", "", BASE)
    assert not (tmp_path / "bad").exists()

    data = site[1]
    app = data["layers"]["app"]
    del app["files"][UPDATER]
    app["content_sha256"] = content_hash(app["files"])
    with pytest.raises(ValueError, match="缺少"):
        parse_manifest(json.dumps(data).encode(), BASE + "/manifest.json")


def test_portable_licenses_in_release(bundle, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools import build_portable

    packages = {
        "pyside6_webengine-6.12.1.140.dist-info": "licenses/LicenseRef-Qt-Commercial.txt",
        "pyside6_pdf-6.12.1.140.dist-info": "licenses/LicenseRef-Qt-Commercial.txt",
        "PySide6_Essentials-6.12.1.dist-info": "LICENSE",
        "PySide6_Addons-6.12.1.dist-info": "NOTICE",
        "shiboken6-6.12.1.dist-info": "COPYING",
    }
    for directory, file in packages.items():
        write(tmp_path, f"{directory}/{file}", directory.encode())

    def copy_metadata(name, recursive=False):
        if name == "PySide6" and recursive:
            return [(str(tmp_path / directory), directory) for directory in packages]
        return []

    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", SimpleNamespace(copy_metadata=copy_metadata))
    monkeypatch.setattr(build_portable, "sys", SimpleNamespace(base_prefix=tmp_path))
    write(tmp_path, "LICENSE.txt", b"Python")
    build_portable.copy_licenses(bundle)
    files = build(bundle, tmp_path / "release")["layers"]["app"]["files"]
    assert {"licenses/LGPL-3.0.txt", "licenses/GPL-3.0.txt", "licenses/PDFium.txt"} <= files.keys()
    for directory, file in packages.items():
        path = f"licenses/packages/{directory}/{file}"
        if "webengine" in directory:
            assert not (bundle / "licenses/packages" / directory).exists()
        else:
            assert files[path]["sha256"] == hashlib.sha256(directory.encode()).hexdigest()


@pytest.fixture
def site(bundle, tmp_path, monkeypatch):
    from io import BytesIO
    from urllib.request import OpenerDirector
    from tools.build_release_manifest import build_release

    output = tmp_path / "site"
    data = build_release(bundle, output, "2.0", "更新", BASE)
    requests = []

    def fetch(self, url, **kwargs):
        url = request_url(url)
        requests.append(url)
        body = (output / url.removeprefix(BASE + "/").split("?", 1)[0]).read_bytes()
        response = BytesIO(body)
        response.status = 200
        return response

    monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", BASE + "/manifest.json")
    monkeypatch.setattr(OpenerDirector, "open", fetch)
    return output, data, requests


@pytest.mark.parametrize("modified, expected", [
    ([], []), ([APP], ["app"]), ([UPDATER], ["app"]), ([MODELS[1]], ["models"]), ([DLL], ["runtime"]),
    ([APP, MODELS[0], DLL], ["app", "models", "runtime"]),
])
def test_delta(bundle, site, modified, expected):
    output, data, requests = site
    for path in modified:
        write(bundle, path, b"old")
    stage = stage_site(bundle)
    assert requests == [BASE + "/manifest.json"] * (2 if expected else 1) + [data["layers"][n]["url"] for n in expected]
    if not expected:
        assert stage is None
        return
    assert list(stage.layers) == expected
    for path in modified:
        assert (bundle / path).read_bytes() == b"old"
        assert (stage.directory / "files" / path).read_bytes() == path.encode()
    stage.discard()
    assert not stage.directory.exists()

def snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


@pytest.mark.parametrize("fault", ["bad_zip", "short", "oversize", "bad_file", "traversal", "link", "extra"])
def test_reject_before_install(bundle, site, fault):
    import stat
    from zipfile import ZipInfo
    from update import content_hash

    output, data, requests = site
    for name in (APP, DLL):
        write(bundle, name, b"old")
    before = snapshot(bundle)
    layer = data["layers"]["runtime"]
    archive = output / layer["url"].split("/")[-1]
    if fault == "bad_zip":
        layer["sha256"] = "0" * 64
    elif fault in ("short", "oversize"):
        layer["size"] += 1 if fault == "short" else -1
    else:
        with ZipFile(archive, "w") as zipped:
            info = ZipInfo("../escape" if fault == "traversal" else DLL)
            if fault == "link":
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zipped.writestr(info, bytes(len(DLL)) if fault == "bad_file" else DLL.encode())
            if fault == "extra":
                zipped.writestr(USER, b"bad")
        layer["size"] = archive.stat().st_size
        layer["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    layer["content_sha256"] = content_hash(layer["files"])
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_site(bundle)
    assert snapshot(bundle) == before
    assert not (bundle.parent / "escape").exists()
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


@pytest.mark.parametrize("path", [
    "../user-data/settings.ini", "/root", "C:/x", r"_internal\..\escape", "UsEr-DaTa/xxx",
    "_internal/../user-data/file", "_internal/user-data./x", "_internal/USER-D~1/x",
    "_internal/test:ads", "_internal/CON.txt", "_internal/translation/foo",
    "_internal/weights.gguf", "_internal/llama-server.exe",
])
def test_manifest_rejects_paths_before_download(bundle, site, path):
    from update import content_hash

    output, data, requests = site
    layer = data["layers"]["runtime"]
    layer["files"][path] = layer["files"].pop(DLL)
    layer["content_sha256"] = content_hash(layer["files"])
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_site(bundle)
    assert requests == [BASE + "/manifest.json"]


@pytest.mark.parametrize("concurrent_write", [False, True])
def test_stage_marker_creation_failure_preserves_foreign_data(bundle, site, monkeypatch, concurrent_write):
    write(bundle, APP, b"old")
    existing = bundle.parent / ".gridstruct-update-existing"
    existing.mkdir()
    original_open = Path.open

    def fail_marker(path, mode="r", *args, **kwargs):
        if path.suffix == ".downloading" and mode == "xb":
            if concurrent_write:
                (bundle.parent / path.stem / "foreign").write_bytes(b"keep")
            raise PermissionError("marker denied")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_marker)
    with pytest.raises(PermissionError, match="marker denied"):
        stage_site(bundle)
    assert existing.is_dir()
    remaining = set(bundle.parent.glob(".gridstruct-update-*")) - {existing}
    if concurrent_write:
        directory, = remaining
        assert (directory / "foreign").read_bytes() == b"keep"
    else:
        assert not remaining


def test_install_and_repeat(bundle, site):
    from update import apply_staged_update

    users = snapshot(bundle / "user-data")
    write(bundle, APP, b"old")
    (bundle / QML).unlink()
    stamp = (bundle / DLL).stat().st_mtime_ns
    stage = stage_site(bundle)
    apply_staged_update(stage)
    assert not stage.directory.exists()
    assert (bundle / APP).read_bytes() == APP.encode()
    assert (bundle / QML).read_bytes() == QML.encode()
    assert (bundle / DLL).stat().st_mtime_ns == stamp
    assert snapshot(bundle / "user-data") == users
    assert stage_site(bundle) is None

@pytest.mark.parametrize("failure", [DLL, ".gridstruct-installed.json"])
def test_rollback(bundle, site, monkeypatch, failure):
    import os
    from update import apply_staged_update

    write(bundle, APP, b"old")
    write(bundle, DLL, b"locked")
    (bundle / QML).unlink()
    (bundle / QML).parent.rmdir()
    before = snapshot(bundle)
    stage = stage_site(bundle)
    replace = os.replace

    def locked(source, dest):
        if Path(dest) == bundle / failure:
            assert (bundle / APP).read_bytes() == APP.encode()
            assert (bundle / QML).exists()
            raise PermissionError("文件被占用")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(PermissionError, match="占用"):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
    assert not stage.directory.exists()


def test_recheck_on_handoff(bundle, site):
    from update import apply_staged_update

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_site(bundle)
    write(stage.directory / "files", APP, b"changed")
    with pytest.raises(ValueError):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
    assert not stage.directory.exists()


def test_frozen_handoff_and_restart(bundle, site, monkeypatch):
    import os
    from unittest.mock import Mock
    from update import apply_staged_update, handoff

    for name in (APP, UPDATER, DLL):
        write(bundle, name, b"old")
    stage = stage_site(bundle)
    launch = Mock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    cleanup = Mock()
    monkeypatch.setattr("update.apply._cleanup_runner", cleanup)
    worker = handoff(stage, helper=bundle / UPDATER)
    args = launch.call_args.args[0]
    runner = args[0]
    assert runner.parent.parent == bundle.parent and runner.parent not in (bundle, stage.directory)
    assert runner.read_bytes() == (stage.directory / "files" / UPDATER).read_bytes()
    assert runner.read_bytes() != (bundle / UPDATER).read_bytes()
    assert launch.call_args.kwargs["cwd"] == runner.parent
    assert launch.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert args[1:] == [str(os.getpid()), bundle, stage.directory, stage.url, stage.digest,
                        stage.baseline, stage.current_version, *stage.layers]
    cleanup.assert_called_once_with(runner, worker.pid, hashlib.sha256(UPDATER.encode()).hexdigest())
    apply_staged_update(stage, restart=True)
    assert launch.call_args.args[0] == [bundle / APP]
    assert launch.call_args.kwargs["cwd"] == bundle
    assert launch.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert not stage.directory.exists() and runner.read_bytes() == UPDATER.encode()
    for name in (APP, UPDATER, DLL):
        assert (bundle / name).read_bytes() == name.encode()


def test_handoff_launch_failure_keeps_stage(bundle, site, monkeypatch):
    from unittest.mock import Mock
    from update import handoff

    write(bundle, APP, b"old")
    stage = stage_site(bundle)
    before = snapshot(bundle.parent)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=PermissionError("locked")))
    with pytest.raises(PermissionError, match="locked"):
        handoff(stage, helper=bundle / UPDATER)
    assert snapshot(bundle.parent) == before
    stage.discard()


def test_failed_launch_does_not_sweep_foreign_runner_files(bundle, site, monkeypatch):
    from update import handoff

    write(bundle, APP, b"old")
    stage = stage_site(bundle)

    def blocked(args, **kwargs):
        write(args[0].parent, "keep.txt", b"private")
        raise PermissionError("locked")

    monkeypatch.setattr(subprocess, "Popen", blocked)
    with pytest.raises(PermissionError, match="locked"):
        handoff(stage, helper=bundle / UPDATER)
    file, = bundle.parent.glob(".gridstruct-runner-*/keep.txt")
    assert file.read_bytes() == b"private"
    stage.discard()


def test_handoff_rejects_tampered_staged_updater(bundle, site):
    from update import handoff

    write(bundle, APP, b"old")
    stage = stage_site(bundle)
    write(stage.directory / "files", UPDATER, b"tampered")
    with pytest.raises(ValueError, match="暂存更新器校验失败"):
        handoff(stage, helper=bundle / UPDATER)
    stage.discard()


def test_recover_from_installed_updater(bundle, site, monkeypatch):
    import os
    import runpy
    from unittest.mock import Mock

    for name in (APP, UPDATER, DLL):
        write(bundle, name, b"old")
    before = snapshot(bundle)
    stage = stage_site(bundle)
    crash_update(stage, "after_receipt")
    assert (bundle / UPDATER).read_bytes() == UPDATER.encode()

    helper = bundle / UPDATER
    launch = Mock()
    monkeypatch.setattr("update.apply.launch_helper", launch)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(helper))
    monkeypatch.setattr(sys, "argv", [str(helper), "--recover", str(bundle)])
    with pytest.raises(SystemExit) as result:
        runpy.run_module("update.restart", run_name="__main__")
    assert result.value.code == 0
    launch.assert_called_once_with(helper, ["--recover-after", str(os.getppid()), bundle])
    assert stage.directory.exists()
    monkeypatch.undo()
    parent = subprocess.Popen([sys.executable, "-c", "pass"])
    parent.wait(timeout=10)
    subprocess.run([sys.executable, "-m", "update.restart", "--recover-after", str(parent.pid), bundle],
                   cwd=ROOT, check=True, timeout=15)
    assert snapshot(bundle) == before and not stage.directory.exists()


def test_restart_handoff(bundle, site, tmp_path):
    """独立进程只在父进程退出后替换。用不能执行的 EXE 验证启动失败也会回滚。"""

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_site(bundle)
    parent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        worker = subprocess.Popen(
            [sys.executable, "-m", "update.restart", str(parent.pid), stage.root, stage.directory,
             stage.url, stage.digest, stage.baseline, stage.current_version, *stage.layers], cwd=ROOT,
            stderr=subprocess.PIPE,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            worker.wait(timeout=0.4)
        assert snapshot(bundle) == before
    finally:
        parent.communicate(timeout=10)
    _, error = worker.communicate(timeout=10)
    assert worker.returncode != 0 and (b"OSError" in error or b"PermissionError" in error)
    assert not stage.directory.exists()
    assert snapshot(bundle) == before

@pytest.mark.parametrize("tampered", [False, True])
def test_translation_explicit_download(bundle, tmp_path, monkeypatch, tampered):
    from tools.build_release_manifest import build_release
    from tools.check_translation_download import Download
    from translation import TranslationError

    fixture = Download()
    try:
        fixture.setUp()
        source = tmp_path / "offline.zip"
        source.write_bytes(fixture.body)
        data = build_release(bundle, tmp_path / "site", "2.0", "更新", BASE, source)
        monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", BASE + "/manifest.json")
        if tampered:
            data["translation"]["sha256"] = "0" * 64
        fixture.reply(body=json.dumps(data).encode())
        assert not fixture.server.requests
        if tampered:
            with pytest.raises(TranslationError):
                fixture.download()
            fixture.clean()
        else:
            fixture.reply()
            fixture.installed()
        expected = ["/releases/manifest.json"]
        if not tampered:
            expected.append("/releases/offline.zip")
        assert [path for path, headers in fixture.server.requests] == expected
        assert all(headers["Host"] == "updates.example.org" for path, headers in fixture.server.requests)
    finally:
        fixture.doCleanups()

def test_unchanged_payload_reuses_objects(bundle, tmp_path):
    import os
    from tools.build_release_manifest import build_release

    old = build_release(bundle, tmp_path / "first", "2.0", "更新", BASE)
    os.utime(bundle / DLL, (1000000000, 1000000000))
    os.utime(bundle / MODELS[2], (1000000000, 1000000000))
    write(bundle, APP, b"new")
    new = build_release(bundle, tmp_path / "second", "2.1", "更新", BASE)
    assert old["layers"]["app"]["url"] != new["layers"]["app"]["url"]
    for layer in ("models", "runtime"):
        assert old["layers"][layer] == new["layers"][layer]


def test_only_remove_obsolete_managed_files(bundle, site):
    import shutil
    from update import apply_staged_update
    from tools.build_release_manifest import build_release

    output, data, requests = site
    local = bundle.parent / "installed"
    local.mkdir()
    apply_staged_update(stage_site(local))
    (bundle / QML).unlink()
    write(local, "_internal/qml/mine.txt", b"local")
    shutil.rmtree(output)
    build_release(bundle, output, "2.2", "下架旧页面", BASE)
    stage = stage_site(local)
    assert stage.layers == ("app",)
    apply_staged_update(stage)
    assert not (local / QML).exists()
    assert (local / "_internal/qml/mine.txt").read_bytes() == b"local"
    assert stage_site(local) is None


@pytest.mark.parametrize("url", ["http://updates.example.org/manifest.json", "file:///a", ""])
def test_reject_insecure_source(bundle, site, monkeypatch, url):
    monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", url)
    with pytest.raises(ValueError):
        stage_site(bundle)
    assert site[2] == []


def test_custom_subpath_checked_before_any_download(bundle, site):
    from update import check_update

    assert check_update(bundle, BASE + "/", current_version="1") is None
    assert site[2] == [BASE + "/manifest.json"]
    with pytest.raises(ValueError):
        check_update(bundle, "https://bad..example/releases/manifest.json", current_version="1")
    assert site[2] == [BASE + "/manifest.json"]


def test_reject_cross_origin(bundle, site):
    output, data, requests = site
    data["layers"]["app"]["url"] = "https://elsewhere.example.org/app.zip"
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_site(bundle)
    assert requests == [BASE + "/manifest.json"]


def test_reject_install_link(bundle, site):
    import os
    from update import apply_staged_update

    (bundle / QML).unlink()
    folder = (bundle / QML).parent
    folder.rmdir()
    stage = stage_site(bundle)
    users = snapshot(bundle / "user-data")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", folder, bundle / "user-data"], check=True)
    else:
        folder.symlink_to(bundle / "user-data", target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        apply_staged_update(stage)
    assert snapshot(bundle / "user-data") == users
    assert not stage.directory.exists()


def test_rollback_io_failure_keeps_backup(bundle, site, monkeypatch):
    import os
    from update import apply_staged_update

    write(bundle, APP, b"old")
    write(bundle, DLL, b"old")
    stage = stage_site(bundle)
    replace = os.replace

    def blocked(src, dest):
        if dest == bundle / DLL or (dest == bundle / APP and "backup" in Path(src).parts):
            raise PermissionError("占用")
        replace(src, dest)

    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(OSError, match="回滚未完成"):
        apply_staged_update(stage)
    assert (stage.directory / "backup" / APP).read_bytes() == b"old"
    assert (bundle / USER).read_bytes() == USER.encode()
    monkeypatch.setattr(os, "replace", replace)
    from update import recover_update

    recover_update(bundle)
    assert (bundle / APP).read_bytes() == b"old"
    assert not stage.directory.exists()

def test_parallel_apply_does_not_mix_installations(bundle, site, monkeypatch):
    import os
    from update import apply_staged_update

    write(bundle, APP, b"old")
    first = stage_site(bundle)
    second = stage_site(bundle)
    replace = os.replace
    attempts = []

    def overlap(src, dest):
        if not attempts:
            attempts.append(dest)
            with pytest.raises(FileExistsError):
                apply_staged_update(second)
        replace(src, dest)

    monkeypatch.setattr(os, "replace", overlap)
    apply_staged_update(first)
    assert (bundle / APP).read_bytes() == APP.encode()
    second.discard()

def test_reject_data_directory_as_install_root(bundle, site):
    with pytest.raises(ValueError):
        stage_site(bundle / "user-data" / "translation")
    assert not site[2]


def test_reject_content_changed_after_backup_started(bundle, site, monkeypatch):
    import shutil
    from update import apply_staged_update

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_site(bundle)
    copy = shutil.copy2

    def change(src, dest):
        copy(src, dest)
        write(stage.directory / "files", APP, b"tampered")

    monkeypatch.setattr(shutil, "copy2", change)
    with pytest.raises(ValueError):
        apply_staged_update(stage)
    assert snapshot(bundle) == before


@pytest.mark.parametrize("path", [
    "_internal/llama.dll", "_internal/ignored/GgMl-Base.DLL", "_internal/mtmd.dll",
    "_internal/Lib/llama-server-impl.dll", "_internal/ggml-cpu-avx2.dll",
    "_internal/TraNsLation/runtime.dll", "_internal/PySide6/Qt6WebEngineCore.dll",
    "_internal/pyside6/QtWEBENGINEQuick/qmldir", "_internal/ICUUC.DLL",
    "_internal/qml/MyTranslationPage.qml", "_internal/assets/icons/preview.html",
])
def test_forbidden_files_rejected_at_build_and_check(bundle, site, tmp_path, path):
    from tools.build_release_manifest import build_release
    from update import content_hash, parse_manifest

    write(bundle, path, b"forbidden")
    with pytest.raises(ValueError):
        build_release(bundle, tmp_path / "bad", "3.0", "", BASE)
    _, data, _ = site
    layer = data["layers"]["app" if path.startswith(("_internal/qml/", "_internal/assets/")) else "runtime"]
    layer["files"][path] = layer["files"][next(iter(layer["files"]))]
    layer["content_sha256"] = content_hash(layer["files"])
    with pytest.raises(ValueError):
        parse_manifest(json.dumps(data).encode(), BASE + "/manifest.json")


def publish_next(bundle, site, version):
    import shutil
    from tools.build_release_manifest import build_release

    output = site[0]
    shutil.rmtree(output)
    build_release(bundle, output, version, "下一版", BASE)


def test_old_stage_cannot_revert_new_release(bundle, site, tmp_path):
    from update import apply_staged_update

    root = tmp_path / "installed"
    root.mkdir()
    apply_staged_update(stage_site(root))
    write(bundle, APP, b"v2.9")
    publish_next(bundle, site, "2.9")
    old = stage_site(root)
    write(bundle, APP, b"v2.10")
    write(bundle, "_internal/qml/added.qml", b"new page")
    publish_next(bundle, site, "2.10")
    new = stage_site(root)
    assert new.layers == old.layers == ("app",)
    apply_staged_update(new)
    before = snapshot(root)
    with pytest.raises(ValueError):
        apply_staged_update(old)
    assert snapshot(root) == before
    publish_next(bundle, site, "2.9")
    site[2].clear()
    with pytest.raises(ValueError):
        stage_site(root)
    assert site[2] == [BASE + "/manifest.json"]


def test_first_install_baseline_change(bundle, site):
    from update import apply_staged_update

    write(bundle, APP, b"first")
    stage = stage_site(bundle)
    write(bundle, APP, b"second")
    before = snapshot(bundle)
    with pytest.raises(ValueError):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
    assert not stage.directory.exists()


@pytest.mark.parametrize("version", ["2.0", "3.0"])
def test_release_switch_after_confirmation(bundle, site, tmp_path, version):
    import shutil
    from update import check_update, stage_update

    local = tmp_path / "local"
    shutil.copytree(bundle, local)
    write(local, APP, b"v1")
    plan = check_update(local, current_version="1.0")
    assert plan.version == "2.0" and plan.layers == ("app",)
    assert plan.size == site[1]["layers"]["app"]["size"]
    for path in (APP, MODELS[0], DLL):
        write(bundle, path, b"new version")
    publish_next(bundle, site, version)
    site[2].clear()
    before = snapshot(local)
    with pytest.raises(ValueError):
        stage_update(plan)
    assert site[2] == [BASE + "/manifest.json"]
    assert snapshot(local) == before
    assert not list(tmp_path.glob(".gridstruct-update-*"))


CRASH = """
import os
from pathlib import Path
import sys
from update import apply_staged_update, StagedUpdate

point, root, directory, url, digest, baseline, version, *layers = sys.argv[1:]
root = Path(root)
stage = StagedUpdate(root, Path(directory), url, digest, tuple(layers), baseline, version)
replace, unlink = os.replace, Path.unlink

def interrupted(source, target):
    if point == "before_receipt" and target == root / ".gridstruct-installed.json":
        os._exit(79)
    replace(source, target)
    if point == "committed" and target == root / ".gridstruct-update.complete":
        os._exit(79)
    if point in {"after_receipt", "during_recovery"} and target == root / ".gridstruct-installed.json":
        os._exit(79)
    if point == "first" and target.parent == root and target.suffix == ".exe":
        os._exit(79)

def deleting(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if point == "delete" and path == root / "_internal/qml/Settings.qml":
        os._exit(79)

os.replace = interrupted
Path.unlink = deleting
apply_staged_update(stage)
"""


def crash_update(stage, point):
    worker = subprocess.run(
        [sys.executable, "-c", CRASH, point, stage.root, stage.directory, stage.url,
         stage.digest, stage.baseline, stage.current_version, *stage.layers],
        cwd=ROOT, timeout=15,
    )
    assert worker.returncode == 79


@pytest.mark.parametrize("point", [
    "first", "delete", "before_receipt", "after_receipt", "during_recovery", "committed",
])
def test_crash_recovery_then_retry(bundle, site, tmp_path, point):
    from update import apply_staged_update

    local = tmp_path / "installed"
    write(local, USER, b"mine")
    apply_staged_update(stage_site(local))
    before = snapshot(local)
    original = (local / USER).stat()
    for path in (APP, DOCUMENT, UPDATER, DLL, "_internal/qml/new/Page.qml"):
        write(bundle, path, b"v3")
    (bundle / QML).unlink()
    publish_next(bundle, site, "3.0")
    stage = stage_site(local)
    crash_update(stage, point)
    assert snapshot(local) != before
    if point == "during_recovery":
        restore = """
import os
import sys
from update import recover_update

replace = os.replace
def interrupt(source, target):
    replace(source, target)
    if "backup" in source.parts:
        os._exit(80)
os.replace = interrupt
recover_update(sys.argv[1])
"""
        process = subprocess.run([sys.executable, "-c", restore, local], cwd=ROOT, timeout=15)
        assert process.returncode == 80
        subprocess.run([sys.executable, "-m", "update.restart", "--recover", local],
                       cwd=ROOT, check=True, timeout=15)
        assert snapshot(local) == before
    retry = stage_site(local)
    assert not stage.directory.exists()
    if point == "committed":
        assert retry is None
    else:
        assert snapshot(local) == before
        apply_staged_update(retry)
    assert stage_site(local) is None
    assert (local / APP).read_bytes() == (local / DOCUMENT).read_bytes() == (local / UPDATER).read_bytes() == b"v3"
    assert not (local / QML).exists()
    assert (local / USER).read_bytes() == b"mine"
    after = (local / USER).stat()
    assert (after.st_ino, after.st_mtime_ns) == (original.st_ino, original.st_mtime_ns)
    assert not list(tmp_path.glob(".installed.update-*"))
    assert not list(tmp_path.glob(".gridstruct-update-*"))


@pytest.mark.parametrize("version", ["2.0.0", "2.1", "10.0"])
def test_existing_portable_version_is_a_floor(bundle, site, version):
    from update import check_update

    write(bundle, APP, b"current")
    with pytest.raises(ValueError):
        check_update(bundle, current_version=version)
    assert site[2] == [BASE + "/manifest.json"]


@pytest.mark.parametrize("point", ["first", "committed"])
def test_check_preserves_other_install_transaction(bundle, site, tmp_path, point):
    from update import recover_update

    other, original, stage, waiting = interrupted_install(bundle, site, tmp_path, point)
    before = fingerprints(other, stage.directory, waiting.directory)
    # 独立入口没有创建备份的进程内状态。
    script = """
import sys
from update import client
client._manifest = lambda *args: (b'', {'version': '1', 'layers': {}})
client.check_update(sys.argv[1], current_version='1')
"""
    subprocess.run([sys.executable, "-c", script, bundle], cwd=ROOT, check=True, timeout=10)
    assert fingerprints(other, stage.directory, waiting.directory) == before
    recover_update(other)
    if point == "first":
        assert snapshot(other) == original
    waiting.discard()


@pytest.mark.parametrize("replaced", [False, True])
def test_only_abandoned_download_is_cleaned(bundle, site, tmp_path, replaced):
    from update import check_update

    write(bundle, APP, b"old")
    ready = stage_site(bundle)
    script = """
import os, sys
from pathlib import Path
from urllib.request import OpenerDirector
from update import check_update, stage_update

def fetch(self, request, **kwargs):
    stream = (Path(sys.argv[2]) / request.full_url.rsplit('/', 1)[1]).open('rb')
    stream.status = 200
    return stream

def progress(phase, count):
    if phase == 'downloading' and count:
        print('paused', flush=True)
        sys.stdin.read()
        os._exit(79)

OpenerDirector.open = fetch
stage_update(check_update(sys.argv[1], current_version='1'), progress=progress)
"""
    worker = subprocess.Popen([sys.executable, "-c", script, bundle, site[0]], cwd=ROOT,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert worker.stdout.readline().strip() == b"paused"
        archive, = tmp_path.glob(".gridstruct-update-*/layer.zip")
        with pytest.raises(FileExistsError):
            check_update(bundle, current_version="1")
        assert archive.exists()
    finally:
        worker.communicate(timeout=10)
    assert worker.returncode == 79
    if replaced:
        archive.parent.rename(tmp_path / "moved")
        write(archive.parent, "keep", b"private")
    assert check_update(bundle, current_version="1")
    if replaced:
        assert (archive.parent / "keep").read_bytes() == b"private"
    else:
        assert not archive.parent.exists()
    assert (ready.directory / "manifest.json").is_file()
    ready.discard()


def test_discard_cannot_consume_a_pending_backup(bundle, site, tmp_path):
    from update import recover_update

    root, original, stage, _ = interrupted_install(bundle, site, tmp_path)
    before = fingerprints(root, stage.directory)
    stage.discard()
    assert fingerprints(root, stage.directory) == before
    recover_update(root)
    assert snapshot(root) == original


def test_receipt_only_change_rejects_old_stage(bundle, site, tmp_path):
    from update import apply_staged_update

    local = tmp_path / "installed"
    local.mkdir()
    apply_staged_update(stage_site(local))
    write(bundle, APP, b"v3")
    publish_next(bundle, site, "3.0")
    stale = stage_site(local)
    receipt = local / ".gridstruct-installed.json"
    data = json.loads(receipt.read_bytes())
    data["version"] = "2.1"
    receipt.write_text(json.dumps(data))
    before = snapshot(local)
    with pytest.raises(ValueError):
        apply_staged_update(stale)
    assert snapshot(local) == before


def test_untrusted_recovery_paths(bundle, site, tmp_path):
    from update import recover_update

    root, _, stage, _ = interrupted_install(bundle, site, tmp_path)
    journal = root / ".gridstruct-update.pending"
    record = json.loads(journal.read_bytes())
    record["before"][USER] = None
    raw = json.dumps(record).encode()
    journal.write_bytes(raw)
    (stage.directory / "backup/.transaction").write_bytes(hashlib.sha256(raw).digest())
    before = fingerprints(root, stage.directory)
    with pytest.raises(ValueError, match="禁止的更新路径"):
        recover_update(root)
    assert fingerprints(root, stage.directory) == before


def test_changed_archive_hash_cancels_before_zip(bundle, site):
    from update import check_update, stage_update

    write(bundle, APP, b"old")
    plan = check_update(bundle, current_version="1.0")
    output, data, requests = site
    data["layers"]["app"]["sha256"] = "1" * 64
    (output / "manifest.json").write_text(json.dumps(data))
    requests.clear()
    with pytest.raises(ValueError, match="重新确认"):
        stage_update(plan)
    assert requests == [BASE + "/manifest.json"]


def test_build_rejects_icon_outside_catalog(bundle, tmp_path):
    from tools.build_release_manifest import build_release

    write(bundle, "_internal/assets/icons/unknown.svg", b"not from catalog")
    with pytest.raises(RuntimeError, match="图标"):
        build_release(bundle, tmp_path / "bad", "3.0", "", BASE)


def test_update_flow_with_real_resources():
    subprocess.run([sys.executable, ROOT / "tools/check_update_flow.py"], check=True, timeout=90)


def interrupted_install(bundle, site, tmp_path, point="after_receipt"):
    from update import apply_staged_update

    local = tmp_path / "installed"
    write(local, USER, b"private")
    write(local, "user-data/settings.ini", b"mine")
    apply_staged_update(stage_site(local))
    original = snapshot(local)
    write(bundle, APP, b"v2.5")
    publish_next(bundle, site, "2.5")
    waiting = stage_site(local)
    for path in (APP, DOCUMENT, DLL, MODELS[0], "_internal/qml/new/Page.qml"):
        write(bundle, path, b"v3")
    (bundle / QML).unlink()
    publish_next(bundle, site, "3.0")
    active = stage_site(local)
    crash_update(active, point)
    site[2].clear()
    return local, original, active, waiting


def fingerprints(*roots):
    return {
        path: (path.read_bytes() if path.is_file() else None,
               path.stat().st_mtime_ns, path.stat().st_ino)
        for root in roots for path in (root, *root.rglob("*"))
    }


@pytest.mark.parametrize("receipt", [True, False])
@pytest.mark.parametrize("operation", ["check", "stale"])
def test_newer_overlay_blocks_rollback(bundle, site, tmp_path, receipt, operation):
    import shutil
    from update import apply_staged_update, check_update

    root, _, stage, waiting = interrupted_install(bundle, site, tmp_path)
    for path in (APP, DOCUMENT, DLL, MODELS[0], "_internal/qml/new/Page.qml", "_internal/qml/Only4.qml"):
        write(bundle, path, b"v4")
    source = bundle
    if receipt:
        publish_next(bundle, site, "4.0")
        source = tmp_path / "clean"
        source.mkdir()
        apply_staged_update(stage_site(source))
    shutil.copytree(source, root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("user-data"))
    site[2].clear()
    before = fingerprints(root, stage.directory, waiting.directory)
    with pytest.raises(ValueError, match="冲突"):
        if operation == "check":
            check_update(root, current_version="4.0")
        else:
            apply_staged_update(waiting)
    assert fingerprints(root, stage.directory, waiting.directory) == before
    assert site[2] == []


@pytest.mark.parametrize("path", [APP, QML, "_internal/qml/new/Page.qml", ".gridstruct-installed.json", MODELS[1]])
def test_single_external_change_aborts_all_recovery(bundle, site, tmp_path, path):
    from update import recover_update

    root, _, stage, _ = interrupted_install(bundle, site, tmp_path)
    write(root, path, b"external")
    before = fingerprints(root, stage.directory)
    with pytest.raises(ValueError, match="冲突"):
        recover_update(root)
    assert fingerprints(root, stage.directory) == before


@pytest.mark.parametrize("original_first", [False, True])
@pytest.mark.parametrize("point", ["first", "committed"])
def test_copy_cannot_consume_original_backup(bundle, site, tmp_path, original_first, point):
    import shutil
    from update import recover_update

    root, original, stage, _ = interrupted_install(bundle, site, tmp_path, point)
    twin = tmp_path / "copy"
    shutil.copytree(root, twin)
    if original_first:
        recover_update(root)
    roots = [root, twin] if original_first else [root, twin, stage.directory]
    before = fingerprints(*roots)
    with pytest.raises(ValueError, match="原安装目录"):
        recover_update(twin)
    assert fingerprints(*roots) == before
    recover_update(root)
    if point == "first":
        assert snapshot(root) == original
    else:
        assert (root / APP).read_bytes() == b"v3"
    assert not stage.directory.exists()


def test_moved_install_does_not_lose_files(bundle, site, tmp_path):
    from update import recover_update

    root, original, stage, _ = interrupted_install(bundle, site, tmp_path)
    moved = tmp_path / "other" / root.name
    moved.parent.mkdir()
    root.rename(moved)
    before = fingerprints(moved, stage.directory)
    with pytest.raises(ValueError, match="原安装目录"):
        recover_update(moved)
    assert fingerprints(moved, stage.directory) == before
    moved.rename(root)
    recover_update(root)
    assert snapshot(root) == original


@pytest.mark.parametrize("fault", ["missing", "damaged", "other_transaction"])
def test_check_every_backup_before_restore(bundle, site, tmp_path, fault):
    import shutil
    from update import recover_update

    root, original, stage, _ = interrupted_install(bundle, site, tmp_path)
    backup = stage.directory / "backup"
    file = backup / APP
    old = file.read_bytes()
    if fault == "missing":
        file.unlink()
    elif fault == "damaged":
        file.write_bytes(b"x" * len(old))
    else:
        backup.rename(stage.directory / "saved")
        shutil.copytree(stage.directory / "saved", backup)
    before = fingerprints(root, stage.directory)
    with pytest.raises(ValueError, match="备份"):
        recover_update(root)
    assert fingerprints(root, stage.directory) == before
    if fault == "other_transaction":
        shutil.rmtree(backup)
        (stage.directory / "saved").rename(backup)
    else:
        file.write_bytes(old)
    recover_update(root)
    assert snapshot(root) == original


@pytest.mark.parametrize("point", ["after_receipt", "committed"])
def test_foreign_backup_marker_blocks_restore_and_cleanup(bundle, site, tmp_path, point):
    from update import recover_update

    root, _, stage, _ = interrupted_install(bundle, site, tmp_path, point)
    marker = stage.directory / "backup/.transaction"
    original = marker.read_bytes()
    marker.write_bytes(bytes(len(original)))
    before = fingerprints(root, stage.directory)
    with pytest.raises(ValueError, match="备份"):
        recover_update(root)
    assert fingerprints(root, stage.directory) == before
    marker.write_bytes(original)
    recover_update(root)
    assert not stage.directory.exists()


def test_external_file_in_new_directory_blocks_cleanup(bundle, site, tmp_path):
    from update import recover_update

    root, _, stage, _ = interrupted_install(bundle, site, tmp_path)
    write(root, "_internal/qml/new/added.qml", b"added later")
    before = fingerprints(root, stage.directory)
    with pytest.raises(ValueError, match="冲突"):
        recover_update(root)
    assert fingerprints(root, stage.directory) == before


@pytest.mark.parametrize("stop", ["checking", "downloading", "verifying", None])
def test_update_progress_and_cancel(bundle, site, stop):
    from concurrent.futures import CancelledError
    from update import check_update, stage_update

    for path in (APP, MODELS[0], DLL):
        write(bundle, path, b"old")
    before = snapshot(bundle)
    events = []

    def progress(phase, count):
        events.append((phase, count))
        if phase == stop and (phase == "checking" or count):
            raise CancelledError

    def run():
        plan = check_update(bundle, current_version="1", progress=progress)
        stage = stage_update(plan, progress=progress)
        assert sum(size for phase, size in events if phase == "downloading") == plan.size
        assert sum(size for phase, size in events if phase == "verifying") == sum(
            file["size"] for layer in site[1]["layers"].values() for file in layer["files"].values()
        )
        stage.discard()

    if stop:
        with pytest.raises(CancelledError):
            run()
        assert len(site[2]) == (0 if stop == "checking" else 3)
    else:
        run()
    assert snapshot(bundle) == before
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


GITHUB = "https://github.com/Clayprocess/GridStruct-v2/releases"
LATEST = GITHUB + "/latest/download/manifest.json"
TAG = GITHUB + "/download/v2.0"


@pytest.mark.parametrize("failure", [None, "timeout", "http", "tls"])
def test_default_and_fallback(bundle, site, monkeypatch, failure):
    import ssl
    from io import BytesIO
    from urllib.error import HTTPError, URLError
    from urllib.request import OpenerDirector
    from update import check_update, stage_update

    output, data, requests = site
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL")
    write(bundle, APP, b"old")
    custom = BASE + "/manifest.json" if failure else ""
    github = json.dumps(data).replace(BASE, TAG).encode()

    def fetch(self, url, **kwargs):
        url = request_url(url)
        requests.append(url)
        if url == custom:
            if failure == "tls":
                raise URLError(ssl.SSLCertVerificationError())
            if failure == "http":
                raise HTTPError(url, 503, "unavailable", {}, None)
            raise TimeoutError
        response = BytesIO(github if url == LATEST else (output / url.removeprefix(TAG + "/")).read_bytes())
        response.status = 200
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    if failure == "tls":
        with pytest.raises(URLError):
            check_update(bundle, custom, current_version="1")
        assert requests == [custom]
        return
    plan = check_update(bundle, custom, current_version="1")
    retries = 3 if failure in {"timeout", "http"} else 1
    expected = ([custom] * retries if custom else []) + [LATEST]
    assert plan.url == LATEST and requests == expected
    stage_update(plan).discard()
    assert requests[-2:] == [LATEST, data["layers"]["app"]["url"].replace(BASE, TAG)]


@pytest.mark.parametrize("target", ["https://objects.githubusercontent.com/file",
                                    "http://objects.githubusercontent.com/file",
                                    "https://github.com/other/repo/releases/download/v2.0/manifest.json",
                                    "https://github.com.evil.org/file"])
@pytest.mark.parametrize("tag", [TAG, GITHUB + "/download/v2.0.1-preview.1.2"])
def test_github_redirect(monkeypatch, target, tag):
    from io import BytesIO
    from email.message import Message
    from urllib.request import HTTPSHandler
    from update.client import _get

    requests = []

    def serve(self, req):
        requests.append(req.full_url)
        response = BytesIO(b"ok")
        response.msg = "reply"
        response.headers = Message()
        response.info = lambda: response.headers
        if req.full_url == LATEST:
            response.headers["Location"] = tag + "/manifest.json"
        else:
            response.headers["Location"] = target
        response.code = response.status = 200 if req.full_url == target else 302
        return response

    monkeypatch.setattr(HTTPSHandler, "https_open", serve)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    if target == "https://objects.githubusercontent.com/file":
        with _get(LATEST) as response:
            assert response.read() == b"ok"
        assert requests == [LATEST, tag + "/manifest.json", target]
    else:
        with pytest.raises(ValueError):
            _get(LATEST)
        assert requests == [LATEST, tag + "/manifest.json"]
    requests.clear()
    with pytest.raises(ValueError):
        _get(BASE + "/manifest.json")
    assert requests == [BASE + "/manifest.json"]


@pytest.mark.parametrize("path", ["other/repo/releases/download/v2.0", "Clayprocess/GridStruct-v2/releases/download/v1.0",
                                  "Clayprocess/GridStruct-v2/releases/download/v2.0/.."])
def test_github_rejects_unrelated_layer(site, path):
    from update import parse_manifest

    raw = json.dumps(site[1]).replace(BASE, "https://github.com/" + path).encode()
    with pytest.raises(ValueError):
        parse_manifest(raw, LATEST)


@pytest.mark.parametrize("case", ["invalid", "bad_hash", "oversized", "bad_zip"])
def test_default_translation_manifest(bundle, tmp_path, monkeypatch, case):
    from tools.build_release_manifest import build_release
    from tools.check_translation_download import Download
    from translation import TranslationError, is_installed
    from update import MAX_MANIFEST, manifest_url

    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    url = manifest_url()
    fixture = Download()
    try:
        fixture.setUp()
        source = tmp_path / "offline.zip"
        source.write_bytes(fixture.body)
        data = build_release(bundle, tmp_path / "site", "2.0", "更新", url.rsplit("/", 1)[0], source)
        if case == "bad_hash":
            data["translation"]["sha256"] = "0" * 64
        raw = json.dumps(data).encode()
        if case == "invalid":
            raw = b"not json"
        elif case == "oversized":
            raw += b" " * MAX_MANIFEST
        fixture.reply(body=raw)
        if case == "bad_zip":
            fixture.reply(body=bytes(fixture.size))
            with pytest.raises(TranslationError):
                fixture.download(update_url=url)
            assert not is_installed(fixture.data)
            assert [h["Host"] for _, h in fixture.server.requests] == ["downloads.clayclay.cc"] * 2
        else:
            fixture.reply()
            fixture.download(update_url=url)
            assert is_installed(fixture.data)
            assert [h["Host"] for _, h in fixture.server.requests] == ["downloads.clayclay.cc", "github.com"]
        fixture.clean()
    finally:
        fixture.doCleanups()


@pytest.mark.parametrize("case", ["ok", "missing", "offline", "zip503", "timeout", "partial", "redirect", "bad_zip", "bad_hash"])
def test_translation_sources(bundle, tmp_path, monkeypatch, case):
    from tools.build_release_manifest import build_release
    from tools.check_translation_download import Download
    from translation import TranslationError, is_installed

    fixture = Download()
    try:
        fixture.setUp()
        source = tmp_path / "offline.zip"
        source.write_bytes(fixture.body)
        data = build_release(bundle, tmp_path / "site", "2.0", "更新", BASE, source)
        monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
        if case == "missing":
            del data["translation"]
        if case == "bad_hash":
            data["translation"]["sha256"] = "0" * 64
        fixture.reply(503 if case == "offline" else 200, json.dumps(data).encode())
        hosts = ["updates.example.org"]
        if case not in {"offline", "missing", "bad_hash"}:
            hosts.append("updates.example.org")
        if case == "partial":
            fixture.reply(body=fixture.body[:123], ETag='"private"')
        if case == "zip503":
            for _ in range(3):
                fixture.reply(503, b"")
            hosts += ["updates.example.org"] * 2
        if case == "timeout":
            from translation import transport

            get = transport.get

            def interrupt(target, *args):
                if target.path.endswith("offline.zip"):
                    raise TimeoutError
                return get(target, *args)

            monkeypatch.setattr(transport, "get", interrupt)
            hosts.pop()
        if case == "redirect":
            fixture.reply(302, b"", Location="https://objects.githubusercontent.com/file")
        if case in {"offline", "missing", "zip503", "timeout"}:
            hosts.append("github.com")
        if case == "partial":
            # 自有源已写出可续传前缀时不换站，下次从同一源接着下载。
            with pytest.raises(TranslationError, match="中断"):
                fixture.download(update_url=BASE + "/manifest.json")
            from translation import can_resume_download
            assert can_resume_download(fixture.data) and not fixture.server.responses
            fixture.reply(200, json.dumps(data).encode())
            fixture.reply(206, fixture.body[123:], **{"Content-Range": f"bytes 123-{fixture.size - 1}/{fixture.size}"})
            hosts += ["updates.example.org"] * 2
        else:
            fixture.reply(body=bytes(fixture.size) if case == "bad_zip" else fixture.body)
        if case in {"bad_hash", "bad_zip", "redirect"}:
            with pytest.raises(TranslationError):
                fixture.download(update_url=BASE + "/manifest.json")
            fixture.clean()
            assert not is_installed(fixture.data)
        else:
            fixture.download(update_url=BASE + "/manifest.json")
            assert is_installed(fixture.data)
        assert [h["Host"] for _, h in fixture.server.requests] == hosts
        if case == "partial":
            headers = fixture.server.requests[-1][1]
            assert (headers["Range"], headers["If-Range"]) == (f"bytes=123-{fixture.size - 1}", '"private"')
    finally:
        fixture.doCleanups()


@pytest.mark.parametrize("failure", ["manifest", "zip", "changed", "tampered"])
def test_stage_fallback_binds_confirmed_layers(bundle, site, monkeypatch, failure):
    from io import BytesIO
    from urllib.request import OpenerDirector
    from update import apply_staged_update, check_update, stage_update

    output, data, requests = site
    write(bundle, APP, b"old")
    plan = check_update(bundle, current_version="1")
    custom_zip = data["layers"]["app"]["url"]
    if failure == "changed":
        data["layers"]["app"]["sha256"] = "0" * 64
    custom_fetch = OpenerDirector.open

    def fetch(self, url, **kwargs):
        original_url = url
        url = request_url(url)
        if url.startswith(BASE):
            if failure == "manifest" or url.split("?", 1)[0] == custom_zip and failure != "tampered":
                raise TimeoutError
            response = custom_fetch(self, original_url, **kwargs)
            if url == custom_zip:
                response.write(b"bad")
                response.seek(0)
            return response
        requests.append(url)
        if url == LATEST:
            response = BytesIO(json.dumps(data).replace(BASE, TAG).encode())
        else:
            response = BytesIO((output / url.removeprefix(TAG + "/")).read_bytes())
        response.status = 200
        return response

    monkeypatch.setattr(OpenerDirector, "open", fetch)
    if failure in {"changed", "tampered"}:
        with pytest.raises(ValueError, match="重新确认" if failure == "changed" else "SHA-256"):
            stage_update(plan)
        assert (bundle / APP).read_bytes() == b"old"
        assert [url for url in requests if url.startswith(GITHUB)] == ([LATEST] if failure == "changed" else [])
    else:
        stage = stage_update(plan)
        assert stage.url == LATEST
        apply_staged_update(stage)
        assert (bundle / APP).read_bytes() == APP.encode()
    assert not list(bundle.parent.glob(".gridstruct-update-*"))
