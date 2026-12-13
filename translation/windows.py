"""仅由 Windows host 和管道客户端加载的 Win32 边界。"""

import _winapi
from contextlib import contextmanager
import ctypes as c
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPWSTR, WORD
import msvcrt
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic

from .package import TranslationCancelled, TranslationError

_ptr = c.c_void_p
_size = c.c_size_t
_kernel = c.WinDLL("kernel32", use_last_error=True)
_advapi = c.WinDLL("advapi32", use_last_error=True)
_iphlpapi = c.WinDLL("iphlpapi", use_last_error=True)


def _api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


_local_free = _api(_kernel, "LocalFree", HANDLE, HANDLE)
_generate_ctrl = _api(_kernel, "GenerateConsoleCtrlEvent", BOOL, DWORD, DWORD)
_attach_console = _api(_kernel, "AttachConsole", BOOL, DWORD)
_free_console = _api(_kernel, "FreeConsole", BOOL)
_console_cp = _api(_kernel, "GetConsoleCP", c.c_uint)
_delete_attrs = _api(_kernel, "DeleteProcThreadAttributeList", None, _ptr)
_tcp_table = _api(_iphlpapi, "GetExtendedTcpTable", DWORD, _ptr, _ptr, BOOL, DWORD, DWORD, DWORD)


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())
    return ok


class _Security(c.Structure):
    _fields_ = [("length", DWORD), ("descriptor", _ptr), ("inherit", BOOL)]


def logon_sid(process=-1):
    token = HANDLE()
    open_token = _api(_advapi, "OpenProcessToken", BOOL, HANDLE, DWORD, _ptr)
    _check(open_token(process, 8, c.byref(token)))
    try:
        # TokenLogonSid 返回只有一个 SID_AND_ATTRIBUTES 的 TOKEN_GROUPS。
        class Groups(c.Structure):
            _fields_ = [("count", DWORD), ("sid", _ptr), ("attributes", DWORD)]

        info = _api(_advapi, "GetTokenInformation", BOOL, HANDLE, DWORD, _ptr, DWORD, _ptr)
        size = DWORD()
        info(token, 28, None, 0, c.byref(size))
        buffer = c.create_string_buffer(size.value)
        _check(info(token, 28, buffer, size, c.byref(size)))
        group = Groups.from_buffer(buffer)
        if group.count != 1:
            raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from ValueError("无法确定 Windows 登录会话。")
        value = LPWSTR()
        convert = _api(_advapi, "ConvertSidToStringSidW", BOOL, _ptr, _ptr)
        _check(convert(group.sid, c.byref(value)))
        try:
            return value.value
        finally:
            _local_free(value)
    finally:
        _winapi.CloseHandle(token.value)


@contextmanager
def private_access():
    descriptor = _ptr()
    convert = _api(_advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                   BOOL, LPCWSTR, DWORD, _ptr, _ptr)
    _check(convert(f"D:P(A;;GA;;;{logon_sid()})", 1, c.byref(descriptor), None))
    try:
        yield _Security(c.sizeof(_Security), descriptor, False)
    finally:
        _local_free(descriptor)


def write_secret(path, key):
    create = _api(_kernel, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD, _ptr, DWORD, DWORD, HANDLE)
    with private_access() as access:
        handle = create(str(path), 0x40000000, 0, c.byref(access), 1, 0x100, None)
        _check(handle != _ptr(-1).value)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(fd, "w") as stream:
        stream.write(key)


class _Limits(c.Structure):
    _fields_ = [
        ("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", DWORD),
        ("min_ws", _size), ("max_ws", _size), ("active", DWORD), ("affinity", _size),
        ("priority", DWORD), ("scheduling", DWORD), ("io", c.c_uint64 * 6),
        ("memory", _size * 4),
    ]


class _Startup(c.Structure):
    _fields_ = [
        ("cb", DWORD), ("reserved", _ptr), ("desktop", _ptr), ("title", _ptr),
        ("geometry", DWORD * 7), ("flags", DWORD), ("show", WORD), ("size", WORD),
        ("reserved2", _ptr), ("stdio", HANDLE * 3), ("attributes", _ptr),
    ]


