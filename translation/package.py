"""独立离线包。仅在应用请求默认目录时加载设置，离线构包与校验无需 Qt。"""

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import stat
from zipfile import BadZipFile, ZIP_STORED, ZipFile

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _kernel32.UnlockFileEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Overlapped),
    ]
    _LOCKFILE_FAIL_IMMEDIATELY = 1
    _LOCKFILE_EXCLUSIVE_LOCK = 2
    _ERROR_LOCK_VIOLATION = 33
else:
    import fcntl

SCHEMA = 2
PACKAGE_ID = "hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v2"
PLATFORM = "win32-x86_64"
ABI = "llama.cpp-b12927-cpu-x64"
RUNTIME_FILES = frozenset({
    "llama-server.exe", "llama-server-impl.dll", "llama-common.dll", "llama.dll", "mtmd.dll",
    "ggml.dll", "ggml-base.dll", "libomp.dll", "LICENSE-LLVM-OpenMP",
    *(f"ggml-cpu-{cpu}.dll" for cpu in (
        "alderlake", "cannonlake", "cascadelake", "cooperlake", "haswell", "icelake",
        "ivybridge", "piledriver", "sandybridge", "sapphirerapids", "skylakex", "sse42",
        "x64", "zen4",
    )),
})
_FILES = RUNTIME_FILES | {"model.gguf", "LICENSE-MODEL.txt", "LICENSE-RUNTIME.txt", "SOURCES.json"}
_MEMBERS = _FILES | {"package.json"}

# 由固定 revision 的上游资产离线构建，升级时随主程序一并审核。
ARCHIVE_BYTES = 1_000_641_363
ARCHIVE_SHA256 = "9649ecc30c54a7ea632768cb051ba87c25d2142d7584554225113918693a00d8"
MANIFEST_SHA256 = "0a444c32d7c941a5a663c0c2a78a0a92741f3b8a6bd4aa441286ca4a30a36606"


_DAMAGED_PACKAGE = "安装包不完整或已损坏，请重新下载官方离线翻译包。"


class _Diagnostic(ValueError):
    """只允许固定诊断文字，不含请求、响应、凭据或文件路径。"""


class TranslationError(RuntimeError):
    def log_diagnostic(self, stage):
        # 表格任务会在外层补上格号。管道和任务信号都只传用户提示，原因须在本地记录。
        error = self
        while isinstance(error.__cause__, TranslationError):
            error = error.__cause__
        if isinstance(error, TranslationCancelled):
            return
        cause = error.__cause__
        if isinstance(cause, _Diagnostic):
            logging.warning("%s：%s", stage, str(cause))
        else:
            # 普通异常可能带有完整管道内容，只取错误类型和程序中的抛出位置。
            trace = error.__traceback__ or self.__traceback__
            while trace.tb_next:
                trace = trace.tb_next
            logging.warning("%s：%s (%s:%d)", stage, type(cause or error).__name__,
                            trace.tb_frame.f_code.co_name, trace.tb_lineno)


class TranslationCancelled(TranslationError):
    pass


class _Damaged(TranslationError):
    """可用同版本完整包修复；链接、未知文件和读写失败不能自动覆盖。"""


@dataclass(frozen=True)
class RuntimeMetadata:
    model: Path
    executable: Path
    # 仅适用于此固定权重，修正其把 $ 标为 EOS 的问题。
    eos_token_id: int = 120020
    chat_template: str = (
        "{% if messages[0]['role'] == 'system' %}{% set loop_messages = messages[1:] %}"
        "{% set system_message = messages[0]['content'] %}"
        "<｜hy_begin▁of▁sentence｜>{{ system_message }}<｜hy_place▁holder▁no▁3｜>"
        "{% else %}{% set loop_messages = messages %}<｜hy_begin▁of▁sentence｜>{% endif %}"
        "{% for message in loop_messages %}{% if message['role'] == 'user' %}"
        "<｜hy_User｜>{{ message['content'] }}{% elif message['role'] == 'assistant' %}"
        "<｜hy_Assistant｜>{{ message['content'] }}<｜hy_place▁holder▁no▁2｜>{% endif %}"
        "{% endfor %}{% if add_generation_prompt %}<｜hy_Assistant｜>"
        "{% else %}<｜hy_place▁holder▁no▁8｜>{% endif %}"
    )


