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
from threading import Event, Lock
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

from update import (
    DEFAULT_MANIFEST_URL, GITHUB_HOSTS, GITHUB_RELEASES, MAX_MANIFEST, normalize_source, origin, parse_manifest,
)

from . import package, transport
from .cache import META, PART, open_cache
from .transport import check as _check
from .package import PACKAGE_ID, TranslationError

_URL = f"{GITHUB_RELEASES}/download/translation-pack-v2/{PACKAGE_ID}.zip"

_CONNECT_TIMEOUT = 30
_READ_TIMEOUT = 30
# 默认 2 MiB 分块配 8 并发、16 块窗口与 30s 超时，兼顾长连接复用与企业代理首字节扫描；遇超时自动降级回 512 KiB。
_CHUNK = 2 * 1024 * 1024
_FALLBACK_CHUNK = 512 * 1024
_WORKERS = 8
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


class _TimedOut(_Interrupted):
    """单块连接或读取超时，用于触发分片尺寸自适应降级。"""


class _StreamInterrupted(_Interrupted):
    """顺序流已落盘，不在首段重试里重复下载整包。"""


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


def _retry(action, cancel, statuses=_RETRY_STATUS, *, attempts=None):
    total = _ATTEMPTS if attempts is None else attempts
    for attempt in range(total):
        try:
            return action(attempt)
        except _Interrupted as exc:
            if (attempt + 1 == total or isinstance(exc, _StreamInterrupted)
                    or isinstance(exc, _Unavailable) and exc.status not in statuses):
                raise
        _pause(cancel, _BACKOFF * (attempt + 1))


@contextmanager
def _network(cancel, interrupted=_Interrupted, *, stage="读取响应"):
    _check(cancel)
    try:
        yield
    except (IncompleteRead, OSError) as exc:
        _check(cancel)
        if isinstance(exc, ssl.SSLError) and not isinstance(exc, ssl.SSLEOFError):
            raise TranslationError("网络连接或证书验证失败，请检查网络和代理设置后重试。") from exc
        cause = package._Diagnostic(f"{stage}：{type(exc).__name__}")
        err_cls = _TimedOut if isinstance(exc, TimeoutError) and interrupted is _Interrupted else interrupted
        raise err_cls("下载中断或超时，请检查网络后重试。") from cause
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
    try:
        url = normalize_source(url)
    except ValueError:
        # 兼容旧版保存的固定清单地址，任意其他路径仍在 normalize_source 拒收。
        target = urlsplit(url) if isinstance(url, str) else None
        if (not target or target.scheme != "https" or target.query or target.fragment
                or target.path not in ("/manifest.json", "/releases/manifest.json")):
            raise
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


class _TransferState:
    """单次下载共享的已校验重定向目标与自适应分片尺寸。"""

    def __init__(self, source):
        self.origin_url, self.hosts = source
        self._lock = Lock()
        self._resolved_url = None
        self._chunk_size = _CHUNK
        self.fallback_chunk = min(_CHUNK, _FALLBACK_CHUNK)

    @property
    def chunk_size(self):
        return self._chunk_size

    def downgrade_chunk(self):
        with self._lock:
            if self._chunk_size > self.fallback_chunk:
                self._chunk_size = self.fallback_chunk
            return self._chunk_size

    def cached_url(self):
        with self._lock:
            return self._resolved_url

    def cache_url(self, final_url):
        if not final_url or final_url == self.origin_url:
            return
        with self._lock:
            self._resolved_url = final_url

    def invalidate_url(self, stale_url):
        with self._lock:
            if self._resolved_url == stale_url:
                self._resolved_url = None


@contextmanager
def _request(cancel, source, offset=0, tag=None, end=None, resolved=None):
    # Cloudflare 会拦截没有应用标识的自动化请求（1010），与主更新使用同一 UA。
    headers = {"Accept-Encoding": "identity", "User-Agent": "GridStruct-V2"}
    if end is not None:
        headers["Range"] = f"bytes={offset}-{end}"
    if tag:
        headers["If-Range"] = tag
    url, hosts = source
    for _ in range(6):
        with ExitStack() as stack:
            with _network(cancel, stage="连接或响应头"):
                target = urlsplit(url)
                if origin(url) not in hosts:
                    raise TranslationError(_UNAVAILABLE + "已拒绝不受信的下载重定向。")
                deadline = monotonic() + _CONNECT_TIMEOUT
                response = stack.enter_context(transport.get(target, headers, deadline, _READ_TIMEOUT, cancel))
                if "Transfer-Encoding" in response.headers and "Content-Length" in response.headers:
                    raise TranslationError(_INVALID) from ValueError("下载响应同时包含 Transfer-Encoding 和 Content-Length。")
                if 400 <= response.status < 600 and not (offset and response.status == 416):
                    cause = package._Diagnostic(f"HTTP {response.status}")
                    if hosts == GITHUB_HOSTS and response.status not in _RETRY_STATUS:
                        raise TranslationError(_UNAVAILABLE) from cause
                    raise _Unavailable(response.status) from cause
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise TranslationError(_UNAVAILABLE) from ValueError("下载重定向缺少目标。")
                    url = urljoin(url, location)
                    continue
            if resolved is not None:
                resolved.append(url)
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


