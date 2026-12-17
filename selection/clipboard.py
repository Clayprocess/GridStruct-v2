"""只在通过 UIA 检查后进入。复制和恢复在同一后台线程完成，不随取词子进程被杀掉。"""

import ctypes as C
from ctypes import wintypes as W
import os
import sys
from time import monotonic, sleep

from . import uia

CLIPBOARD_UNAVAILABLE = object()


class _Keyboard(C.Structure):
    _fields_ = [("key", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", C.c_size_t)]


class _Input(C.Structure):
    # INPUT 的联合体按 MOUSEINPUT 占位，比 KEYBDINPUT 多两个 DWORD。
    _fields_ = [("kind", W.DWORD), ("keyboard", _Keyboard), ("padding", W.DWORD * 2)]


class _LastInput(C.Structure):
    _fields_ = [("size", W.UINT), ("time", W.DWORD)]


if sys.platform == "win32":
    _user = C.WinDLL("user32", use_last_error=True)
    _user.OpenClipboard.argtypes = (W.HWND,)
    _user.CloseClipboard.argtypes = ()
    _user.EmptyClipboard.argtypes = ()
    _user.CountClipboardFormats.argtypes = ()
    _user.EnumClipboardFormats.argtypes = (W.UINT,)
    _user.EnumClipboardFormats.restype = W.UINT
    _user.GetClipboardFormatNameW.argtypes = (W.UINT, W.LPWSTR, C.c_int)
    _user.GetClipboardSequenceNumber.argtypes = ()
    _user.GetClipboardOwner.argtypes = ()
    _user.GetClipboardData.argtypes = (W.UINT,)
    _user.SetClipboardData.argtypes = (W.UINT, W.HANDLE)
    _user.GetClassNameW.argtypes = (W.HWND, W.LPWSTR, C.c_int)
    _user.GetAsyncKeyState.argtypes = (C.c_int,)
    _user.GetAsyncKeyState.restype = C.c_short
    _user.GetLastInputInfo.argtypes = (C.POINTER(_LastInput),)
    _user.SendInput.argtypes = (W.UINT, C.c_void_p, C.c_int)
    _user.SendInput.restype = W.UINT
    _user.GetClipboardSequenceNumber.restype = W.DWORD
    _user.GetClipboardData.restype = W.HANDLE
    _user.GetClipboardOwner.restype = W.HWND
    _user.SetClipboardData.restype = W.HANDLE
    _kernel = C.WinDLL("kernel32")
    _kernel.GetTickCount.argtypes = ()
    _kernel.GetTickCount.restype = W.DWORD
    _kernel.GlobalSize.argtypes = (W.HANDLE,)
    _kernel.GlobalLock.argtypes = (W.HANDLE,)
    _kernel.GlobalUnlock.argtypes = (W.HANDLE,)
    _kernel.GlobalFree.argtypes = (W.HANDLE,)
    _kernel.GlobalFree.restype = W.HANDLE
    _kernel.GlobalSize.restype = C.c_size_t
    _kernel.GlobalLock.restype = C.c_void_p
    _duplicate = C.WinDLL("ole32").OleDuplicateData
    _duplicate.argtypes = (W.HANDLE, W.WORD, W.UINT)
    _duplicate.restype = W.HANDLE


def _snapshot(saved):
    # 仅复制可独立恢复的全局内存格式。位图由 DIB 还原，不重放 OLE 进程内指针。
    count = _user.CountClipboardFormats()
    fmt = 0
    budget = 64 * 1024 * 1024
    content = False
    for _ in range(count):
        fmt = _user.EnumClipboardFormats(fmt)
        if not fmt:
            break
        payload = fmt != 16
        if fmt >= 0xc000:
            name = C.create_unicode_buffer(256)
            _user.GetClipboardFormatNameW(fmt, name, len(name))
            payload = name.value in ("HTML Format", "Rich Text Format", "PNG", "image/png", "text/html")
            if not payload and name.value not in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard",
                                                  "ExcludeClipboardContentFromMonitorProcessing"):
                continue
        elif fmt not in (1, 7, 8, 13, 15, 16, 17):  # 文本、DIB、Unicode、文件列表、区域、DIBV5
            continue
        original = W.HANDLE(_user.GetClipboardData(fmt))
        size = _kernel.GlobalSize(original) if original else 0
        if not size or size > budget:
            continue
        handle = _duplicate(original, fmt, 2)
        if not handle:
            continue
        budget -= size
        saved[fmt] = handle
        content |= payload
    # 只有区域或剪贴板策略标记时，写回会把实际内容清空。
    if not content:
        for handle in saved.values():
            _kernel.GlobalFree(W.HANDLE(handle))
        saved.clear()


def _send_copy():
    events = (_Input * 4)(*(_Input(1, _Keyboard(key, 0, flags, 0))
                           for key, flags in ((17, 0), (67, 0), (67, 2), (17, 2))))
    size = C.sizeof(_Input)
    sent = _user.SendInput(4, events, size)
    if 0 < sent < 4:
        # 部分写入时只补发缺失的抬键，不能让 Ctrl 保持按下。
        index = 2 if sent == 2 else 3
        _user.SendInput(4 - index, C.byref(events, size * index), size)
    return sent >= 2


def _last_input():
    info = _LastInput(C.sizeof(_LastInput))
    if _user.GetLastInputInfo(C.byref(info)):
        return info.time


def _read_text():
    handle = W.HANDLE(_user.GetClipboardData(13))
    if not handle:
        return None
    size = _kernel.GlobalSize(handle)
    data = _kernel.GlobalLock(handle)
    if not data:
        return None
    try:
        text = C.string_at(data, min(size, 12128)).decode("utf-16-le", "replace")
        return uia.normalize(text.partition("\0")[0], None)
    finally:
        _kernel.GlobalUnlock(handle)


class RecheckFailed(RuntimeError):
    """取词进程失联，需回收后再接收下一次请求。"""


class Recovery:
    """只持有尚未交给系统的格式。部分成功后重试只补缺项，不再清空。"""

    uncertain = False
    sequence = 0

    def __init__(self, target, window, saved):
        self.target = target
        self.window = window
        self.saved = saved
        self.owner = None
        self.renderer = None
        self.emptied = False
        self.changed = False

    def owns_copy(self, owner):
        if self.renderer:
            return uia.window_pid(owner) == self.renderer
        if not owner or uia.window_pid(owner) not in self.target.pids:
            return False
        if owner in (self.target.hwnd, self.target.focus):
            return True
        # OLE 由专用隐藏窗口持有剪贴板，同一进程的其他文档窗口仍不能代替目标。
        name = C.create_unicode_buffer(256)
        _user.GetClassNameW(owner, name, len(name))
        return name.value.casefold() in ("clipbrdwndclass", "clipboardownerwindowclass")

    def matches(self):
        owner = _user.GetClipboardOwner()
        if self.emptied:
            same = owner == self.window.value
        else:
            same = owner == self.owner and self.owns_copy(owner)
        sequence = _user.GetClipboardSequenceNumber()
        self.changed = not same or bool(sequence and self.sequence and sequence != self.sequence)
        return not self.changed and bool(sequence and self.sequence)

    def restore(self, *, confirmed=False):
        if (self.uncertain and not confirmed) or not self.matches():
            return False
        if not self.saved:
            return True
        if not self.emptied:
            if not _user.EmptyClipboard():
                return False
            self.emptied = True
        # 清空后已进入写事务，要尽力完成所有格式，避免仅写入部分内容。
        for fmt, handle in list(self.saved.items()):
            if _user.SetClipboardData(fmt, W.HANDLE(handle)):
                del self.saved[fmt]
        self.sequence = _user.GetClipboardSequenceNumber()
        return not self.saved

    def retry(self, *, confirmed=False):
        if not _user.OpenClipboard(self.window):
            return False
        try:
            if confirmed and not self.sequence:
                # 先重新取得序号，再请用户确认，不能用刚读到的值直接覆盖。
                self.sequence = _user.GetClipboardSequenceNumber()
                return False
            return self.restore(confirmed=confirmed)
        finally:
            _user.CloseClipboard()

    def release(self):
        for handle in self.saved.values():
            _kernel.GlobalFree(W.HANDLE(handle))
        self.saved.clear()


def _collect(recovery, before, cancelled, interrupted, input_pending):
    start = monotonic()
    # 发出复制后，取消只停止取词和展示。已发生的写入仍需核对并还原。
    while monotonic() - start < 2.5:
        sequence = _user.GetClipboardSequenceNumber()
        if sequence == before:
            sleep(.01)
            continue
        if not sequence or not _user.OpenClipboard(recovery.window):
            sleep(.01)
            continue
        if not recovery.sequence:
            try:
                recovery.owner = _user.GetClipboardOwner()
                recovery.sequence = _user.GetClipboardSequenceNumber()
                if recovery.sequence == before:
                    return None
                if recovery.owner and not recovery.owns_copy(recovery.owner):
                    recovery.renderer = uia.renderer_pid(recovery.target, recovery.owner)
                if not recovery.matches():
                    recovery.uncertain = True
                    return None if recovery.changed else recovery
                recovery.uncertain = interrupted()
                locked_at = _kernel.GetTickCount() if sys.platform == "win32" else _last_input()
            finally:
                _user.CloseClipboard()
            # 目标程序可能忽略模拟复制，此时唯一一次写入也可能来自用户。
            if not recovery.uncertain:
                recovery.uncertain = input_pending(locked_at)
            # 再开锁核对同一所有者和序号，不能跨过后续写入认领内容。
            sleep(.02)
            continue
        try:
            if not recovery.matches():
                return None if recovery.changed else recovery
            # 首锁后普通点击只取消展示。真正的新复制由锁内序号核验拦截。
            if recovery.uncertain or (not cancelled() and interrupted()):
                recovery.uncertain = True
                return recovery
            result = None
            if not cancelled() and monotonic() - start < .85:
                if recovery.renderer and uia.foreground() != recovery.target.hwnd:
                    recovery.uncertain = True
                    return recovery
                try:
                    result = _read_text()
                except OSError:
                    result = None
                # 持锁读取可触发 OLE 窗口延迟渲染。只认同一隐藏所有者，绝不跨开锁更新序号。
                if not recovery.renderer and recovery.owner not in (recovery.target.hwnd, recovery.target.focus):
                    recovery.sequence = _user.GetClipboardSequenceNumber()
                if not cancelled() and interrupted():
                    recovery.uncertain = True
                    return recovery
            if recovery.renderer and not result:
                recovery.uncertain = True
                return recovery
            if recovery.restore():
                return None if cancelled() else result
        finally:
            _user.CloseClipboard()
        for delay in (.04, .12, .32):
            if recovery.changed:
                break
            sleep(delay)
            if recovery.retry():
                return None if cancelled() else result
        if recovery.emptied or not recovery.changed:
            return recovery
        return None
    # 从未拿到锁时无法确认哪次写入属于本次复制，保留备份供用户选择，退出时不强写。
    if not recovery.sequence:
        recovery.owner = _user.GetClipboardOwner()
        recovery.sequence = _user.GetClipboardSequenceNumber()
        recovery.uncertain = True
    if recovery.sequence != before:
        recovery.matches()
        if not recovery.changed:
            return recovery


def _keys_held():
    return any(_user.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 67, 91, 92))