def _check(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消安装或检查离线翻译包。")


def _hash(stream, cancel):
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        _check(cancel)
        digest.update(chunk)
    return digest.hexdigest()


def _manifest(data):
    if hashlib.sha256(data).hexdigest() != MANIFEST_SHA256:
        raise _Damaged(_DAMAGED_PACKAGE) from ValueError("扩展包清单摘要不符。")
    manifest = json.loads(data)
    if (manifest["schema"] != SCHEMA or manifest["package_id"] != PACKAGE_ID
            or manifest["platform"] != PLATFORM or manifest["abi"] != ABI
            or set(manifest["files"]) != _FILES):
        raise TranslationError("翻译包版本不匹配，请下载适用于当前版本的离线翻译包。") from ValueError("扩展包版本、平台或文件清单不匹配。")
    return manifest["files"]


def _validate(archive):
    entries = archive.infolist()
    # 只接受固定 ASCII 单层原名；不做路径转换，拒绝别名、NUL、盘符、ADS 和重名。
    if len(entries) != len(_MEMBERS) or {e.orig_filename for e in entries} != _MEMBERS:
        raise TranslationError(_DAMAGED_PACKAGE) from ValueError("扩展包文件缺失、重复或包含未授权路径。")
    for entry in entries:
        if (entry.flag_bits or entry.compress_type != ZIP_STORED
                or entry.external_attr != 0o100600 << 16
                or entry.file_size != entry.compress_size):
            raise TranslationError("安装包格式不受支持，请重新下载官方离线翻译包。") from ValueError("不接受链接、重解析点、加密或非标准条目。")
    if (archive.getinfo("package.json").file_size > 16384
            or sum(e.file_size for e in entries) > ARCHIVE_BYTES):
        raise TranslationError(_DAMAGED_PACKAGE) from ValueError("扩展包展开大小超限。")
    files = _manifest(archive.read("package.json"))
    for name, record in files.items():
        if archive.getinfo(name).file_size != record["bytes"]:
            raise TranslationError(_DAMAGED_PACKAGE) from ValueError(f"扩展包文件大小不符：{name}")


def _plain(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink != 1)):
        raise TranslationError("安装文件夹含有不支持的文件或快捷方式，请移至普通文件夹后重试。") from ValueError(f"受管路径不能是链接、重解析点或特殊文件：{path}")
    return info.st_size


def _contents(directory):
    _plain(directory, directory=True)
    sizes = {p.name: _plain(p) for p in directory.iterdir()}
    if sizes.keys() - _MEMBERS:
        raise TranslationError("安装文件夹内有其他文件，请先将它们移出后重试。") from ValueError(f"受管目录含未知文件，请先移出后再试：{directory}")
    return sizes


def _verify(directory, cancel):
    sizes = _contents(directory)
    if sizes.keys() != _MEMBERS or sizes["package.json"] > 16384:
        raise _Damaged(_DAMAGED_PACKAGE) from ValueError("离线包文件缺失或清单过大，请重新导入。")
    files = _manifest((directory / "package.json").read_bytes())
    for name, record in files.items():
        with (directory / name).open("rb") as stream:
            if sizes[name] != record["bytes"] or _hash(stream, cancel) != record["sha256"]:
                raise _Damaged(_DAMAGED_PACKAGE) from ValueError(f"离线包文件已损坏：{name}")
    return RuntimeMetadata(directory / "model.gguf", directory / "llama-server.exe")


def _healthy(directory, cancel):
    try:
        _verify(directory, cancel)
    except _Damaged:
        return False
    return True