def _reset(cache, headers, source):
    tags = headers.get_all("ETag", [])
    tag = tags[0] if len(tags) == 1 else None
    # 没有强验证器时只允许本次下载，不把前缀留给下次续传。
    cache.reset(json.dumps(_metadata(tag, source)).encode("ascii") if _strong(tag) else None)
    return tag


def _stream(response, cache, cancel, report, source):
    """代理忽略 Range 或 If-Range 不匹配时，从头写入整条 200 流，不再探测分块。"""
    if response.status != 200:
        raise TranslationError(_INVALID)
    total = package.ARCHIVE_BYTES
    headers = response.headers
    _check_media_type(headers)
    if "Content-Length" in headers and headers.get_all("Content-Length") != [str(total)]:
        raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
    _reset(cache, headers, source)
    offset = 0
    while True:
        interrupted = _StreamInterrupted if offset else _Interrupted
        with _network(cancel, interrupted):
            chunk = response.read1(min(256 * 1024, total - offset + 1))
        _check(cancel)
        if not chunk:
            if offset != total:
                raise interrupted("下载中断，请检查网络后重试。") from package._Diagnostic("顺序流提前结束")
            return
        offset += len(chunk)
        if offset > total:
            raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
        cache.write(PART, chunk)
        report(offset)


def _chunk(response, start, end, tag, cancel, *, first=False):
    """首段和续传先确认数据位置；后续并发块若错位，允许单块重试。"""
    status = response.status
    if status not in {200, 206}:
        raise TranslationError(_INVALID) from package._Diagnostic(f"HTTP {status}")
    headers = response.headers
    tags = headers.get_all("ETag", [])
    if len(tags) > 1 or start and tags and tags != [tag]:
        raise TranslationError("下载文件已变化，请重新下载。") from ValueError("分块响应的 ETag 与首段不一致。")
    if status == 200:
        raise _RangeIgnored("下载链路忽略了分块请求。")
    _check_media_type(headers)
    length = end - start + 1
    if (headers.get_all("Content-Range") != [f"bytes {start}-{end}/{package.ARCHIVE_BYTES}"]
            or "Content-Length" in headers and headers.get_all("Content-Length") != [str(length)]):
        cause = package._Diagnostic("分块响应的 Content-Range 或 Content-Length 与请求不符。")
        if first:
            raise TranslationError("续传校验未通过，请重新下载。" if start else "首段校验未通过，请重新下载。") from cause
        raise _Interrupted(_INVALID) from cause
    data = bytearray(length)
    received = 0
    while received < length:
        with _network(cancel):
            count = response.readinto(memoryview(data)[received:])
        if not count:
            raise _Interrupted("下载中断，请检查网络后重试。") from package._Diagnostic("分块提前结束")
        received += count
    with _network(cancel):
        if response.read1(1):
            raise _Interrupted(_INVALID) from ValueError("分块响应超出请求范围。")
    transport.mark_reusable(response)
    return data


def _fetch(source, start, end, tag, cancel, _attempt, state=None):
    # 自有源和企业网关可能只放行无参数的固定路径：重试始终用原地址，只靠 Range 头定位。
    cached = state.cached_url() if state is not None else None
    if cached is not None:
        try:
            with _request(cancel, (cached, {origin(cached)}), start, end=end) as response:
                return _chunk(response, start, end, tag, cancel)
        except _Unavailable as exc:
            # 缓存的签名 CDN 地址过期（403/410）时清缓存，回退原始地址重过完整白名单。
            if exc.status not in (403, 410):
                raise
            state.invalidate_url(cached)
    resolved = []
    with _request(cancel, source, start, end=end, resolved=resolved) as response:
        data = _chunk(response, start, end, tag, cancel)
        if state is not None and resolved:
            state.cache_url(resolved[-1])
        return data


def _fetch_subchunks(source, start, end, tag, cancel, state, step):
    parts = []
    for sub_start in range(start, end + 1, step):
        sub_end = min(end, sub_start + step - 1)
        parts.append(_retry(
            partial(_fetch, source, sub_start, sub_end, tag, cancel, state=state),
            cancel,
        ))
    return b"".join(parts)


