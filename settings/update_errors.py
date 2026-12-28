"""更新失败只记录可公开的诊断字段，避免把签名链接、代理凭据或本机路径写入日志。"""

from datetime import datetime
import errno
from http.client import HTTPException
import logging
import ssl
from urllib.error import HTTPError, URLError

import update

_LOG_LIMIT = 256 * 1024
INVALID_ADDRESS = "更新地址格式不正确，请输入以 https:// 开头的完整地址。"


def _storage_error(error):
    role = "更新文件"
    cause = error
    if isinstance(error, update.UpdateStorageError):
        role = error.role
        cause = error.original
    return role, cause


def _error_code(error):
    return getattr(error, "winerror", None) or getattr(error, "errno", None)


def _message(error):
    if isinstance(error, update.InvalidUpdateAddress):
        return INVALID_ADDRESS
    if isinstance(error, update.UpdateChanged):
        return "本机文件或更新清单已变化，请重新检查更新。"
    if isinstance(error, update.DownloadIncomplete):
        return "下载中断，文件不完整，请检查网络后重试。"
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLEOFError):
        return "下载中断，请检查网络后重试。"
    if isinstance(reason, ssl.SSLError):
        return "无法建立安全连接，请核对更新源地址和电脑时间后重试。"
    if isinstance(error, (URLError, TimeoutError, ConnectionError, HTTPException)):
        return "网络连接失败或下载中断，请检查网络后重试。"
    if isinstance(error, OSError) or isinstance(reason, OSError):
        role, cause = _storage_error(error if isinstance(error, OSError) else reason)
        code = _error_code(cause)
        if isinstance(cause, PermissionError) or code in (errno.EACCES, errno.EPERM, 5):
            return f"无法写入{role}（权限不足或文件为只读，错误码 {code}），请检查文件夹权限或取消只读属性后重试。"
        if code in (32, 33):
            return f"{role}中的文件正被其他程序或云同步占用（错误码 {code}），请关闭同步/杀毒占用后重试。"
        if isinstance(cause, FileNotFoundError) or code in (errno.ENOENT, 2, 3, 362, 396):
            return f"无法读取{role}中的文件（可能尚未从云盘完整下载到本地，错误码 {code}），请确认已全部离线保留后重试。"
        if code in (errno.ENOSPC, 112):
            return f"磁盘空间不足，无法写入{role}中的更新文件（错误码 {code}），请清理空间后重试。"
        return f"更新文件读写失败（{role}，错误码 {code}），请检查文件夹权限和磁盘状态后重试。"
    return "下载文件不完整或校验未通过，请重新检查更新。"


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
