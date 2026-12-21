"""只在用户明确请求时获取固定 ZIP。HTTP 验证器仅用于续传，信任锚仍由安装器提供。"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from functools import partial
from hashlib import sha256
from http.client import HTTPException, IncompleteRead
import json
import logging
import os
import re
import ssl
from threading import Event
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

from update import (
    DEFAULT_MANIFEST_URL, GITHUB_HOSTS, GITHUB_RELEASES, MAX_MANIFEST, origin, parse_manifest,
)

from . import package, transport
from .cache import META, PART, open_cache
from .transport import check as _check
from .package import PACKAGE_ID, TranslationError

_URL = f"{GITHUB_RELEASES}/download/translation-pack-v2/{PACKAGE_ID}.zip"

_TIMEOUT = 12
# 每块都是新连接，1 GB 包按 1 MiB 切分兼顾握手开销与单块重试代价；内存至多暂存 _WINDOW 块。
_CHUNK = 1024 * 1024
_WORKERS = 4
_WINDOW = 2 * _WORKERS
_ATTEMPTS = 3
_BACKOFF = .5
_RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_SIZE_ERROR = "下载文件大小不符。"
_INVALID = "下载数据异常，请重新下载。"
_UNAVAILABLE = "在线下载服务暂不可用，请稍后重试或改用「导入本地 ZIP」。"


def _strong(tag):
    return isinstance(tag, str) and re.fullmatch(r'"[!#-~\x80-\xff]+"', tag)


def _metadata(tag, source):
    return dict(package_id=PACKAGE_ID, archive_sha256=package.ARCHIVE_SHA256,
                archive_bytes=package.ARCHIVE_BYTES, strong_etag=tag, source=source)


def _resume(cache, source=None):
    cache.verify()
    if PART not in cache.files or META not in cache.files:
        return 0, None
    size = cache.expected[PART][2]
    if not 0 < size <= package.ARCHIVE_BYTES or cache.expected[META][2] > 65536:
        return 0, None
    try:
        stream = cache.files[META]
        stream.seek(0)
        info = json.loads(stream.read(65537))
    except (ValueError, RecursionError):
        return 0, None
    tag = info.get("strong_etag") if isinstance(info, dict) else None
    # 旧版残件默认来自 GitHub。切换站点时不能把自有站的 ETag 发给另一站。
    if not _strong(tag):
        return 0, None
    info.setdefault("source", sha256(_URL.encode()).hexdigest())
    if (isinstance(info["source"], str) and re.fullmatch("[0-9a-f]{64}", info["source"])
            and info == _metadata(tag, source or info["source"]) and type(info["archive_bytes"]) is int):
        return size, tag
    return 0, None


def download_state(data_dir=None):
    """返回能否续传、是否有可清理的残件。只读，不创建目录或访问网络。"""
    try:
        with open_cache(package._root(data_dir)) as cache:
            return bool(_resume(cache)[0]), bool(cache.files)
    except (OSError, TranslationError):
        return False, False


def can_resume_download(data_dir=None):
    return download_state(data_dir)[0]


def _identity(cache):
    return cache.directory, {name: (cache.expected[name], os.fstat(stream.fileno()).st_mtime_ns)
                             for name, stream in cache.files.items()}


def download_identity(data_dir=None):
    """排队前记录残件身份，避免取消时清掉另一入口刚下载的内容。"""
    try:
        with open_cache(package._root(data_dir)) as cache:
            return _identity(cache) if cache.files else ()
    except (OSError, TranslationError):
        return ()


def discard_download(data_dir=None, *, expected=None):
    try:
        with package._locked(data_dir, exclusive=True) as (dest, _, _):
            if os.path.lexists(dest.parent / ".download"):
                with open_cache(dest.parent, writable=True) as cache:
                    if expected is not None and cache.files and _identity(cache) != expected:
                        raise TranslationError("下载文件已变化，请清除未完成的下载后重试。") from ValueError("下载缓存已改变。")
                    cache.clear()
    except OSError as exc:
        raise package._operation_error(exc) from exc


class _Interrupted(TranslationError):
    """只有临时网络故障可以留下受验证器约束的残件。"""


class _RangeIgnored(TranslationError):
    """代理忽略 Range 并返回 200 时，立即终止分块并改走一次顺序流式下载。"""


class _Unavailable(_Interrupted):
    """下载源返回错误状态：可以换源，但只有临时状态值得按块重试。"""

    def __init__(self, status):
        super().__init__(_UNAVAILABLE)
        self.status = status


def _pause(cancel, seconds):
    end = monotonic() + seconds
    while (left := end - monotonic()) > 0:
        _check(cancel)
        sleep(min(.05, left))
    _check(cancel)


def _retry(action, cancel, statuses=_RETRY_STATUS):
    for attempt in range(_ATTEMPTS):
        try:
            return action(attempt)
        except _Interrupted as exc:
            if attempt + 1 == _ATTEMPTS or isinstance(exc, _Unavailable) and exc.status not in statuses:
                raise
        _pause(cancel, _BACKOFF * (attempt + 1))


@contextmanager
def _network(cancel):
    _check(cancel)
    try:
        yield
    except (IncompleteRead, OSError) as exc:
        _check(cancel)
        if isinstance(exc, ssl.SSLError):
            raise TranslationError("网络连接或证书验证失败，请检查网络和代理设置后重试。") from exc
        raise _Interrupted("下载中断或超时，请检查网络后重试。") from exc
    except (HTTPException, ValueError) as exc:
        raise TranslationError(_UNAVAILABLE + "下载地址或响应未通过安全校验。") from exc


def _manifest(url, host, cancel, _attempt):
    with _network(cancel):
        with _request(cancel, (url, {host})) as response:
            if response.status != 200:
                raise TranslationError(_INVALID)
            raw = bytearray()
            while block := response.read1(65536):
                _check(cancel)
                raw.extend(block)
                if len(raw) > MAX_MANIFEST:
                    break  # 交给 parse_manifest 拒绝超限清单，不再读取后续内容。
    return raw


def _source(url, cancel):
    with _network(cancel):
        host = origin(url)
    # 只对超时和断连重试清单；站点明确返回错误状态时立即换到 GitHub。
    raw = _retry(partial(_manifest, url, host, cancel), cancel, statuses=())
    with _network(cancel):
        # 默认站点的清单只用于发现镜像。拒绝后仅使用内置 GitHub 地址，不沿用清单中的链接。
        try:
            extension = parse_manifest(raw, url).get("translation")
        except ValueError:
            if url != DEFAULT_MANIFEST_URL:
                raise
            return None
        if extension is None:
            return None
        if extension["sha256"] != package.ARCHIVE_SHA256 or extension["size"] != package.ARCHIVE_BYTES:
            if url == DEFAULT_MANIFEST_URL:
                return None
            raise TranslationError("翻译包大小或 SHA-256 与内置版本不符。")
        return extension["url"], {host}


@contextmanager
def _request(cancel, source, offset=0, tag=None, end=None):
    # Cloudflare 会拦截没有应用标识的自动化请求（1010），与主更新使用同一 UA。
    headers = {"Accept-Encoding": "identity", "User-Agent": "GridStruct-V2"}
    if offset:
        headers["Range"] = f"bytes={offset}-{'' if end is None else end}"
    if tag:
        headers["If-Range"] = tag
    url, hosts = source
    deadline = monotonic() + _TIMEOUT
    for _ in range(6):
        with ExitStack() as stack:
            with _network(cancel):
                target = urlsplit(url)
                if origin(url) not in hosts:
                    raise TranslationError(_UNAVAILABLE + "已拒绝不受信的下载重定向。")
                response = stack.enter_context(transport.get(target, headers, deadline, _TIMEOUT, cancel))
                if "Transfer-Encoding" in response.headers and "Content-Length" in response.headers:
                    raise TranslationError(_INVALID) from ValueError("下载响应同时包含 Transfer-Encoding 和 Content-Length。")
                if hosts != GITHUB_HOSTS and 400 <= response.status < 600 and not (offset and response.status == 416):
                    raise _Unavailable(response.status) from ValueError(f"HTTP {response.status}")
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise TranslationError(_UNAVAILABLE) from ValueError("下载重定向缺少目标。")
                    url = urljoin(url, location)
                    continue
            yield response
            return
    raise TranslationError(_UNAVAILABLE) from ValueError("下载重定向超过 5 次。")


def _progress(offset, total):
    if total < 1024 * 1024:
        size = f"{offset} / {total} B"
    else:
        size = f"{offset / 1048576:.1f} / {total / 1048576:.1f} MB"
    return f"正在下载：{size}（{offset * 100 // total}%）"


def _reporter(on_stage):
    next_update = 0

    def report(offset):
        nonlocal next_update
        total = package.ARCHIVE_BYTES
        if on_stage and (monotonic() >= next_update or offset == total):
            on_stage(_progress(offset, total))
            next_update = monotonic() + .2

    return report


_TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_QUOTED = r'"(?:[\t !#-\[\]-~\x80-\xff]|\\[\t -~\x80-\xff])*"'
_MEDIA_TYPE = re.compile(rf"({_TOKEN}/{_TOKEN})((?:[ \t]*;[ \t]*{_TOKEN}=(?:{_TOKEN}|{_QUOTED}))*)")


def _check_media_type(headers):
    types = set()
    for value in headers.get_all("Content-Type", []):
        match = _MEDIA_TYPE.fullmatch(value.strip(" \t"))
        if not match or match[1].lower().startswith("multipart/"):
            raise TranslationError(_INVALID) from ValueError("下载响应的 Content-Type 无效，请重新下载。")
        types.add((match[1].lower(), match[2].strip()))
    if len(types) > 1:
        raise TranslationError(_INVALID) from ValueError("下载响应的 Content-Type 不唯一，请重新下载。")


def _receive(response, cache, offset, tag, cancel, report, source, *, allow_ranges=True):
    """处理首个响应，返回写到的位置和验证器。未写完的部分由调用方改走并发分块。"""
    total = package.ARCHIVE_BYTES
    headers = response.headers
    tags = headers.get_all("ETag", [])
    etag = tags[0] if len(tags) == 1 else None
    if response.status in {200, 206}:
        _check_media_type(headers)
    if response.status == 206:
        expected = f"bytes {offset}-{total - 1}/{total}"
        if (not 0 < offset < total or headers.get_all("Content-Range") != [expected]
                or tags and etag != tag):
            raise TranslationError("续传校验未通过，请重新下载。") from ValueError("续传响应的 Content-Range 或版本不符，请重新下载。")
    elif response.status == 200:
        # ETag 变化（If-Range 不匹配）或不支持 Range 都会回到这里，从头顺序写入新残件。
        offset = 0
        tag = etag if _strong(etag) else None
        cache.reset(json.dumps(_metadata(tag, source)).encode("ascii") if tag else None)
    elif response.status == 404:
        raise TranslationError(_UNAVAILABLE) from ValueError("HTTP 404，发行资产尚未发布或暂不可用，可先使用本地 ZIP 导入。")
    elif response.status in _RETRY_STATUS:
        raise _Interrupted(_UNAVAILABLE) from ValueError(f"下载服务暂不可用（HTTP {response.status}），请稍后重试。")
    else:
        raise TranslationError(_UNAVAILABLE) from ValueError(f"下载失败（HTTP {response.status}），可使用本地 ZIP 导入。")
    if "Content-Length" in headers and headers.get_all("Content-Length") != [str(total - offset)]:
        raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
    # 只有强验证器加上已证实的 Range 支持才能拼接分块，否则整包顺序流式写入。
    ranged = (allow_ranges and _strong(tag)
              and (response.status == 206 or headers.get("Accept-Ranges", "").strip().lower() == "bytes"))
    switch = offset + _CHUNK if ranged else total
    while True:
        if switch <= offset < total:
            return offset, tag
        with _network(cancel):
            chunk = response.read1(min(256 * 1024, total - offset + 1))
        _check(cancel)
        if not chunk:
            break
        offset += len(chunk)
        if offset > total:
            raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
        cache.write(PART, chunk)
        report(offset)
    if offset != total:
        raise _Interrupted("下载中断，请检查网络后重试。")
    return offset, tag


def _chunk(response, start, end, tag, cancel):
    """分块只接受与请求完全对齐的 206。错位和短读可重试，版本变化只能整包重来。"""
    status = response.status
    if status not in {200, 206}:
        raise _Unavailable(status) from ValueError(f"分块下载失败（HTTP {status}）。")
    headers = response.headers
    tags = headers.get_all("ETag", [])
    if tags and tags != [tag]:
        raise TranslationError("下载文件已变化，请重新下载。") from ValueError("分块响应的 ETag 与首段不一致。")
    if status == 200:
        raise _RangeIgnored("下载链路忽略了分块请求。")
    if status != 206:
        raise _Interrupted(_INVALID) from ValueError("分块请求未返回 206。")
    _check_media_type(headers)
    length = end - start + 1
    if (headers.get_all("Content-Range") != [f"bytes {start}-{end}/{package.ARCHIVE_BYTES}"]
            or "Content-Length" in headers and headers.get_all("Content-Length") != [str(length)]):
        raise _Interrupted(_INVALID) from ValueError("分块响应的 Content-Range 或 Content-Length 与请求不符。")
    data = bytearray(length)
    received = 0
    while received < length:
        with _network(cancel):
            count = response.readinto(memoryview(data)[received:])
        if not count:
            raise _Interrupted("下载中断，请检查网络后重试。")
        received += count
    with _network(cancel):
        if response.read1(1):
            raise _Interrupted(_INVALID) from ValueError("分块响应超出请求范围。")
    return data


def _fetch(source, start, end, tag, cancel, _attempt):
    # 自有源和企业网关可能只放行无参数的固定路径：重试始终用原地址，只靠 Range 头定位。
    with _request(cancel, source, start, end=end) as response:
        return _chunk(response, start, end, tag, cancel)


def _ranges(cache, offset, tag, cancel, report, source):
    """并发取块、按偏移顺序追加。残件始终是连续前缀，中断后可按原验证器续传。"""
    total = package.ARCHIVE_BYTES
    stop = Event()

    def halted():
        return stop.is_set() or bool(cancel and cancel())

    starts = iter(range(offset, total, _CHUNK))
    pending = deque()
    pool = ThreadPoolExecutor(_WORKERS, thread_name_prefix="translation-download")
    try:
        while True:
            while len(pending) < _WINDOW and (start := next(starts, None)) is not None:
                end = min(start + _CHUNK, total) - 1
                pending.append(pool.submit(_retry, partial(_fetch, source, start, end, tag, halted), halted))
            if not pending:
                return
            wait([pending[0]], timeout=.05)
            _check(cancel)
            if pending[0].done():
                data = pending.popleft().result()
                cache.write(PART, data)
                offset += len(data)
                report(offset)
    finally:
        stop.set()
        # 等后台线程关掉各自的连接再返回，随后才会清理残件或释放安装锁。
        pool.shutdown(wait=True, cancel_futures=True)


def _transfer(cache, cancel, on_stage, source):
    source_id = sha256(source[0].encode()).hexdigest()
    offset, tag = _resume(cache, source_id)
    report = _reporter(on_stage)
    with _request(cancel, source, offset, tag) as response:
        if response.status == 416 and offset:
            if offset == package.ARCHIVE_BYTES:
                return  # 已写完但上次未发布，仍须完整安装校验。
            offset = None
        else:
            offset, tag = _receive(response, cache, offset, tag, cancel, report, source_id)
    if offset is None:
        cache.clear()
        with _request(cancel, source) as response:
            offset, tag = _receive(response, cache, 0, None, cancel, report, source_id)
    if offset < package.ARCHIVE_BYTES:
        try:
            _ranges(cache, offset, tag, cancel, report, source)
        except _RangeIgnored:
            # 链路忽略 Range 返回完整 200：停掉分块并清残件，改为一次不切块的顺序流式下载。
            cache.clear()
            with _request(cancel, source) as response:
                _receive(response, cache, 0, None, cancel, report, source_id, allow_ranges=False)


def _download(cache, cancel, on_stage, url):
    if url:
        before = cache.expected.get(PART)
        try:
            source = _source(url, cancel)
            if source:
                return _transfer(cache, cancel, on_stage, source)
        except _Interrupted:
            _check(cancel)
            # 自有源已续写出可续传的前缀时保留给下次；换站会因来源不同而整包重来。
            if cache.expected.get(PART) != before and _resume(cache)[0]:
                raise
        logging.info("自有源不可用或未提供翻译包，已切换到 GitHub")
        if on_stage:
            on_stage("已切换到 GitHub 下载翻译包…")
    _transfer(cache, cancel, on_stage, (_URL, GITHUB_HOSTS))


def download_package(data_dir=None, cancel=None, *, on_stage=None, queued_identity=None, update_url=""):
    """显式下载并安装。断网时仅保留可续传的已写字节。"""
    try:
        if cancel and cancel():
            if queued_identity is not None:
                try:
                    discard_download(data_dir, expected=queued_identity)
                except TranslationError as exc:
                    raise package.TranslationCancelled("已取消下载。未下载完的文件正被占用，请稍后清除。") from exc
            raise package.TranslationCancelled("已取消下载。")
        with (package._locked(data_dir, exclusive=True, cancel=cancel) as lease,
              open_cache(lease[0].parent, writable=True, create=True) as cache):
            preserve = False
            try:
                _download(cache, cancel, on_stage, update_url or os.getenv("GRIDSTRUCT_UPDATE_URL"))
                _check(cancel)
                cache.verify()
                stream = cache.files[PART]
                stream.seek(0)
                return package.install_package(stream, data_dir, cancel, on_stage=on_stage, _lease=lease)
            except _Interrupted:
                _check(cancel)
                preserve = bool(_resume(cache)[0])
                raise
            finally:
                if not preserve:
                    cache.clear()
    except OSError as exc:
        raise package._operation_error(exc) from exc
