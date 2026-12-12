"""只在后台 MTA 线程内持有 UI Automation 接口，跨线程仅传递文本和物理坐标。"""

from contextlib import ExitStack
import ctypes as C
from ctypes import byref, c_int, c_void_p
from dataclasses import dataclass
import math
import sys
from uuid import UUID

if sys.platform == "win32":
    _user = C.WinDLL("user32")
    _user.GetForegroundWindow.restype = c_void_p

_LIMIT = 3000
_AUTOMATION = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
_IID = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
_TEXT_PATTERN = UUID("32eba289-3583-42c9-9c59-3b6d9a1e9b6a").bytes_le


@dataclass(frozen=True)
class Selection:
    text: str
    rect: tuple[int, int, int, int] | None = None
    truncated: bool = False


def normalize(text, rect):
    text = text.strip()
    if text:
        # Windows 提供程序可能截断 UTF-16 代理对，不能让孤立代理项进入模型的 UTF-8 请求。
        value = text[:_LIMIT].encode("utf-8", "replace").decode()
        return Selection(value, rect, len(text) > _LIMIT)


def _method(obj, index, *types):
    # UIAutomationClient.h 的虚表槽位含 IUnknown 的三个方法。所有接口指针均按指针宽度传递。
    table = C.cast(obj, C.POINTER(C.POINTER(c_void_p))).contents
    return C.WINFUNCTYPE(C.c_long, c_void_p, *types)(table[index])


def _get(obj, index, *args, kind=c_void_p):
    result = kind()
    method = _method(obj, index, *(type(arg) for arg in args), C.POINTER(kind))
    if method(obj, *args, byref(result)) != 0:
        raise OSError("UI Automation 无法读取该属性")
    return result


def _interface(stack, obj):
    if not obj.value:
        raise OSError("控件不支持该接口")
    stack.callback(_method(obj, 2), obj)  # IUnknown.Release
    return obj


def _integer(obj, index):
    return _get(obj, index, kind=c_int).value


def _bounds(text_range):
    """坐标为可选数据。取最后一行的可见矩形，失败时保留已取得的译文来源。"""
    try:
        array = _get(text_range, 10)  # GetBoundingRectangles
        if not array.value:
            return None
        ole = C.oledll.oleaut32
        with ExitStack() as stack:
            stack.callback(ole.SafeArrayDestroy, array)
            lower, upper = C.c_long(), C.c_long()
            ole.SafeArrayGetLBound(array, 1, byref(lower))
            ole.SafeArrayGetUBound(array, 1, byref(upper))
            if upper.value - lower.value < 3:
                return None
            values = []
            for index in range(upper.value - 3, upper.value + 1):
                number = C.c_double()
                ole.SafeArrayGetElement(array, byref(C.c_long(index)), byref(number))
                values.append(number.value)
            if all(math.isfinite(v) and abs(v) < 2**30 for v in values) and min(values[2:]) > 0:
                return tuple(round(v) for v in values)
    except OSError:
        return None


def _ranges(stack, element):
    pattern = _interface(stack, _get(element, 14, c_int(10014), C.c_char_p(_TEXT_PATTERN)))
    return _interface(stack, _get(pattern, 5))  # TextPattern.GetSelection


def _selected(stack, element):
    if _integer(element, 35):  # CurrentIsPassword，失败也必须在读取 TextPattern 前退出。
        return None
    ranges = _ranges(stack, element)
    parts = []
    rect = None
    for i in range(_integer(ranges, 3)):
        with ExitStack() as scope:
            item = _interface(scope, _get(ranges, 4, c_int(i)))
            text = _get(item, 12, c_int(-1))  # GetText 返回由调用方释放的 BSTR。
            if text.value:
                scope.callback(C.windll.oleaut32.SysFreeString, text)
                parts.append(C.wstring_at(text))
                rect = _bounds(item) or rect
                if len("\n".join(parts).strip()) > _LIMIT:
                    break
    return normalize("\n".join(parts), rect)


def _allowed(pid):
    # 即使托盘自身以管理员身份运行，也不读取提升权限的目标。
    kernel = C.WinDLL("kernel32")
    kernel.OpenProcess.restype = c_void_p
    process = c_void_p(kernel.OpenProcess(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process.value:
        return False
    security = C.WinDLL("advapi32")
    with ExitStack() as stack:
        stack.callback(kernel.CloseHandle, process)
        token = c_void_p()
        if not security.OpenProcessToken(process, 8, byref(token)):  # TOKEN_QUERY
            return False
        stack.callback(kernel.CloseHandle, token)
        elevated, size = c_int(), c_int()
        return bool(security.GetTokenInformation(token, 20, byref(elevated), C.sizeof(elevated),
                                                 byref(size))) and not elevated.value


def foreground():
    if sys.platform == "win32":
        return _user.GetForegroundWindow()


def _automation(stack):
    ole = C.oledll.ole32
    ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    stack.callback(C.windll.ole32.CoUninitialize)
    automation = c_void_p()
    ole.CoCreateInstance(_AUTOMATION, None, 1, _IID, byref(automation))
    return _interface(stack, automation)


def read(hwnd):
    """在调用线程创建并释放 COM。访问被拒、焦点切换及不支持的控件都视为空选区。"""
    if not hwnd or hwnd != foreground():
        return None
    try:
        pid = c_int()
        _user.GetWindowThreadProcessId(c_void_p(hwnd), byref(pid))
        if not _allowed(pid.value):
            return None
        with ExitStack() as stack:
            automation = _automation(stack)
            element = _interface(stack, _get(automation, 8))  # GetFocusedElement
            owner = _integer(element, 20)
            if owner != pid.value and not _allowed(owner):
                return None
            result = _selected(stack, element)
            return result if foreground() == hwnd else None
    except OSError:
        return None