def _remove(directory):
    for name in _contents(directory):
        (directory / name).unlink()
    directory.rmdir()


def _recover(dest, stage, backup, cancel):
    if os.path.lexists(stage):
        _remove(stage)
    if os.path.lexists(dest):
        _plain(dest, directory=True)
    # 备份存在而正式目录缺失，说明上次在两次改名之间被中断。
    if os.path.lexists(backup):
        _plain(backup, directory=True)
        if not os.path.lexists(dest):
            backup.rename(dest)
        elif _healthy(dest, cancel):
            _remove(backup)
        else:
            # 新目录不完整，退回改名前的状态，保留再次修复的入口。
            dest.rename(stage)
            backup.rename(dest)
            _remove(stage)


def _root(data_dir):
    if data_dir is None:
        from settings import data_directory
        data_dir = data_directory(create=False)
    return Path(os.path.abspath(data_dir)) / "translation"


@contextmanager
def _file_lock(stream, *, exclusive):
    busy = "离线翻译包正在安装或使用，请先停止翻译再试。"
    if os.name == "nt":
        handle = msvcrt.get_osfhandle(stream.fileno())
        offset = _Overlapped()
        flags = _LOCKFILE_FAIL_IMMEDIATELY
        if exclusive:
            flags |= _LOCKFILE_EXCLUSIVE_LOCK
        if not _kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(offset)):
            error = ctypes.get_last_error()
            if error == _ERROR_LOCK_VIOLATION:
                raise TranslationError(busy)
            raise ctypes.WinError(error)
        try:
            yield
        finally:
            if not _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(offset)):
                raise TranslationError("无法结束翻译包操作，请重启程序后重试。") from ctypes.WinError(ctypes.get_last_error())
    else:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(stream, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise TranslationError(busy) from exc
        try:
            yield
        finally:
            try:
                fcntl.flock(stream, fcntl.LOCK_UN)
            except OSError as exc:
                raise TranslationError("无法结束翻译包操作，请重启程序后重试。") from exc


def _operation_error(exc):
    return TranslationError("无法访问离线翻译包，请关闭占用文件的程序或将应用移至可写文件夹后重试。")


@contextmanager
def _locked(data_dir, *, exclusive, source=None, cancel=None):
    with ExitStack() as files, ExitStack() as lease:
        try:
            root = _root(data_dir)
            dest = root / PACKAGE_ID
            stage = root / f".{PACKAGE_ID}.stage"
            backup = root / f".{PACKAGE_ID}.backup"
            lock = root / ".install.lock"
            root.parent.mkdir(parents=True, exist_ok=True)
            _plain(root.parent, directory=True)
            root.mkdir(mode=0o700, exist_ok=True)
            _plain(root, directory=True)
            if source is not None:
                original = source.resolve()
                if any(original.is_relative_to(p.resolve()) for p in (dest, stage, backup)):
                    raise TranslationError("请将原 ZIP 移出翻译包安装文件夹后再导入。") from ValueError("请将原 ZIP 移出受管版本或暂存目录后再导入。")
            if os.path.lexists(lock):
                _plain(lock)
            # 锁文件保留，避免删除再创建引起双锁。
            stream = files.enter_context(lock.open("a+b"))
            lease.enter_context(_file_lock(stream, exclusive=exclusive))
            if exclusive:
                _recover(dest, stage, backup, cancel)
            else:
                # 切换锁的间隙允许其他写者进入，重新取得共享锁后必须复查。
                while os.path.lexists(stage) or os.path.lexists(backup):
                    lease.close()
                    with _file_lock(stream, exclusive=True):
                        _recover(dest, stage, backup, cancel)
                    lease.enter_context(_file_lock(stream, exclusive=False))
        except OSError as exc:
            raise _operation_error(exc) from exc
        yield dest, stage, backup


def is_installed(data_dir=None):
    """仅表示发现安装目录，启动服务仍需完整校验。"""
    root = _root(data_dir)
    try:
        for directory in (root.parent, root, root / PACKAGE_ID):
            _plain(directory, directory=True)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return False
    return True


@contextmanager
def use_install(data_dir=None, cancel=None):
    """服务持有此上下文直至子进程退出。同一驻留期只在进入时校验一次。"""
    with _locked(data_dir, exclusive=False, cancel=cancel) as (dest, _, _):
        try:
            if not os.path.lexists(dest):
                raise TranslationError("尚未安装离线翻译包，请前往设置下载或导入本地 ZIP。")
            metadata = _verify(dest, cancel)
        except OSError as exc:
            raise _operation_error(exc) from exc
        yield metadata


def verify_install(data_dir=None, cancel=None):
    """独立诊断，返回时已释放占用。"""
    with use_install(data_dir, cancel) as metadata:
        return metadata


def _publish(stage, dest, backup):
    if dest.exists():
        dest.rename(backup)
    try:
        stage.rename(dest)
    except OSError:
        if backup.exists():
            backup.rename(dest)
        raise
    if backup.exists():
        try:
            _remove(backup)
        except OSError as exc:
            raise TranslationError("已安装新翻译包，旧备份将在下次使用时重新清理。") from exc


def _extract(stream, stage, cancel):
    try:
        with ZipFile(stream) as archive:
            _validate(archive)
            for name in sorted(_MEMBERS):
                with archive.open(name) as src, (stage / name).open("xb") as dst:
                    while chunk := src.read(1024 * 1024):
                        _check(cancel)
                        dst.write(chunk)
    except BadZipFile as exc:
        raise TranslationError(_DAMAGED_PACKAGE) from exc


def _open_zip(source):
    try:
        if not stat.S_ISREG(source.stat().st_mode):
            raise TranslationError("无法读取所选 ZIP，请检查文件和读取权限后重试。") from ValueError("无法读取选中的离线 ZIP，请选择普通文件。")
        return source.open("rb")
    except OSError as exc:
        raise TranslationError("无法读取所选 ZIP，请检查文件和读取权限后重试。") from exc


def install_package(source, data_dir=None, cancel=None, *, on_stage=None, _lease=None):
    """只读本地 ZIP。新装或修复返回 True，已完整安装返回 False。"""
    if _lease:
        # 下载持有已验证的文件与排他锁，不再按可替换的路径重开。
        archive, lease = nullcontext(source), nullcontext(_lease)
    else:
        source = Path(source)
        archive = _open_zip(source)
        lease = _locked(data_dir, exclusive=True, source=source, cancel=cancel)
    try:
        with archive as stream, lease as paths:
            dest, stage, backup = paths
            if on_stage:
                on_stage("正在检查安装包…")
            if (os.fstat(stream.fileno()).st_size != ARCHIVE_BYTES
                    or _hash(stream, cancel) != ARCHIVE_SHA256):
                raise TranslationError(_DAMAGED_PACKAGE) from _Diagnostic("离线 ZIP 大小或 SHA-256 不符，请重新获取。")
            if dest.exists() and _healthy(dest, cancel):
                return False
            if shutil.disk_usage(dest.parent).free < ARCHIVE_BYTES + 16 * 1024 * 1024:
                raise TranslationError("磁盘空间不足，请腾出约 1 GB 空间后重试。")
            stage.mkdir(mode=0o700)
            try:
                if on_stage:
                    on_stage("正在解压安装…")
                _extract(stream, stage, cancel)
                if on_stage:
                    on_stage("正在完成安装…")
                _verify(stage, cancel)
                _check(cancel)
                _publish(stage, dest, backup)
            finally:
                if stage.exists():
                    _remove(stage)
            return True
    except OSError as exc:
        raise _operation_error(exc) from exc


def uninstall_package(data_dir=None):
    try:
        with _locked(data_dir, exclusive=True) as (dest, stage, _):
            if dest.exists():
                _contents(dest)
                dest.rename(stage)
                _remove(stage)
    except OSError as exc:
        raise _operation_error(exc) from exc