def copy_selection(target, hwnd, cancelled, recheck, user_input=lambda locked_at=None: False):
    saved = {}
    window = W.HWND(hwnd)
    pending = None
    recovery = None
    try:
        deadline = monotonic() + .6
        # 快捷键触发时先等用户松开修饰键，不主动抬起用户按住的键。
        while _keys_held():
            if cancelled() or monotonic() >= deadline or uia.foreground() != target.hwnd:
                return None
            sleep(.01)
        deadline = monotonic() + .8
        if os.getpid() in target.pids or not all(uia._allowed(p, copying=True) for p in target.pids):
            return None
        if cancelled():
            return None
        if not _user.OpenClipboard(window):
            return CLIPBOARD_UNAVAILABLE
        try:
            _snapshot(saved)
            # 持锁读取延迟渲染格式可能更新序号，解锁之后的变化仍须拦截。
            before = _user.GetClipboardSequenceNumber()
            if not before:
                return None
        finally:
            _user.CloseClipboard()
        if (cancelled() or monotonic() >= deadline or not recheck(target) or monotonic() >= deadline
                or uia.window_pid(target.hwnd) not in target.pids
                or uia.window_pid(target.focus) not in target.pids
                or uia.focused_window(target.hwnd) != target.focus
                or _keys_held() or before != _user.GetClipboardSequenceNumber()
                or cancelled() or uia.foreground() != target.hwnd):
            return None
        prior = _last_input()
        sent_at = _kernel.GetTickCount() if sys.platform == "win32" else prior
        if prior is not None and not user_input() and _send_copy():
            stamp = _last_input()
            recovery = Recovery(target, window, saved)

            def interrupted():
                nonlocal stamp
                current = _last_input()
                if user_input() or stamp is None or current is None:
                    return True
                # 系统可能晚一拍才报告注入事件。只允许旧值过渡一次，且限于发送时的一个时钟刻度。
                if stamp == prior:
                    stamp = current
                return current != stamp or (stamp != prior and ((stamp - sent_at) & 0xffffffff) > 16)

            pending = _collect(recovery, before, cancelled, interrupted, user_input)
            if isinstance(pending, Recovery) and not saved:
                return None
            return pending
    except OSError:
        if recovery and recovery.sequence and saved:
            pending = recovery
        return pending
    finally:
        if not isinstance(pending, Recovery):
            for handle in saved.values():
                _kernel.GlobalFree(W.HANDLE(handle))
