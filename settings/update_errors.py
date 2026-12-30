"""更新失败只记录可公开的诊断字段，避免把签名链接、代理凭据或本机路径写入日志。"""

from datetime import datetime
import errno
from http.client import HTTPException
import logging
import ssl
from urllib.error import HTTPError, URLError

import update

_LOG_LIMIT = 256 * 1024
INVALID_ADDRESS = "更新地址格式不正确，请填写有效的 HTTPS 目录或清单地址（https://），不要包含查询参数或片段。"
_ACCESS = "权限不足或文件为只读，请检查文件夹权限或取消只读属性。"
_BUSY = "文件正被其他程序或云同步占用，请关闭占用程序后重试。"
_MISSING = "找不到文件，可能尚未从云盘完整下载到本地，请确认已全部离线保留。"
_FULL = "磁盘空间不足，请清理空间后重试。"
_WINDOWS_STORAGE = {
    2: _MISSING, 3: _MISSING, 5: _ACCESS, 32: _BUSY, 33: _BUSY, 112: _FULL,
    362: "云文件提供程序未运行，请启动云盘客户端后重试。",
    388: "云盘网络不可用，请恢复网络连接后重试。",
    391: "云文件正在使用，请关闭占用程序并等待同步完成后重试。",
    396: "云文件不支持此硬链接，请将应用移至非同步目录后重试。",
}


def _storage_error(error):
    role = "更新文件"
    cause = error
    if isinstance(error, update.UpdateStorageError):
        role = error.role
        cause = error.original
    return role, cause


def _error_code(error):
    return getattr(error, "winerror", None) or getattr(error, "errno", None)


def _storage_tip(cause):
    # Windows 会把共享冲突等多种错误都映射为 PermissionError(EACCES)。
    winerror = getattr(cause, "winerror", None)
    if winerror in _WINDOWS_STORAGE:
        return _WINDOWS_STORAGE[winerror]
    if isinstance(cause, PermissionError) or cause.errno in (errno.EACCES, errno.EPERM):
        return _ACCESS
    if isinstance(cause, FileNotFoundError) or cause.errno == errno.ENOENT:
        return _MISSING
    if cause.errno == errno.ENOSPC:
        return _FULL
    if isinstance(cause, FileExistsError):
        return "另一个入口可能正在更新，请稍后重试。"
    return "读写失败，请检查文件夹权限和磁盘状态后重试。"


def _message(error):
    if isinstance(error, update.InvalidUpdateAddress):
        return INVALID_ADDRESS
    if isinstance(error, update.UpdateChanged):
        return "本机文件或更新清单已变化，请重新检查更新。"
    if isinstance(error, update.DownloadIncomplete):
        return "下载中断，文件不完整，请检查网络后重试。"
    if isinstance(error, update.ManifestError):
        return "更新清单格式错误或协议版本不兼容，请核对更新源或联系维护人。"
    if isinstance(error, update.HashMismatch):
        return "更新文件 SHA-256 校验失败，文件可能已损坏，已停止安装。请重新下载。"
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLEOFError):
        return "下载中断，请检查网络后重试。"
    if isinstance(reason, ssl.SSLError):
        return "无法建立安全连接，请核对更新源地址和电脑时间后重试。"
    if isinstance(error, (URLError, TimeoutError, ConnectionError, HTTPException)):
        return "网络连接失败或下载中断，请检查网络后重试。"
    if isinstance(error, OSError):
        role, cause = _storage_error(error)
        code = _error_code(cause)
        label = f"（错误码 {code}）" if code is not None else ""
        return f"{role}{label}：{_storage_tip(cause)}"
    return "更新未完成，请重新检查更新或联系维护人。"


def _detail(error, message):
    # 异常原文可能来自不受信任的响应。仅允许固定文案和数字，不依赖敏感词黑名单。
    if isinstance(error, update.DownloadIncomplete):
        return f"下载不完整，收到 {error.received}/{error.expected} 字节"
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLError):
        return type(reason).__name__
    if isinstance(reason, OSError):
        role, cause = _storage_error(reason)
        return f"{role} {type(cause).__name__} code={_error_code(cause)} {message}"
    if isinstance(error, ValueError):
        for text in ("更新文件 SHA-256 不符", "文件超出声明大小", "ZIP 条目与清单不符",
                     "ZIP 条目类型或大小无效", "拒绝链接", "拒绝跨站", "禁止同版本覆盖安装",
                     "禁止安装较旧版本", "发布清单或本机安装已变化"):
            if str(error).startswith(text):
                return text
    return message


def report_update_error(root, phase, error):
    message = _message(error)
    detail = _detail(error, message)
    record = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {phase} {type(error).__name__} {detail}\n"
    logging.warning("%s", record.rstrip())
    try:
        path = update.checked_path(root, "user-data/update.log")
        path.parent.mkdir(exist_ok=True)
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            return message
        with path.open("a+b") as log:
            log.write(record.encode("utf-8"))
            if log.tell() > _LOG_LIMIT:
                log.seek(-_LOG_LIMIT, 2)
                tail = log.read().partition(b"\n")[2]
                log.truncate(0)
                log.write(tail)
    except (OSError, ValueError):
        logging.exception("无法写入更新日志")
    return message
