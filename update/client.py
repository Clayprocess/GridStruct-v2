"""只在显式调用时访问分发站。暂存区位于安装目录旁，保证替换不跨卷。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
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
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .manifest import (
    GITHUB_HOSTS, GITHUB_RELEASES, LAYERS, MAX_MANIFEST, checked_path, content_hash,
    describe, layer_for, origin, parse_manifest, version_key,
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


class UpdateChanged(ValueError):
    """安装或已确认的更新计划已变化。"""


class InvalidUpdateAddress(ValueError):
    """请求开始前发现更新地址不合法。"""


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


class _Redirect(HTTPRedirectHandler):
    def __init__(self, url):
        try:
            host = origin(url)
        except ValueError as error:
            raise InvalidUpdateAddress("更新地址格式不正确") from error
        self.hops = 0
        self.hosts = GITHUB_HOSTS if host == "github.com" and url.startswith(GITHUB_RELEASES + "/") else {host}
        self.asset = url.rsplit("/", 1)[-1]

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > 5:
            raise ValueError("更新重定向超过 5 次")
        host = origin(newurl)
        if host == "github.com" and self.hosts == GITHUB_HOSTS:
            base, _, asset = newurl.rpartition("/")
            if asset != self.asset or not re.fullmatch(
                re.escape(GITHUB_RELEASES) + r"/download/v[0-9]+(?:\.[0-9]+){0,2}", base
            ):
                raise ValueError("拒绝非本仓库的发行文件重定向")
        if host not in self.hosts:
            raise ValueError("拒绝跨站更新重定向")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # urllib 默认会把 HEAD 改成 GET，发布探测不应下载整个离线包。
        if req.get_method() == "HEAD":
            redirected.method = "HEAD"
        return redirected


def _get(url, *, head=False, headers=None, timeout=30, partial_content=False):
    # Cloudflare 会把默认 Python-urllib UA 当作自动化流量拦截（1010），需使用应用标识。
    fields = {"User-Agent": "GridStruct-V2", **(headers or {})}
    request = Request(url, method="HEAD" if head else "GET", headers=fields)
    response = build_opener(_Redirect(url)).open(request, timeout=timeout)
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


def _retry(action, attempts):
    for attempt in range(attempts):
        try:
            return action(attempt)
        except Exception as error:
            if attempt + 1 >= attempts or not _retryable(error):
                raise
            if isinstance(error, HTTPError):
                error.close()
            time.sleep(0.5 * (attempt + 1))


def _read_range(url, start, end):
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    with _get(url, headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True) as response:
        if response.status != 206:
            raise ValueError("更新服务不支持分段下载")
        return _read_range_body(response, start, end)


def _fetch_chunk(url, start, end):
    def read(attempt):
        return _read_range(_retry_url(url, attempt, "chunk_retry"), start, end)

    return _retry(read, 3)


def _retry_url(url, attempt, key="retry"):
    # 边缘缓存对某个内容寻址地址可能长时间卡住，重试时换查询参数绕过该缓存条目。
    if attempt == 0 or origin(url) in GITHUB_HOSTS:
        return url
    parts = urlsplit(url)
    fields = [item for item in parts.query.split("&") if item and item.partition("=")[0] != key]
    fields.append(f"{key}={attempt}")
    return parts._replace(query="&".join(fields)).geturl()


def _download_ranges(url, size, dest, start, report):
    chunks = [(offset, min(size, offset + CHUNK_SIZE) - 1) for offset in range(start, size, CHUNK_SIZE)]
    executor = ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS, thread_name_prefix="update-download")
    futures = {executor.submit(_fetch_chunk, url, first, last): first for first, last in chunks}
    try:
        for future in as_completed(futures):
            offset = futures[future]
            data = future.result()
            dest.seek(offset)
            dest.write(data)
            report(len(data))
    finally:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)


def _fallback(url, error, progress):
    # 证书、重定向及内容校验失败必须原样报错。仅网络不可达或 HTTP 服务不可用可换源。
    if (url == MANIFEST_URL or isinstance(getattr(error, "reason", error), ssl.SSLError)
            or isinstance(error, HTTPError) and not 400 <= error.code < 600):
        raise error
    logging.info("自有更新源不可达，已切换到 GitHub")
    if progress:
        progress("fallback", 0)


def _manifest(url, attempts=1):
    def read(_attempt):
        with _get(url, timeout=MANIFEST_TIMEOUT) as response:
            raw = response.read(MAX_MANIFEST + 1)
            # HTTPResponse.read(n) 遇到提前断流时也可能正常返回短数据。
            if len(raw) <= MAX_MANIFEST and getattr(response, "length", None):
                raise IncompleteRead(raw, response.length)
        return raw, parse_manifest(raw, url)
    return _retry(read, attempts)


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


def check_update(root, url=None, *, current_version, progress=None):
    """以当前运行版本为最低版本。向用户展示返回计划的版本、说明、分层及总字节数。"""
    root = Path(root).absolute()
    url = url or manifest_url(cleared=url == "")
    if progress:
        progress("checking", 0)
    with locked_install(root):
        try:
            raw, data = _manifest(url, CHECK_ATTEMPTS)
        except NETWORK_ERRORS as error:
            _fallback(url, error, progress)
            url = MANIFEST_URL
            raw, data = _manifest(url)
        return _plan(root, url, current_version, raw, data, progress)


def verify(stream, expected, dest=None, on_chunk=None):
    actual = describe(stream, dest, limit=expected["size"], on_chunk=on_chunk)
    if actual["size"] < expected["size"]:
        raise DownloadIncomplete(actual["size"], expected["size"])
    if actual["sha256"] != expected["sha256"]:
        raise ValueError("更新文件 SHA-256 不符")


def _fetch_archive(layer, archive, progress):
    for attempt in range(3):
        if progress:
            progress("downloading", 0)
        reported = 0

        def report(count):
            nonlocal reported
            reported += count
            if progress:
                progress("downloading", count)

        on_chunk = report if progress else None
        url = _retry_url(layer["url"], attempt)
        with archive.open("xb") as dest:
            try:
                first_end = min(CHUNK_SIZE, layer["size"]) - 1
                headers = {"Range": f"bytes=0-{first_end}", "Accept-Encoding": "identity"}
                with _get(url, headers=headers, timeout=CHUNK_TIMEOUT, partial_content=True) as response:
                    if response.status == 200:
                        verify(response, layer, dest, on_chunk)
                        return
                    first = _read_range_body(response, 0, first_end)
                    dest.write(first)
                    report(len(first))
                    if first_end + 1 < layer["size"]:
                        _download_ranges(url, layer["size"], dest, first_end + 1, report)
            except (*NETWORK_ERRORS, ssl.SSLEOFError, DownloadIncomplete, RangeMismatch) as error:
                reason = error.reason if isinstance(error, URLError) else error
                if (attempt == 2 or isinstance(reason, ssl.SSLError) and not isinstance(reason, ssl.SSLEOFError)
                        or isinstance(error, HTTPError) and error.code not in RETRY_HTTP_CODES):
                    raise
                if isinstance(error, HTTPError):
                    error.close()
        if reported == layer["size"]:
            with archive.open("rb") as stream:
                verify(stream, layer)
            return
        archive.unlink()
        if progress:
            # 进度是累计字节数，只扣掉本次失败的部分，保留之前已验完的层。
            progress("downloading", -reported)


def _read_range_body(response, start, end):
    content_range = getattr(response, "headers", {}).get("Content-Range")
    if content_range is not None and not re.fullmatch(
        rf"bytes {start}-{end}/(?:[0-9]+|\*)", content_range, re.IGNORECASE
    ):
        raise RangeMismatch("更新服务返回的字节范围与请求不符")
    length = end - start + 1
    data = response.read(length)
    if len(data) != length:
        raise DownloadIncomplete(len(data), length)
    return data


def _download(layer, directory, progress):
    archive = directory / "layer.zip"
    _fetch_archive(layer, archive, progress)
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
        shutil.rmtree(self.directory)


def stage_update(plan: UpdatePlan, *, progress=None):
    """只接受用户确认过的计划。复核失败时不下载任何 ZIP，必须重新确认。"""
    try:
        return _stage(plan, plan.url, progress)
    except NETWORK_ERRORS as error:
        _fallback(plan.url, error, progress)
        return _stage(plan, MANIFEST_URL, progress)


def _stage(plan, url, progress):
    if progress:
        progress("checking", 0)
    with locked_install(plan.root):
        raw, data = _manifest(url, CHECK_ATTEMPTS if url != MANIFEST_URL else 1)
        if url != plan.url:
            plan = replace(plan, url=url, digest=hashlib.sha256(raw).hexdigest())
        if _plan(plan.root, url, plan.current_version, raw, data, progress) != plan:
            raise UpdateChanged("发布清单或本机安装已变化，请重新确认")
    directory = Path(tempfile.mkdtemp(prefix=".gridstruct-update-", dir=plan.root.parent))
    try:
        for name in plan.layers:
            _download(data["layers"][name], directory, progress)
        (directory / "manifest.json").write_bytes(raw)
        return StagedUpdate(plan.root, directory, plan.url, plan.digest, plan.layers,
                            plan.baseline, plan.current_version)
    except BaseException:
        shutil.rmtree(directory)
        raise
