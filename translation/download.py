"""只在用户明确请求时获取固定 ZIP。HTTP 验证器仅用于续传，信任锚仍由安装器提供。"""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from http.client import HTTPException, IncompleteRead
import json
import logging
import os
import re
import ssl
from time import monotonic
from urllib.parse import urljoin, urlsplit

from update import DEFAULT_MANIFEST_URL, GITHUB_HOSTS, GITHUB_RELEASES, MAX_MANIFEST, origin, parse_manifest

from . import package, transport
from .cache import META, PART, open_cache
from .transport import check as _check
from .package import PACKAGE_ID, TranslationError

_URL = f"{GITHUB_RELEASES}/download/translation-pack-v2/{PACKAGE_ID}.zip"

_TIMEOUT = 12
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


def _source(url, cancel):
    with _network(cancel):
        host = origin(url)
        with _request(0, None, cancel, (url, {host})) as response:
            if response.status != 200:
                raise TranslationError(_INVALID)
            raw = bytearray()
            while block := response.read1(65536):
                _check(cancel)
                raw.extend(block)
                if len(raw) > MAX_MANIFEST:
                    break  # 交给 parse_manifest 拒绝超限清单，不再读取后续内容。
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
def _request(offset, tag, cancel, source):
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers.update({"Range": f"bytes={offset}-", "If-Range": tag})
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
                    raise _Interrupted(_UNAVAILABLE)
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


def _receive(response, cache, offset, tag, cancel, on_stage, source):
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
        offset = 0
        cache.reset(json.dumps(_metadata(etag, source)).encode("ascii") if _strong(etag) else None)
    elif response.status == 404:
        raise TranslationError(_UNAVAILABLE) from ValueError("HTTP 404，发行资产尚未发布或暂不可用，可先使用本地 ZIP 导入。")
    elif response.status in {408, 429, 500, 502, 503, 504}:
        raise _Interrupted(_UNAVAILABLE) from ValueError(f"下载服务暂不可用（HTTP {response.status}），请稍后重试。")
    else:
        raise TranslationError(_UNAVAILABLE) from ValueError(f"下载失败（HTTP {response.status}），可使用本地 ZIP 导入。")
    if "Content-Length" in headers and headers.get_all("Content-Length") != [str(total - offset)]:
        raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
    next_update = 0
    while True:
        with _network(cancel):
            chunk = response.read1(min(256 * 1024, total - offset + 1))
        _check(cancel)
        if not chunk:
            break
        offset += len(chunk)
        if offset > total:
            raise TranslationError(_INVALID) from ValueError(_SIZE_ERROR)
        cache.write(PART, chunk)
        if on_stage and (monotonic() >= next_update or offset == total):
            on_stage(_progress(offset, total))
            next_update = monotonic() + .2
    if offset != total:
        raise _Interrupted("下载中断，请检查网络后重试。")


def _transfer(cache, cancel, on_stage, source):
    source_id = sha256(source[0].encode()).hexdigest()
    offset, tag = _resume(cache, source_id)
    with _request(offset, tag, cancel, source) as response:
        if response.status != 416 or not offset:
            return _receive(response, cache, offset, tag, cancel, on_stage, source_id)
        if offset == package.ARCHIVE_BYTES:
            return  # 已写完但上次未发布，仍须完整安装校验。
    cache.clear()
    with _request(0, None, cancel, source) as response:
        _receive(response, cache, 0, None, cancel, on_stage, source_id)


def _download(cache, cancel, on_stage, url):
    if url:
        try:
            source = _source(url, cancel)
            if source:
                return _transfer(cache, cancel, on_stage, source)
        except _Interrupted:
            _check(cancel)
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
