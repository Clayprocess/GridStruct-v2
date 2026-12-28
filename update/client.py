"""只在显式调用时访问分发站。暂存区位于安装目录旁，保证替换不跨卷。"""

from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from functools import partial
import hashlib
from http.client import IncompleteRead
import json
import logging
import re
import os
from pathlib import Path
import shutil
import ssl
import stat
import tempfile
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .manifest import (
    GITHUB_HOSTS, GITHUB_RELEASES, LAYERS, MAX_MANIFEST, checked_path, content_hash,
    describe, layer_for, normalize_source, origin, parse_manifest, version_key,
)

from .transaction import RECEIPT, locked_install

DEFAULT_MANIFEST_URL = "https://downloads.clayclay.cc/stable/manifest.json"
MANIFEST_URL = f"{GITHUB_RELEASES}/latest/download/manifest.json"
NETWORK_ERRORS = (URLError, TimeoutError, ConnectionError, IncompleteRead)
RETRY_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
CHECK_ATTEMPTS = 3
MANIFEST_TIMEOUT = 12
# 长连接经代理时容易在首字节前卡死；分小块请求可显著缩短单次等待并支持按块重试。
CHUNK_SIZE = 512 * 1024
DOWNLOAD_WORKERS = 4
CHUNK_TIMEOUT = 20
_ACTIVE_STAGE_DIRS: set[Path] = set()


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


def _normalize_update_source(url):
    if url == MANIFEST_URL:
        return url
    try:
        return normalize_source(url)
    except ValueError:
        # 旧版已保存的测试/企业清单地址继续可读，设置窗口的新通道地址仍严格走 normalize_source。
        target = urlsplit(url) if isinstance(url, str) else None
        if (target and target.scheme == "https" and not target.query and not target.fragment
                and target.path in ("/manifest.json", "/releases/manifest.json")):
            origin(url)
            return url
        raise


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
            if asset != self.asset or not re.fullmatch(
                re.escape(GITHUB_RELEASES) + r"/download/v[0-9]+(?:\.[0-9]+){0,2}(?:-(?:beta|rc)\.[0-9]+)?", base
            ):
                raise ValueError("拒绝非本仓库的发行文件重定向")
        if host not in self.hosts:
            raise ValueError("拒绝跨站更新重定向")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # urllib 默认会把 HEAD 改成 GET，发布探测不应下载整个离线包。
        if req.get_method() == "HEAD":
            redirected.method = "HEAD"
        return redirected


def _get(url, *, head=False, headers=None, timeout=30, partial_content=False, events=()):
    # Cloudflare 会把默认 Python-urllib UA 当作自动化流量拦截（1010），需使用应用标识。
    fields = {"User-Agent": "GridStruct-V2", **(headers or {})}
    request = Request(url, method="HEAD" if head else "GET", headers=fields)
    opener = build_opener(_Redirect(url, events))
    _check_cancelled(events)
    response = opener.open(request, timeout=timeout)
    if any(event.is_set() for event in events):
        response.close()
        raise CancelledError
    allowed = (200, 206) if partial_content else (200,)
    if response.status not in allowed:
        status = response.status
        response.close()
        raise HTTPError(url, status, "更新服务不可用", None, None)
    return response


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
            if attempt + 1 >= attempts or not _retryable(error):
                raise
            if isinstance(error, HTTPError):
                error.close()
            _check_cancelled(events)
            # 分块在本轮结束时也须唤醒，不能只等待用户取消。
            events[-1].wait(0.5 * (attempt + 1))


def _read_range(url, start, end, size, events):
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    with _get(url, headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True, events=events) as response:
        if response.status != 206:
            raise ValueError("更新服务不支持分段下载")
        return _read_range_body(response, start, end, size)


def _fetch_chunk(url, start, end, size, events, first_attempt=0):
    # 自有源和企业网关可能只放行无参数的固定路径：重试始终用原地址，只靠 Range 头定位。
    # 保留外层整层重试预算，已写盘的块不再重新下载。
    def fetch(_attempt):
        return _retry(lambda _chunk_attempt: _read_range(url, start, end, size, events), 3, events)

    return _retry(fetch, 3 - first_attempt, events)


def _download_ranges(layer, dest, start, report, cancelled, attempt=0):
    size = layer["size"]
    offsets = iter(range(start, size, CHUNK_SIZE))
    stop = Event()
    executor = ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS, thread_name_prefix="update-download")
    pending = {}
    try:
        while True:
            _check_cancelled((cancelled,))
            while len(pending) < DOWNLOAD_WORKERS * 2:
                first = next(offsets, None)
                if first is None:
                    break
                last = min(size, first + CHUNK_SIZE) - 1
                future = executor.submit(_fetch_chunk, layer["url"], first, last, size, (cancelled, stop), attempt)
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
        executor.shutdown(wait=False, cancel_futures=True)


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