def _fetch_chunk(source, start, end, tag, cancel, state):
    if end - start + 1 <= state.fallback_chunk:
        return _retry(partial(_fetch, source, start, end, tag, cancel, state=state), cancel)

    for attempt in range(_ATTEMPTS):
        if state.chunk_size < end - start + 1:
            return _fetch_subchunks(source, start, end, tag, cancel, state, state.chunk_size)
        try:
            return _fetch(source, start, end, tag, cancel, attempt, state=state)
        except _TimedOut:
            # 任意一次重试遇代理扫描超时均立即降级回 512 KiB 拆分子块，不再重复超时大块。
            step = state.downgrade_chunk()
            return _fetch_subchunks(source, start, end, tag, cancel, state, step)
        except _Interrupted as exc:
            if (attempt + 1 == _ATTEMPTS or isinstance(exc, _StreamInterrupted)
                    or isinstance(exc, _Unavailable) and exc.status not in _RETRY_STATUS):
                raise
        _pause(cancel, _BACKOFF * (attempt + 1))


def _worker_fetch(source, start, end, tag, cancel, state, session):
    with session.bind():
        return _fetch_chunk(source, start, end, tag, cancel, state)


def _ranges(cache, offset, tag, cancel, report, source, state, session):
    """并发取块、按偏移顺序追加。残件始终是连续前缀，中断后可按原验证器续传。"""
    total = package.ARCHIVE_BYTES
    stop = Event()

    def halted():
        return stop.is_set() or bool(cancel and cancel())

    next_offset = offset
    pending = deque()
    pool = ThreadPoolExecutor(_WORKERS, thread_name_prefix="translation-download")
    try:
        while True:
            while len(pending) < _WINDOW and next_offset < total:
                start = next_offset
                end = min(start + state.chunk_size, total) - 1
                next_offset = end + 1
                pending.append(pool.submit(_worker_fetch, source, start, end, tag, halted, state, session))
            if not pending:
                return
            wait([pending[0]], timeout=.05)
            _check(cancel)
            while pending and pending[0].done():
                _check(cancel)
                data = pending.popleft().result()
                cache.write(PART, data)
                offset += len(data)
                report(offset)
    finally:
        stop.set()
        # 等后台线程关掉各自的连接再返回，随后才会清理残件或释放安装锁。
        pool.shutdown(wait=True, cancel_futures=True)


@contextmanager
def _diagnose(stage):
    try:
        yield
    except TranslationError as exc:
        exc.log_diagnostic("翻译包" + stage)
        raise


def _transfer(cache, cancel, on_stage, source, label):
    source_id = sha256(source[0].encode()).hexdigest()
    offset, tag = _resume(cache, source_id)
    total = package.ARCHIVE_BYTES
    if offset == total:
        return  # 已写完但上次未发布，仍须完整安装校验。
    report = _reporter(on_stage)
    state = _TransferState(source)

    with transport.Session() as session:
        downgraded = False

        def first(_attempt):
            nonlocal offset, tag, downgraded
            end = min(offset + state.chunk_size, total) - 1
            resolved = []
            try:
                with _request(cancel, source, offset, tag, end, resolved=resolved) as response:
                    if response.status == 416 and offset:
                        # 残件不再适用，下一次尝试也从零开始请求有界首段。
                        cache.clear()
                        offset, tag = 0, None
                        raise _Interrupted(_UNAVAILABLE) from package._Diagnostic("HTTP 416")
                    if response.status == 200:
                        offset, tag = 0, None
                        _stream(response, cache, cancel, report, source_id)
                        return total
                    data = _chunk(response, offset, end, tag, cancel, first=True)
                    if resolved:
                        state.cache_url(resolved[-1])
                    if not offset:
                        tag = _reset(cache, response.headers, source_id)
                    cache.write(PART, data)
                    report(end + 1)
                    return end + 1
            except _TimedOut:
                if end - offset + 1 > state.fallback_chunk:
                    state.downgrade_chunk()
                    downgraded = True
                raise

        with _diagnose(label + ("续传" if offset else "首段")):
            try:
                offset = _retry(first, cancel)
            except _TimedOut:
                # 即便前两次遇断连、最后一次才遇大块超时，也给降级后的 512 KiB 重试机会。
                if not downgraded:
                    raise
                downgraded = False
                offset = _retry(first, cancel)
        if offset < total:
            with _diagnose(label + "分块"):
                try:
                    _ranges(cache, offset, tag, cancel, report, source, state, session)
                except _RangeIgnored:
                    cache.clear()
                    with _request(cancel, source) as response:
                        _stream(response, cache, cancel, report, source_id)


def _download(cache, cancel, on_stage, url):
    if url:
        before = cache.expected.get(PART)
        try:
            with _diagnose("主源清单"):
                source = _source(url, cancel)
            if source:
                return _transfer(cache, cancel, on_stage, source, "主源")
            logging.warning("翻译包主源清单未提供匹配的翻译包")
        except _Interrupted:
            _check(cancel)
            # 自有源已续写出可续传的前缀时保留给下次；换站会因来源不同而整包重来。
            if cache.expected.get(PART) != before and _resume(cache)[0]:
                raise
        _check(cancel)
        if on_stage:
            on_stage("已切换到备用源下载翻译包…")
    _transfer(cache, cancel, on_stage, (_URL, GITHUB_HOSTS), "备用源" if url else "下载源")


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
