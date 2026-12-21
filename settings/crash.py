"""极简脱敏崩溃日志：仅在未捕获异常时写入有界 crash.log，不上传、不记录异常原文。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import socket
import sys
import threading
import traceback

MAX_CRASH_LOG = 200 * 1024
_WRITE_LOCK = threading.Lock()
_INSTALLED_SYS = None
_INSTALLED_THREAD = None
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 含空格用户名（如 Alice Smith）在后接路径分隔符时按整段匹配；无分隔符时停在空白或标点前。
_WIN_USER_RE = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+(?:[^\\/\r\n'\":\]),]+(?=[\\/])|[^\\/\s'\":\]),]+)",
    re.IGNORECASE,
)
_MAC_USER_RE = re.compile(r"/Users/(?:[^/\r\n'\":\]),]+(?=/)|[^/\s'\":\]),]+)", re.IGNORECASE)
_LINUX_USER_RE = re.compile(r"/home/(?:[^/\r\n'\":\]),]+(?=/)|[^/\s'\":\]),]+)", re.IGNORECASE)


def _app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parents[1]


def _default_log_path() -> Path:
    from .storage import data_directory

    return data_directory(create=True) / "logs" / "crash.log"


def _replace_prefix(text: str, prefix: str, replacement: str) -> str:
    if not prefix:
        return text
    variants = {prefix.rstrip("\\/")}
    variants.add(prefix.rstrip("\\/").replace("\\", "/"))
    variants.add(prefix.rstrip("\\/").replace("/", "\\"))
    for variant in sorted((v for v in variants if v), key=len, reverse=True):
        pattern = re.compile(re.escape(variant) + r"(?:[\\/])?", re.IGNORECASE)
        text = pattern.sub(replacement, text)
    return text


def sanitize_text(
    text: str,
    *,
    root: Path | None = None,
    home: Path | None = None,
    hostname: str | None = None,
) -> str:
    """剥离安装绝对路径前缀、用户目录、主机名和潜在邮箱。"""
    resolved_root = root if root is not None else _app_root()
    resolved_home = home if home is not None else Path.home()
    resolved_host = hostname if hostname is not None else socket.gethostname()

    text = _replace_prefix(text, str(resolved_root), "")
    text = _replace_prefix(text, str(resolved_home), "<user>/")
    text = _WIN_USER_RE.sub("<user>", text)
    text = _MAC_USER_RE.sub("<user>", text)
    text = _LINUX_USER_RE.sub("<user>", text)
    if resolved_host and len(resolved_host) >= 3:
        host_pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(resolved_host)}(?![A-Za-z0-9_])", re.IGNORECASE)
        text = host_pattern.sub("<host>", text)
    text = _EMAIL_RE.sub("<email>", text)
    return text


def _relative_frame_path(filename: str, root: Path) -> str:
    normalized = filename.replace("\\", "/")
    root_norm = str(root).replace("\\", "/").rstrip("/")
    compare_name = normalized.lower() if root_norm[1:2] == ":" else normalized
    compare_root = root_norm.lower() if root_norm[1:2] == ":" else root_norm
    if compare_name.startswith(compare_root + "/"):
        return normalized[len(root_norm) + 1:]
    if "site-packages/" in normalized:
        return "site-packages/" + normalized.split("site-packages/", 1)[1]
    if "\\" in filename or (len(filename) >= 2 and filename[1] == ":"):
        return f"<external>/{PureWindowsPath(filename).name}"
    if filename.startswith("/"):
        return f"<external>/{PurePosixPath(filename).name}"
    return normalized


def format_crash(
    exc_type: type[BaseException],
    tb,
    *,
    version: str,
    thread_name: str | None = None,
    root: Path | None = None,
    home: Path | None = None,
    hostname: str | None = None,
    now: datetime | None = None,
) -> str:
    """生成精简脱敏崩溃记录：时间、版本、线程、异常类型和相对模块堆栈。"""
    resolved_root = root if root is not None else _app_root()
    timestamp = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    thread = thread_name or threading.current_thread().name
    lines = [f"{timestamp} v{version} [{thread}] {exc_type.__name__}"]
    for frame in traceback.extract_tb(tb):
        rel = _relative_frame_path(frame.filename, resolved_root)
        lines.append(f"  {rel}:{frame.lineno} in {frame.name}")
    record = "\n".join(lines) + "\n"
    return sanitize_text(record, root=resolved_root, home=home, hostname=hostname)


def _append_bounded(path: Path, payload: bytes, max_bytes: int = MAX_CRASH_LOG) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1):
        return False
    with path.open("a+b") as handle:
        handle.write(payload)
        if handle.tell() > max_bytes:
            handle.seek(-max_bytes, 2)
            raw = handle.read()
            trimmed = raw.partition(b"\n")[2]
            tail = trimmed if trimmed else raw[-max_bytes:]
            handle.seek(0)
            handle.truncate(0)
            handle.write(tail)
    return True


def record_crash(
    exc_type: type[BaseException],
    tb,
    *,
    version: str,
    thread_name: str | None = None,
    log_path: Path | None = None,
    max_bytes: int = MAX_CRASH_LOG,
) -> Path | None:
    """写入单条脱敏崩溃记录；写入失败静默放弃，避免二次崩溃。"""
    try:
        target = log_path if log_path is not None else _default_log_path()
        record = format_crash(exc_type, tb, version=version, thread_name=thread_name)
        payload = record.encode("utf-8", errors="replace")
        with _WRITE_LOCK:
            return target if _append_bounded(target, payload, max_bytes=max_bytes) else None
    except Exception:
        return None


def install_crash_logger(version: str, *, log_path: Path | None = None):
    """注册主线程与子线程未捕获异常兜底钩子（幂等），并继续链式调用原有钩子。"""
    global _INSTALLED_SYS, _INSTALLED_THREAD
    prev_sys = sys.excepthook
    prev_thread = threading.excepthook
    if prev_sys is _INSTALLED_SYS and prev_thread is _INSTALLED_THREAD:
        return prev_sys, prev_thread

    def _sys_hook(exc_type, exc_value, tb):
        if not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            record_crash(exc_type, tb, version=version, log_path=log_path)
        prev_sys(exc_type, exc_value, tb)

    def _thread_hook(args):
        if args.exc_type and not issubclass(args.exc_type, (KeyboardInterrupt, SystemExit)):
            name = args.thread.name if args.thread is not None else "Thread"
            record_crash(args.exc_type, args.exc_traceback, version=version, thread_name=name, log_path=log_path)
        prev_thread(args)

    _INSTALLED_SYS = _sys_hook
    _INSTALLED_THREAD = _thread_hook
    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
    return prev_sys, prev_thread