class _Process(c.Structure):
    _fields_ = [("handle", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]

    returncode = None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        if _winapi.WaitForSingleObject(self.handle, 0) == 0:
            self.returncode = _winapi.GetExitCodeProcess(self.handle)
            return self.returncode

    def terminate(self):
        if self.poll() is not None:
            return
        # 只向本次创建的独立进程组发送 CTRL_BREAK，不能广播到其他程序。
        if not _generate_ctrl(1, self.pid) and _attach_console(self.pid):
            try:
                _generate_ctrl(1, self.pid)
            finally:
                _free_console()

    def wait(self, timeout=None):
        ms = 0xffffffff if timeout is None else int(timeout * 1000)
        if _winapi.WaitForSingleObject(self.handle, ms) == 258:
            raise subprocess.TimeoutExpired("llama-server", timeout)
        self.poll()

    def kill(self):
        if self.poll() is None:
            _winapi.TerminateProcess(self.handle, 1)


def launch(command, directory, resources):
    # 创建时原子加入 Job，避免 Popen 后 Assign 之前 host 崩溃留下未受管进程。
    job = _check(_api(_kernel, "CreateJobObjectW", HANDLE, _ptr, LPCWSTR)(None, None))
    resources.callback(_winapi.CloseHandle, job)
    limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configure = _api(_kernel, "SetInformationJobObject", BOOL, HANDLE, DWORD, _ptr, DWORD)
    _check(configure(job, 9, c.byref(limits), c.sizeof(limits)))

    init = _api(_kernel, "InitializeProcThreadAttributeList", BOOL, _ptr, DWORD, DWORD, _ptr)
    size = _size()
    init(None, 1, 0, c.byref(size))
    attrs = c.create_string_buffer(size.value)
    _check(init(attrs, 1, 0, c.byref(size)))
    try:
        update = _api(_kernel, "UpdateProcThreadAttribute", BOOL,
                      _ptr, DWORD, _size, _ptr, _size, _ptr, _ptr)
        jobs = (HANDLE * 1)(job)
        _check(update(attrs, 0, 0x2000D, jobs, c.sizeof(jobs), None, None))
        startup = _Startup(cb=c.sizeof(_Startup), flags=1, attributes=c.addressof(attrs))
        proc = _Process()
        # 不继承 LLAMA/GGML 覆盖、代理和开发机 PATH。受信运行时与模型同目录。
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "WINDIR") if k in os.environ}
        env["PATH"] = str(directory) + ";" + os.path.join(env["SystemRoot"], "System32")
        block = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items())))
        create = _api(_kernel, "CreateProcessW", BOOL, LPCWSTR, LPWSTR, _ptr, _ptr, BOOL,
                      DWORD, _ptr, LPCWSTR, _ptr, _ptr)
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.BELOW_NORMAL_PRIORITY_CLASS
                 | 0x80000 | 0x400)  # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
        if not _console_cp():
            flags |= subprocess.CREATE_NO_WINDOW
        line = c.create_unicode_buffer(subprocess.list2cmdline(command))
        _check(create(command[0], line, None, None, False, flags, block, str(directory),
                      c.byref(startup), c.byref(proc)))
        _winapi.CloseHandle(proc.thread)
        resources.callback(_winapi.CloseHandle, proc.handle)
        return proc
    finally:
        _delete_attrs(attrs)


def check_peer(sock, pid):
    # 校验已建立连接的反向四元组，避免端口释放至 bind 间被其他进程抢占。
    size = DWORD()
    buffer = None
    while True:
        error = _tcp_table(buffer, c.byref(size), False, socket.AF_INET, 5, 0)
        if error != 122:
            break
        buffer = c.create_string_buffer(size.value)
    if error:
        raise c.WinError(error)
    local = socket.htons(sock.getpeername()[1])
    remote = socket.htons(sock.getsockname()[1])
    loopback = int.from_bytes(socket.inet_aton("127.0.0.1"), "little")
    count = DWORD.from_buffer(buffer).value
    for row in ((DWORD * 6) * count).from_buffer(buffer, 4):
        # MIB_TCPROW_OWNER_PID 的端口只有低 16 位有效，按网络字节序比较。
        if (row[0], row[1], row[2] & 0xFFFF, row[3], row[4] & 0xFFFF, row[5]) == (
                5, loopback, local, loopback, remote, pid):
            return
    raise TranslationError("离线翻译服务连接中断，请重试。") from ValueError("本机翻译连接不属于受监护进程。")


