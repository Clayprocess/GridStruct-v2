"""双入口共享协议。两个 EXE 各持一个 TranslationClient，退出时 shutdown。
主 EXE 在托盘单例之前处理 --translation-host，直接返回 run_host()。
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from multiprocessing import BufferTooShort, Pipe
from multiprocessing.connection import wait
import os
from pathlib import Path
import secrets
from struct import Struct
import subprocess
import sys
from threading import Condition, Event, Thread
from time import monotonic, sleep

from .package import PACKAGE_ID, TranslationCancelled, TranslationError, _Diagnostic, _plain
from .service import TranslationService, prompt_for

if os.name == "nt":
    from . import windows


def _root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _endpoint():
    if os.name != "nt":
        raise TranslationError("离线翻译需要 64 位 Windows 系统。")
    scope = f"v1|{windows.logon_sid()}|{os.path.normcase(_root())}|{PACKAGE_ID}"
    return "GridStruct-" + hashlib.sha256(scope.encode()).hexdigest()


def _host_command():
    if getattr(sys, "frozen", False):
        return [str(_root() / "GridStruct-V2.exe"), "--translation-host"]
    return [sys.executable, str(_root() / "main.py"), "--translation-host"]


def _send(pipe, request_id, kind, payload=""):
    pipe.send_bytes(json.dumps([request_id, kind, payload], ensure_ascii=False).encode())


def _receive(pipe):
    # 不在 IPC 边界反序列化 pickle。
    try:
        message = json.loads(pipe.recv_bytes(256 * 1024))
    except BufferTooShort as exc:
        raise TranslationError("离线翻译服务连接中断，请重试。") from exc
    if (not isinstance(message, list) or len(message) != 3
            or not isinstance(message[0], str) or not isinstance(message[1], str)):
        raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("翻译管道消息无效。")
    return message


def _handle(pipe, service, executor, wakeup_rx, wakeup_tx):
    # 原文和最终结果只在本次调用内持有，不能留到下次读管道。
    rid, kind, payload = _receive(pipe)
    if kind == "cancel":
        return  # 结果与取消交错，不能中断下一条。
    if kind == "release":
        service.release()
        _send(pipe, rid, "result")
        return
    cancel = Event()
    if kind == "warmup":
        result = executor.submit(service.warmup, cancel)
    elif kind == "translate" and isinstance(payload, list) and len(payload) == 3:
        result = executor.submit(
            service.translate, *payload, cancel,
            on_delta=lambda text: _send(pipe, rid, "delta", text),
            on_stage=lambda stage: _send(pipe, rid, "stage", stage),
        )
    else:
        raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("翻译请求无效。")
    # 工作线程完成后经单字节管道唤醒 wait()，兼顾 Windows NamedPipe 与 POSIX Pipe。
    result.add_done_callback(lambda _: wakeup_tx.send_bytes(b"1"))
    try:
        while True:
            ready = wait([pipe, wakeup_rx])
            if wakeup_rx in ready:
                wakeup_rx.recv_bytes()
                break
            incoming, action, _ = _receive(pipe)
            if incoming == rid and action == "cancel":
                cancel.set()
        text = result.result()
    except TranslationCancelled as exc:
        _send(pipe, rid, "cancelled", str(exc))
    except TranslationError as exc:
        exc.log_diagnostic("翻译服务请求失败")
        _send(pipe, rid, "error", str(exc))
    else:
        _send(pipe, rid, "result", text)
    finally:
        cancel.set()  # 客户端断开时只中断自己的请求。


def _serve(pipe, service):
    wakeup_rx, wakeup_tx = Pipe(duplex=False)
    # executor 先于唤醒管道退出，保证在途回调写出后才关闭句柄。
    with pipe, wakeup_rx, wakeup_tx, ThreadPoolExecutor(1) as executor:
        try:
            _send(pipe, "", "hello", _endpoint())
            while True:
                _handle(pipe, service, executor, wakeup_rx, wakeup_tx)
        except TranslationError as exc:
            exc.log_diagnostic("翻译管道已关闭")
        except (EOFError, OSError, ValueError):
            return  # 对端退出或协议错误，关闭这条连接。


def run_host():
    """不探测安装；没有客户端接入时最多等待十秒，最后一个断开即回收。"""
    name = _endpoint()
    if getattr(sys, "frozen", False):
        # 独立 host 不加载 Qt，移除 PyInstaller 给子进程继承的 DLL 目录。
        windows.reset_dll_directory()
    service = TranslationService(_root() / "user-data")
    clients = set()
    deadline = monotonic() + 10

    def finished():
        return (bool(clients) or monotonic() >= deadline) and not any(t.is_alive() for t in clients)

    try:
        for pipe in windows.accept_clients(name, finished):
            clients = {t for t in clients if t.is_alive()}
            thread = Thread(target=_serve, args=(pipe, service), daemon=True)
            clients.add(thread)
            thread.start()
    finally:
        service.shutdown()
    return 0


def _check_cancel(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消翻译。")


_STARTING = Struct("<Id")


def _alive(pid):
    if os.name == "nt":
        return windows.process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pending_start(path):
    if not os.path.lexists(path):
        return None
    if _plain(path) == _STARTING.size:
        with path.open("rb") as stream:
            pid, end = _STARTING.unpack(stream.read(_STARTING.size))
        if 0 < pid <= 0x7FFFFFFF and 0 < end - monotonic() <= 8 and _alive(pid):
            return pid, end
    path.unlink()
    return None


def _open_pipe(name, start, cancel=None):
    _check_cancel(cancel)
    pipe = windows.connect(name, cancel=cancel)
    if pipe is not None or not start:
        return pipe
    with windows.startup_lock(name, cancel=cancel):
        _check_cancel(cancel)
        pipe = windows.connect(name, cancel=cancel)
        if pipe is not None:
            return pipe
        # 只在启动锁内读写。首个客户端取消后，下一入口接管同一进程的等待。
        folder = _root() / "user-data"
        folder.mkdir(exist_ok=True)
        _plain(folder, directory=True)
        record = folder / f".{name}.starting"
        pending = _pending_start(record)
        if pending:
            pid, end = pending
        else:
            command = _host_command()
            _check_cancel(cancel)
            with record.open("xb") as stream:
                try:
                    child = subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW)
                except OSError as exc:
                    raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from exc
                Thread(target=child.wait, daemon=True).start()
                pid, end = child.pid, monotonic() + 8
                stream.write(_STARTING.pack(pid, end))
        while monotonic() < end:
            _check_cancel(cancel)
            pipe = windows.connect(name, cancel=cancel)
            if pipe is not None:
                record.unlink()
                return pipe
            if not _alive(pid):
                record.unlink()
                raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from ValueError("共享翻译服务启动失败。")
            sleep(0.05)
        record.unlink()
        raise TranslationError("离线翻译响应超时，请重试。") from ValueError("共享翻译服务启动超时。")


def _connect(*, start=True, cancel=None):
    _check_cancel(cancel)
    name = _endpoint()
    for attempt in range(2):
        pipe = None
        try:
            _check_cancel(cancel)
            pipe = _open_pipe(name, start, cancel=cancel)
            _check_cancel(cancel)
            if pipe is None:
                return None
            end = monotonic() + 3
            while True:
                _check_cancel(cancel)
                remaining = end - monotonic()
                if remaining <= 0:
                    raise TranslationError("离线翻译响应超时，请重试。") from ValueError("共享翻译服务握手超时。")
                if pipe.poll(min(.01, remaining)):
                    break
            _check_cancel(cancel)
            if _receive(pipe) != ["", "hello", name]:
                raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from ValueError("共享翻译服务版本不匹配。")
            return pipe
        except (EOFError, BrokenPipeError, ConnectionResetError):
            if pipe is not None:
                pipe.close()
            _check_cancel(cancel)
            if attempt:
                raise
            # 上一个 host 刚好随最后一个客户端退出。仅握手可重试，不能重发翻译。
            sleep(0.05)
        except (OSError, ValueError, TranslationError):
            if pipe is not None:
                pipe.close()
            raise


class TranslationClient:
    """在工作线程调用。shutdown 仅断开本客户端，release 显式回收共享模型。"""

    def __init__(self):
        self._pipe = None
        self._state = Condition()
        self._actions = set()
        self._stop = Event()

    def _close(self):
        if self._pipe:
            self._pipe.close()
            self._pipe = None

    @contextmanager
    def _session(self, action):
        with self._state:
            if action == "stop":
                self._stop.set()
                self._state.wait_for(lambda: not self._actions)
            elif action == "warmup" and (self._actions or self._stop.is_set()):
                yield False
                return
            elif action in self._actions or "stop" in self._actions or self._stop.is_set():
                raise TranslationError("翻译服务正忙，请稍后重试。")
            self._actions.add(action)
            self._stop.clear()
        try:
            yield True
        except (OSError, EOFError, ValueError) as exc:
            raise TranslationError("离线翻译服务连接中断，请重试。") from exc
        finally:
            with self._state:
                self._actions.remove(action)
                self._state.notify_all()

    def shutdown(self):
        with self._session("stop"):
            self._close()

    def release(self):
        with self._session("stop"):
            temporary = self._pipe is None
            if temporary and os.name == "nt":
                self._pipe = _connect(start=False)
            if self._pipe:
                rid = secrets.token_hex(16)
                try:
                    _send(self._pipe, rid, "release")
                    if not self._pipe.poll(5) or _receive(self._pipe) != [rid, "result", ""]:
                        raise TranslationError("无法确认是否已释放翻译内存，请重启程序后重试。")
                except (OSError, EOFError, ValueError, TranslationError):
                    self._close()
                    raise
                if temporary:
                    self._close()

    def translate(self, text, source, target, cancel=None, *, on_delta=None, on_stage=None):
        prompt_for(text, source, target)
        return self._request("translate", [text, source, target], cancel, on_delta, on_stage)

    def warmup(self, cancel=None):
        self._request("warmup", None, cancel)

    def _request(self, action, payload, cancel, on_delta=None, on_stage=None):
        def interrupted():
            return self._stop.is_set() or cancel is not None and cancel.is_set()

        with self._session(action) as reserved:
            if not reserved:
                return
            # 同一入口也让 host 仲裁前台名额。预热占着管道时另开一条，避免交错读写。
            with self._state:
                pipe, self._pipe = self._pipe, None
            complete = False
            try:
                if not pipe and not interrupted():
                    pipe = _connect(cancel=interrupted)
                if interrupted():
                    kind, value = "cancelled", ""
                else:
                    kind, value = self._exchange(pipe, action, payload, interrupted, on_delta, on_stage)
                complete = True
            finally:
                with self._state:
                    if complete and self._pipe is None:
                        self._pipe = pipe
                    elif pipe:
                        pipe.close()
        if kind == "cancelled" or cancel is not None and cancel.is_set():
            raise TranslationCancelled("已取消翻译。")
        if kind == "error":
            raise TranslationError(value)
        return value

    def _exchange(self, pipe, action, payload, interrupted, on_delta, on_stage):
        rid = secrets.token_hex(16)
        _send(pipe, rid, action, payload)
        cancelled = False
        deadline = monotonic() + 305
        while True:
            if not cancelled and interrupted():
                cancelled = True
                _send(pipe, rid, "cancel")
                deadline = monotonic() + 4
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TranslationError("离线翻译响应超时，请重试。") from ValueError("共享翻译服务响应超时。")
            if not pipe.poll(min(0.005, remaining)):
                continue
            incoming, kind, value = _receive(pipe)
            if incoming != rid:
                continue
            if kind in {"result", "cancelled", "error"}:
                return ("cancelled" if cancelled or interrupted() else kind), value
            callback = {"delta": on_delta, "stage": on_stage}.get(kind)
            if callback and not cancelled and not interrupted():
                callback(value)
