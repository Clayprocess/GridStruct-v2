"""只在通过 UIA 检查后进入。复制和恢复在同一后台线程完成，不随取词子进程被杀掉。"""

import ctypes as C
from ctypes import wintypes as W
import os
import sys
from time import monotonic, sleep

from . import uia


class _Keyboard(C.Structure):
    _fields_ = [("key", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", C.c_size_t)]


class _Input(C.Structure):
    # INPUT 的联合体按 MOUSEINPUT 占位，比 KEYBDINPUT 多两个 DWORD。
    _fields_ = [("kind", W.DWORD), ("keyboard", _Keyboard), ("padding", W.DWORD * 2)]


if sys.platform == "win32":
    _user = C.WinDLL("user32", use_last_error=True)
    _user.GetClipboardData.restype = W.HANDLE
    _user.GetClipboardOwner.restype = W.HWND
    _user.SetClipboardData.restype = W.HANDLE
    _kernel = C.WinDLL("kernel32")
    _kernel.GlobalSize.restype = C.c_size_t
    _kernel.GlobalLock.restype = C.c_void_p
    _duplicate = C.WinDLL("ole32").OleDuplicateData
    _duplicate.restype = W.HANDLE


def _snapshot(saved):
    # 仅复制可独立恢复的全局内存格式。位图由 DIB 还原，不重放 OLE 进程内指针。
    C.set_last_error(0)
    count = _user.CountClipboardFormats()
    if not count and C.get_last_error():
        return False
    fmt = 0
    budget = 64 * 1024 * 1024
    bitmap = False
    for _ in range(count):
        fmt = _user.EnumClipboardFormats(fmt)
        if fmt == 2:
            bitmap = True
            continue
        if fmt >= 0xc000:
            name = C.create_unicode_buffer(256)
            _user.GetClipboardFormatNameW(fmt, name, len(name))
            if name.value in ("DataObject", "Ole Private Data"):
                continue
            if name.value not in ("HTML Format", "Rich Text Format", "PNG", "image/png", "text/html",
                                  "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard",
                                  "ExcludeClipboardContentFromMonitorProcessing"):
                return False
        elif fmt not in (1, 7, 8, 13, 16, 17):  # 文本、DIB、Unicode、区域、DIBV5
            return False
        original = W.HANDLE(_user.GetClipboardData(fmt))
        size = _kernel.GlobalSize(original)
        budget -= size
        if not size or budget < 0:
            return False
        handle = _duplicate(original, fmt, 2)
        if not handle:
            return False
        saved[fmt] = handle
    return (not count or bool(saved)) and (not bitmap or 8 in saved or 17 in saved)


def _send_copy():
    events = (_Input * 4)(*(_Input(1, _Keyboard(key, 0, flags))
                           for key, flags in ((17, 0), (67, 0), (67, 2), (17, 2))))
    size = C.sizeof(_Input)
    sent = _user.SendInput(4, events, size)
    if 0 < sent < 4:
        # 部分写入时只补发缺失的抬键，不能让 Ctrl 保持按下。
        index = 2 if sent == 2 else 3
        _user.SendInput(4 - index, C.byref(events, size * index), size)
    return sent >= 2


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


def _restore(saved):
    for _ in range(3):
        if _user.EmptyClipboard():
            break
    else:
        return False
    for _ in range(3):
        for fmt, handle in list(saved.items()):
            if _user.SetClipboardData(fmt, W.HANDLE(handle)):
                del saved[fmt]  # 成功后所有权归系统，不能再 GlobalFree。
        if not saved:
            return True
    return False


def _collect(target, window, saved, before):
    deadline = monotonic() + .4
    # 目标已写入但仍锁着剪贴板时，继续等它释放。迟到的内容仅恢复，不用于翻译。
    while monotonic() < deadline + 1:
        sleep(.008)
        sequence = _user.GetClipboardSequenceNumber()
        if not sequence or sequence == before:
            if monotonic() >= deadline:
                return None
            continue
        if not _user.OpenClipboard(window):
            continue
        try:
            # 在同一次打开中核对归属、读取、恢复，不能用旧快照覆盖别的应用刚复制的内容。
            if uia.window_pid(_user.GetClipboardOwner()) not in target.pids:
                return None
            try:
                result = _read_text() if monotonic() < deadline else None
            finally:
                restored = _restore(saved)
            return result if restored else None
        finally:
            _user.CloseClipboard()


def _keys_held():
    return any(_user.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 67, 91, 92))


def copy_selection(target, hwnd, cancelled):
    saved = {}
    window = W.HWND(hwnd)
    try:
        deadline = monotonic() + .3
        # 快捷键触发时先等用户松开修饰键，不主动抬起用户按住的键。
        while _keys_held():
            if cancelled() or monotonic() >= deadline or uia.foreground() != target.hwnd:
                return None
            sleep(.01)
        if os.getpid() in target.pids or not all(uia._allowed(p, copying=True) for p in target.pids):
            return None
        if cancelled() or not _user.OpenClipboard(window):
            return None
        try:
            if not _snapshot(saved):
                return None
            before = _user.GetClipboardSequenceNumber()
        finally:
            _user.CloseClipboard()
        if (not before or before != _user.GetClipboardSequenceNumber() or monotonic() >= deadline
                or uia.window_pid(target.hwnd) not in target.pids
                or uia.window_pid(target.focus) not in target.pids
                or uia.focused_window(target.hwnd) != target.focus
                or _keys_held() or cancelled() or uia.foreground() != target.hwnd):
            return None
        if _send_copy():
            # 已送出复制后，即使截图、切窗、关闭功能，也必须走完恢复。
            return _collect(target, window, saved, before)
    except OSError:
        return None
    finally:
        for handle in saved.values():
            _kernel.GlobalFree(W.HANDLE(handle))