def _check_cancel(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消翻译。")


@contextmanager
def startup_lock(name, cancel=None):
    _check_cancel(cancel)
    create = _api(_kernel, "CreateMutexW", HANDLE, _ptr, BOOL, LPCWSTR)
    with private_access() as access:
        mutex = _check(create(c.byref(access), False, "Local\\" + name))
    try:
        end = monotonic() + 10
        while True:
            _check_cancel(cancel)
            remaining = end - monotonic()
            if remaining <= 0:
                raise TranslationError("离线翻译服务启动超时，请重启程序后重试。") from ValueError("等待共享翻译服务启动超时。")
            if _winapi.WaitForSingleObject(mutex, min(50, int(remaining * 1000))) in (0, 128):
                break
        try:
            _check_cancel(cancel)
            yield
        finally:
            _check(_api(_kernel, "ReleaseMutex", BOOL, HANDLE)(mutex))
    finally:
        _winapi.CloseHandle(mutex)


def process_alive(pid):
    try:
        process = _winapi.OpenProcess(0x100000 | 0x1000, False, pid)
    except OSError as exc:
        if exc.winerror == 87:  # ERROR_INVALID_PARAMETER，进程已不存在。
            return False
        raise
    try:
        return _winapi.WaitForSingleObject(process, 0) == 258
    finally:
        _winapi.CloseHandle(process)


def _check_pipe(pipe, server):
    name = "GetNamedPipeServerProcessId" if server else "GetNamedPipeClientProcessId"
    pid = DWORD()
    _check(_api(_kernel, name, BOOL, HANDLE, _ptr)(pipe.fileno(), c.byref(pid)))
    process = _winapi.OpenProcess(0x1000, False, pid.value)
    try:
        length = DWORD(32768)
        image = c.create_unicode_buffer(length.value)
        query = _api(_kernel, "QueryFullProcessImageNameW", BOOL, HANDLE, DWORD, LPWSTR, _ptr)
        _check(query(process, 0, image, c.byref(length)))
        exe = Path(sys.executable).resolve()
        if getattr(sys, "frozen", False):
            allowed = {exe.with_name("GridStruct-V2.exe")}
            if not server:
                allowed.add(exe.with_name("GridStruct-V2 识别文档.exe"))
        else:
            allowed = {exe, Path(sys._base_executable).resolve()}
        if Path(image.value).resolve() not in allowed or logon_sid(process) != logon_sid():
            raise TranslationError("离线翻译服务连接中断，请重试。") from ValueError("翻译管道对端身份不符。")
    finally:
        _winapi.CloseHandle(process)


def connect(name, cancel=None):
    from multiprocessing.connection import PipeConnection
    path = "\\\\.\\pipe\\" + name
    deadline = monotonic() + 3
    while True:
        _check_cancel(cancel)
        try:
            handle = _winapi.CreateFile(
                path, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                0, 0, _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED | 0x110000, 0)
            break
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.winerror != _winapi.ERROR_PIPE_BUSY:
                raise
        _check_cancel(cancel)
        if monotonic() >= deadline:
            raise TranslationError("离线翻译服务正忙，请稍后重试。")
        try:
            _winapi.WaitNamedPipe(path, 50)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.winerror != _winapi.ERROR_SEM_TIMEOUT:
                raise
    pipe = PipeConnection(handle)
    try:
        _winapi.SetNamedPipeHandleState(handle, _winapi.PIPE_READMODE_MESSAGE, None, None)
        _check_pipe(pipe, server=True)
        _check_cancel(cancel)
    except (OSError, TranslationError):
        pipe.close()
        raise
    return pipe


def accept_clients(name, finished):
    from multiprocessing.connection import PipeConnection
    # 默认 PipeListener 没有限制登录 SID，也不拒绝远端连接。
    create = _api(_kernel, "CreateNamedPipeW", HANDLE, LPCWSTR, DWORD, DWORD, DWORD,
                  DWORD, DWORD, DWORD, _ptr)
    flags = _winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED
    mode = _winapi.PIPE_TYPE_MESSAGE | _winapi.PIPE_READMODE_MESSAGE | 8  # REJECT_REMOTE_CLIENTS

    def listener(first=0):
        handle = create("\\\\.\\pipe\\" + name, flags | first, mode, 255, 65536, 65536,
                        0, c.byref(access))
        _check(handle != _ptr(-1).value)
        return PipeConnection(handle)

    with private_access() as access:
        standby = listener(_winapi.FILE_FLAG_FIRST_PIPE_INSTANCE)
        try:
            while not finished():
                # 和 PipeListener 一样，等待当前连接前就备好下一实例。
                pipe, standby = standby, listener()
                try:
                    pending = _winapi.ConnectNamedPipe(pipe.fileno(), overlapped=True)
                    while _winapi.WaitForSingleObject(pending.event, 100) == 258:
                        if finished():
                            pending.cancel()
                            break  # 若接入先于取消完成，仍须服务该客户端。
                    _, error = pending.GetOverlappedResult(True)
                    if error:
                        raise c.WinError(error)
                    _check_pipe(pipe, server=False)
                except (OSError, TranslationError):
                    pipe.close()
                    continue  # 对端已退出或身份不符，拒绝这条连接。
                yield pipe
        finally:
            standby.close()


def reset_dll_directory():
    _check(_api(_kernel, "SetDllDirectoryW", BOOL, LPCWSTR)(None))


# FILE_FLAG_OPEN_REPARSE_POINT 禁止跟随末级链接。写入期间不共享删除权，
# 目录与文件不能被改名调包；改名、删除直接作用于原句柄。
class _FileInfo(c.Structure):
    _fields_ = [
        ("attributes", DWORD), ("times", DWORD * 6), ("volume", DWORD),
        ("high", DWORD), ("low", DWORD), ("links", DWORD), ("index", DWORD * 2),
    ]


def cache_identity(handle, directory=False):
    info = _FileInfo()
    query = _api(_kernel, "GetFileInformationByHandle", BOOL, HANDLE, _ptr)
    _check(query(handle, c.byref(info)))
    if (info.attributes & 0x400 or bool(info.attributes & 0x10) != directory
            or not directory and info.links != 1):
        raise TranslationError("下载文件夹含有不支持的文件，请更换程序存放位置后重试。") from ValueError("下载缓存不能是链接、重解析点或特殊文件。")
    length = 0 if directory else (info.high << 32) | info.low
    return info.volume, tuple(info.index), length


def _cache_handle(path, access, share, create=False):
    create_file = _api(_kernel, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD, _ptr, DWORD, DWORD, HANDLE)
    handle = create_file(str(path), access, share, None, 1 if create else 3, 0x02200000, None)
    _check(handle != _ptr(-1).value)
    return handle


def cache_path_identity(path, directory=False):
    handle = _cache_handle(path, 0, 7)
    try:
        return cache_identity(handle, directory)
    finally:
        _winapi.CloseHandle(handle)


def pin_directory(path, stack):
    handle = _cache_handle(path, 0x80000000, 3)
    stack.callback(_winapi.CloseHandle, handle)
    return cache_identity(handle, directory=True)


def open_cache(path, writable, create):
    handle = _cache_handle(path, 0xC0010000 if writable else 0x80000000,
                           1 if writable else 7, create)
    try:
        return msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDWR if writable else os.O_RDONLY))
    except OSError:
        _winapi.CloseHandle(handle)
        raise


def change_cache(handle, destination=None):
    update = _api(_kernel, "SetFileInformationByHandle", BOOL, HANDLE, DWORD, _ptr, DWORD)
    if destination is None:
        delete = c.c_ubyte(1)
        _check(update(handle, 4, c.byref(delete), c.sizeof(delete)))  # FileDispositionInfo
        return
    name = str(destination).encode("utf-16-le")

    class Rename(c.Structure):
        _fields_ = [("replace", BOOL), ("root", HANDLE), ("length", DWORD),
                    ("name", c.c_char * (len(name) + 2))]

    info = Rename(length=len(name))
    c.memmove(c.addressof(info) + Rename.name.offset, name, len(name))
    _check(update(handle, 3, c.byref(info), c.sizeof(info)))  # FileRenameInfo
