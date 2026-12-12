"""只在用户明确请求时获取固定 ZIP。HTTP 验证器仅用于续传，信任锚仍由安装器提供。"""

from contextlib import contextmanager
from http.client import HTTPException
import json
import os
import re
import socket
import ssl
from threading import Event, Thread
from time import monotonic
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPErrorProcessor, HTTPSHandler, Request, build_opener

from . import package
from .package import PACKAGE_ID, TranslationCancelled, TranslationError

_URL = f"https://github.com/Clayprocess/GridStruct-v2/releases/download/translation-pack-v2/{PACKAGE_ID}.zip"
_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_TIMEOUT = 12
_SIZE_ERROR = "扩展包大小不符，请重新下载。"


def _strong(tag):
    return isinstance(tag, str) and re.fullmatch(r'"[!#-~\x80-\xff]*"', tag)


def _metadata(tag):
    return dict(package_id=PACKAGE_ID, archive_sha256=package.ARCHIVE_SHA256,
                archive_bytes=package.ARCHIVE_BYTES, strong_etag=tag)


def _paths(root):
    folder = root / ".download"
    return folder / "package.part", folder / "package.json"


def _resume(part, meta):
    try:
        size = package._plain(part)
        if not 0 < size <= package.ARCHIVE_BYTES or package._plain(meta) > 65536:
            return 0, None
        info = json.loads(meta.read_bytes())
    except (FileNotFoundError, ValueError, RecursionError):
        return 0, None
    tag = info.get("strong_etag") if isinstance(info, dict) else None
    if _strong(tag) and info == _metadata(tag) and type(info["archive_bytes"]) is int:
        return size, tag
    return 0, None


def can_resume_download(data_dir=None):
    """只检查固定路径，不创建目录、获取写锁或访问网络。"""
    root = package._root(data_dir)
    try:
        for directory in (root.parent, root, root / ".download"):
            package._plain(directory, directory=True)
        return bool(_resume(*_paths(root))[0])
    except (OSError, TranslationError):
        return False


def _clear(part, meta):
    part.unlink(missing_ok=True)
    meta.unlink(missing_ok=True)


def discard_download(data_dir=None):
    try:
        with package._locked(data_dir, exclusive=True) as (dest, _, _):
            part, meta = _paths(dest.parent)
            if os.path.lexists(part.parent):
                package._plain(part.parent, directory=True)
                _clear(part, meta)
    except OSError as exc:
        raise package._operation_error(exc) from exc


class _ManualStatus(HTTPErrorProcessor):
    # 返回原响应，避免 urllib 在检查目标前跟随 Location。
    def https_response(self, request, response):
        return response


class _Interrupted(TranslationError):
    """只有临时网络故障可以留下受验证器约束的残件。"""