def _cleanup_orphan_stages(parent: Path) -> None:
    try:
        entries = tuple(parent.iterdir())
    except OSError:
        logging.exception("无法检查更新暂存目录")
        return
    for path in entries:
        if not path.name.startswith(".gridstruct-update-") or path.name in {".gridstruct-update.pending", ".gridstruct-update.complete"}:
            continue
        try:
            info = path.lstat()
            if path.is_symlink() or stat.S_ISLNK(info.st_mode):
                continue
            if os.name == "nt" and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if path.is_dir():
                if path.absolute() in _ACTIVE_STAGE_DIRS:
                    continue
                shutil.rmtree(path)
            elif path.is_file():
                path.unlink()
        except OSError:
            logging.exception("无法清理孤立更新暂存目录")


def _check_update_storage(root: Path) -> None:
    _probe_directory(root, "安装目录")
    _probe_directory(root.parent, "上一级暂存目录")
    data = root / "user-data"
    # 首次运行可能还没有 user-data，不能为了探针改变安装目录时间戳。
    if data.exists():
        _probe_directory(data, "数据目录")
    if not (root / ".gridstruct-update.pending").exists() and not (root / ".gridstruct-update.complete").exists():
        _cleanup_orphan_stages(root.parent)


def check_update(root, url=None, *, current_version, progress=None, cancelled=None):
    """以当前运行版本为最低版本。向用户展示返回计划的版本、说明、分层及总字节数。"""
    cancelled = cancelled or Event()
    root = Path(root).absolute()
    _check_update_storage(root)
    try:
        url = _normalize_update_source(url or manifest_url(cleared=url == ""))
    except ValueError as error:
        raise InvalidUpdateAddress("更新地址格式不正确") from error
    if progress:
        progress("checking", 0)
    with locked_install(root):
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
        raise ValueError("更新文件 SHA-256 不符")


def _fetch_archive(layer, archive, progress, cancelled=None):
    cancelled = cancelled or Event()
    size = layer["size"]
    first_end = min(CHUNK_SIZE, size) - 1
    headers = {"Range": f"bytes=0-{first_end}", "Accept-Encoding": "identity"}
    reported = 0

    def report(count):
        nonlocal reported
        reported += count
        if progress:
            progress("downloading", count)

    def first_request(attempt):
        # 仅未分段的响应可能在中途断流后需要回退进度。
        if attempt:
            dest.seek(0)
            dest.truncate()
            report(-reported)
        report(0)
        with _get(layer["url"], headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True,
                  events=(cancelled,)) as response:
            if response.status == 200:
                verify(response, layer, dest, report)
                return None
            first = _read_range_body(response, 0, first_end, size)
        dest.write(first)
        report(len(first))
        return attempt

    dest = archive.open("xb")
    try:
        with dest:
            attempt = _retry(first_request, 3, (cancelled,))
            if attempt is not None and first_end + 1 < size:
                _download_ranges(layer, dest, first_end + 1, report, cancelled, attempt)
        if attempt is not None:
            with archive.open("rb") as stream:
                verify(stream, layer)
    except BaseException:
        archive.unlink()
        raise


def _read_range_body(response, start, end, size):
    # 206 缺少 Content-Range 无法确认数据位置，与错位同样按分块失败重试。
    content_range = getattr(response, "headers", {}).get("Content-Range")
    if content_range is None or not re.fullmatch(
        rf"bytes {start}-{end}/{size}", content_range, re.IGNORECASE
    ):
        raise RangeMismatch("更新服务返回的字节范围与请求不符")
    length = end - start + 1
    data = response.read(length)
    if len(data) != length:
        raise DownloadIncomplete(len(data), length)
    return data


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
        _ACTIVE_STAGE_DIRS.discard(self.directory.absolute())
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
    try:
        for name in plan.layers:
            _download(data["layers"][name], directory, progress, cancelled)
        (directory / "manifest.json").write_bytes(raw)
        _ACTIVE_STAGE_DIRS.add(directory.absolute())
        return StagedUpdate(plan.root, directory, plan.url, plan.digest, plan.layers,
                            plan.baseline, plan.current_version)
    except BaseException:
        shutil.rmtree(directory)
        raise