def _check(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消下载。")


@contextmanager
def _network(cancel):
    _check(cancel)
    try:
        yield
    except (HTTPException, OSError) as exc:
        _check(cancel)
        reason = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise TranslationError("下载证书验证失败，请检查网络和代理设置。") from exc
        raise _Interrupted("下载中断或超时，请检查网络后重试。") from exc
    except ValueError as exc:
        raise TranslationError("下载地址或网络响应无效。") from exc


def _request(offset, tag, cancel):
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers.update({"Range": f"bytes={offset}-", "If-Range": tag})
    url = _URL
    opener = build_opener(HTTPSHandler(context=ssl.create_default_context()), _ManualStatus())
    with _network(cancel):
        for _ in range(6):
            _check(cancel)
            target = urlsplit(url)
            if target.scheme != "https" or target.netloc.lower() not in _HOSTS:
                raise TranslationError("已拒绝不受信的下载重定向。")
            response = opener.open(Request(url, headers=headers), timeout=_TIMEOUT)
            if response.status not in {301, 302, 303, 307, 308}:
                return response
            with response:
                location = response.headers.get("Location")
                if not location:
                    raise TranslationError("下载重定向缺少目标。")
                url = urljoin(url, location)
    raise TranslationError("下载重定向超过 5 次。")


@contextmanager
def _interruptible(response, cancel):
    if not cancel:
        yield
        return
    # read1 也会阻塞在首字节上。只中断底层连接，文件和响应仍由下载线程关闭。
    sock = response.fp.raw._sock
    done = Event()

    def watch():
        while not done.wait(.1):
            if cancel():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    return  # 读线程已关闭连接。
                return

    watcher = Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def _progress(offset, total):
    if total < 1024 * 1024:
        size = f"{offset} / {total} B"
    else:
        size = f"{offset / 1048576:.1f} / {total / 1048576:.1f} MB"
    return f"正在下载：{size}（{offset * 100 // total}%）"


def _receive(response, part, meta, offset, tag, cancel, on_stage):
    total = package.ARCHIVE_BYTES
    headers = response.headers
    tags = headers.get_all("ETag", [])
    etag = tags[0] if len(tags) == 1 else None
    if response.status == 206:
        expected = f"bytes {offset}-{total - 1}/{total}"
        if (not 0 < offset < total or headers.get_all("Content-Range") != [expected]
                or tags and etag != tag):
            raise TranslationError("续传响应的 Content-Range 或版本不符，请重新下载。")
    elif response.status == 200:
        _clear(part, meta)
        offset = 0
        if _strong(etag):
            meta.write_text(json.dumps(_metadata(etag)), encoding="ascii")
    elif response.status == 404:
        raise TranslationError("HTTP 404，发行资产尚未发布或暂不可用，可先使用本地 ZIP 导入。")
    elif response.status in {408, 429, 500, 502, 503, 504}:
        raise _Interrupted(f"下载服务暂不可用（HTTP {response.status}），请稍后重试。")
    else:
        raise TranslationError(f"下载失败（HTTP {response.status}），可使用本地 ZIP 导入。")
    if "Content-Length" in headers and headers.get_all("Content-Length") != [str(total - offset)]:
        raise TranslationError(_SIZE_ERROR)
    next_update = 0
    with part.open("ab" if offset else "xb") as stream, _interruptible(response, cancel):
        while True:
            with _network(cancel):
                chunk = response.read1(min(256 * 1024, total - offset + 1))
            _check(cancel)
            if not chunk:
                break
            offset += len(chunk)
            if offset > total:
                raise TranslationError(_SIZE_ERROR)
            stream.write(chunk)
            if on_stage and (monotonic() >= next_update or offset == total):
                on_stage(_progress(offset, total))
                next_update = monotonic() + .2
    if offset != total:
        raise _Interrupted("下载中断，请检查网络后重试。")


def _transfer(part, meta, cancel, on_stage):
    offset, tag = _resume(part, meta)
    if not offset:
        _clear(part, meta)
    with _request(offset, tag, cancel) as response:
        if response.status != 416 or not offset:
            return _receive(response, part, meta, offset, tag, cancel, on_stage)
        if offset == package.ARCHIVE_BYTES:
            return  # 已写完但上次未发布，仍须完整安装校验。
    _clear(part, meta)
    with _request(0, None, cancel) as response:
        _receive(response, part, meta, 0, None, cancel, on_stage)


def download_package(data_dir=None, cancel=None, *, on_stage=None):
    """显式下载并安装。断网时仅保留可续传的已写字节。"""
    try:
        with package._locked(data_dir, exclusive=True, cancel=cancel) as lease:
            part, meta = _paths(lease[0].parent)
            part.parent.mkdir(mode=0o700, exist_ok=True)
            package._plain(part.parent, directory=True)
            preserve = False
            try:
                _transfer(part, meta, cancel, on_stage)
                _check(cancel)
                return package.install_package(part, data_dir, cancel, on_stage=on_stage, _lease=lease)
            except _Interrupted:
                _check(cancel)
                preserve = bool(_resume(part, meta)[0])
                raise
            finally:
                if not preserve:
                    _clear(part, meta)
    except OSError as exc:
        raise package._operation_error(exc) from exc
