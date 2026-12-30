"""只在后台 MTA 线程内持有 UI Automation 接口，跨线程仅传递文本和物理坐标。"""

from contextlib import ExitStack
import ctypes as C
from ctypes import byref, c_int, c_void_p
from ctypes import wintypes as W
from dataclasses import dataclass
import math
from pathlib import PureWindowsPath
import sys
from threading import Thread
from time import monotonic, sleep
from uuid import UUID


class _ThreadInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("active", W.HWND), ("focus", W.HWND),
                ("other", W.HWND * 4), ("caret", W.RECT)]


class _ProcessEntry(C.Structure):
    _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD),
                ("heap", C.c_size_t), ("module", W.DWORD), ("threads", W.DWORD),
                ("parent", W.DWORD), ("priority", W.LONG), ("flags", W.DWORD),
                ("image", W.WCHAR * 260)]


if sys.platform == "win32":
    _user = C.WinDLL("user32")
    _user.GetForegroundWindow.argtypes = ()
    _user.GetWindowThreadProcessId.argtypes = (W.HWND, W.LPDWORD)
    _user.GetWindowThreadProcessId.restype = W.DWORD
    _user.GetGUIThreadInfo.argtypes = (W.DWORD, C.POINTER(_ThreadInfo))
    _user.GetClassNameW.argtypes = (W.HWND, W.LPWSTR, c_int)
    _user.GetWindowLongW.argtypes = (W.HWND, c_int)
    _user.WindowFromPoint.argtypes = (W.POINT,)
    _user.GetAncestor.argtypes = (W.HWND, W.UINT)
    _user.SendMessageTimeoutW.argtypes = (W.HWND, W.UINT, W.WPARAM, W.LPARAM, W.UINT, W.UINT,
                                         C.POINTER(C.c_size_t))
    _user.SendMessageTimeoutW.restype = C.c_ssize_t
    _user.GetForegroundWindow.restype = c_void_p
    _user.WindowFromPoint.restype = W.HWND
    _user.GetAncestor.restype = W.HWND
    _kernel = C.WinDLL("kernel32")
    _kernel.CreateToolhelp32Snapshot.argtypes = (W.DWORD, W.DWORD)
    _kernel.CreateToolhelp32Snapshot.restype = W.HANDLE
    _kernel.Process32FirstW.argtypes = (W.HANDLE, C.POINTER(_ProcessEntry))
    _kernel.Process32NextW.argtypes = (W.HANDLE, C.POINTER(_ProcessEntry))
    _kernel.OpenProcess.argtypes = (W.DWORD, W.BOOL, W.DWORD)
    _kernel.OpenProcess.restype = W.HANDLE
    _kernel.CloseHandle.argtypes = (W.HANDLE,)
    _kernel.QueryFullProcessImageNameW.argtypes = (W.HANDLE, W.DWORD, W.LPWSTR, W.LPDWORD)
    _security = C.WinDLL("advapi32")
    _security.OpenProcessToken.argtypes = (W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    _security.GetTokenInformation.argtypes = (W.HANDLE, c_int, c_void_p, W.DWORD, W.LPDWORD)
    _com = C.OleDLL("ole32")
    _com.CoInitializeEx.argtypes = (c_void_p, W.DWORD)
    _com.CoCreateInstance.argtypes = (C.c_char_p, c_void_p, W.DWORD, C.c_char_p, C.POINTER(c_void_p))
    _arrays = C.OleDLL("oleaut32")
    _arrays.SafeArrayDestroy.argtypes = (c_void_p,)
    _arrays.SafeArrayGetVartype.argtypes = (c_void_p, C.POINTER(C.c_ushort))
    _arrays.SafeArrayGetLBound.argtypes = (c_void_p, W.UINT, C.POINTER(C.c_long))
    _arrays.SafeArrayGetUBound.argtypes = (c_void_p, W.UINT, C.POINTER(C.c_long))
    _arrays.SafeArrayGetElement.argtypes = (c_void_p, C.POINTER(C.c_long), c_void_p)
    _ole = C.WinDLL("oleaut32")
    _ole.SysStringLen.argtypes = (c_void_p,)
    _ole.SysStringLen.restype = C.c_uint
    _ole.SysFreeString.argtypes = (c_void_p,)
    _ole.SysFreeString.restype = None
    _ole.SafeArrayGetDim.argtypes = (c_void_p,)
    _ole.SafeArrayGetDim.restype = C.c_uint
    _ole.SafeArrayGetElemsize.argtypes = (c_void_p,)
    _ole.SafeArrayGetElemsize.restype = C.c_uint
    _uninitialize = C.WinDLL("ole32").CoUninitialize
    _uninitialize.argtypes = ()
    _uninitialize.restype = None

_LIMIT = 3000
_MAX_RANGES = 32
_AUTOMATION = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
_IID = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
_TEXT_PATTERN = UUID("32eba289-3583-42c9-9c59-3b6d9a1e9b6a").bytes_le


@dataclass(frozen=True)
class Selection:
    text: str
    rect: tuple[float, float, float, float] | None = None
    truncated: bool = False


@dataclass(frozen=True)
class CopyTarget:
    hwnd: int
    focus: int
    pids: frozenset[int]
    runtime_id: tuple[int, ...]


# 会议客户端连直接取词也跳过。共享的 WebView2 由前台宿主决定，不能全局屏蔽。
_MEETING_APPS = frozenset(("ms-teams", "teams", "zoom", "cpthost", "zwebview2agent", "zcefagent"))
_EXCLUDED = _MEETING_APPS | frozenset("""
    windowsterminal windowsterminalpreview openconsole cmd powershell powershell_ise pwsh
    conhost mintty wezterm wezterm-gui alacritty kitty wt hyper tabby conemu conemu64
    code cursor pycharm pycharm64 idea idea64 devenv sublime_text rider64 webstorm64
    1password bitwarden keepass keepassxc
""".split())


def copy_allowed(image):
    name = PureWindowsPath(image).stem.casefold()
    return bool(name and name not in _EXCLUDED
                and not name.startswith(("gridstruct", "code - ", "cursor - ", "1password")))


def normalize(text, rect, truncated=False):
    text = text.strip()
    if text:
        # Windows 提供程序可能截断 UTF-16 代理对，不能让孤立代理项进入模型的 UTF-8 请求。
        value = text[:_LIMIT].encode("utf-8", "replace").decode()
        return Selection(value, rect, truncated or len(text) > _LIMIT)


def _method(obj, index, *types):
    # UIAutomationClient.h 的虚表槽位含 IUnknown 的三个方法。所有接口指针均按指针宽度传递。
    table = C.cast(obj, C.POINTER(C.POINTER(c_void_p))).contents
    return C.WINFUNCTYPE(C.c_long, c_void_p, *types)(table[index])


def _get(obj, index, *args, kind=c_void_p):
    result = kind()
    method = _method(obj, index, *(type(arg) for arg in args), C.POINTER(kind))
    status = method(obj, *args, byref(result))
    if status != 0:
        raise OSError(status, "UI Automation 无法读取该属性")
    return result


def _interface(stack, obj):
    if not obj.value:
        raise OSError("控件不支持该接口")
    stack.callback(_method(obj, 2), obj)  # IUnknown.Release
    return obj


def _integer(obj, index):
    return _get(obj, index, kind=c_int).value


def _bounds(text_range, stopped, match=None):
    """主动取词沿用末行锚点，自动圆标只接受松手处真实可见的选区行。"""
    try:
        array = _get(text_range, 10)  # GetBoundingRectangles
        if not array.value:
            return None
        with ExitStack() as stack:
            stack.callback(_arrays.SafeArrayDestroy, array)
            if (stopped() or _ole.SafeArrayGetDim(array) != 1
                    or _ole.SafeArrayGetElemsize(array) != C.sizeof(C.c_double)):
                return None
            vartype = C.c_ushort()
            _arrays.SafeArrayGetVartype(array, byref(vartype))
            if vartype.value != 5:  # VT_R8
                return None
            lower, upper = C.c_long(), C.c_long()
            _arrays.SafeArrayGetLBound(array, 1, byref(lower))
            _arrays.SafeArrayGetUBound(array, 1, byref(upper))
            count = upper.value - lower.value + 1
            if count < 4 or count % 4:
                return None
            # 从末行向前查找，逆向拖选也能命中首行。逐行匹配，避免段间留白误触。
            for end in range(upper.value, lower.value, -4):
                values = []
                for index in range(end - 3, end + 1):
                    if stopped():
                        return None
                    number = C.c_double()
                    _arrays.SafeArrayGetElement(array, byref(C.c_long(index)), byref(number))
                    values.append(number.value)
                if all(math.isfinite(v) and abs(v) < 2**30 for v in values) and min(values[2:]) > 0:
                    rect = tuple(values)
                    hit = match(rect) if match else rect
                    if hit:
                        return hit
                if match is None:
                    break
    except OSError:
        return None


def _text_pattern(stack, element):
    # 只将明确不支持 TextPattern 的返回值视为空。拒绝访问和提供程序故障不能触发复制。
    try:
        pattern = _get(element, 14, c_int(10014), C.c_char_p(_TEXT_PATTERN))
    except OSError as error:
        if error.errno and error.errno & 0xffffffff in (0x80004002, 0x80040204):
            return None
        raise
    if not pattern.value:
        return None
    return _interface(stack, pattern)


def _ranges(stack, element):
    pattern = _text_pattern(stack, element)
    if not pattern:
        return None
    return _interface(stack, _get(pattern, 5))  # TextPattern.GetSelection


def _last_character(item, stopped, points):
    # 部分 UIA 提供程序会漏报跨段选区末行。只在副本上收窄到末字，不再读取文本。
    with ExitStack() as scope:
        tail = _interface(scope, _get(item, 3))  # Clone
        move = _method(tail, 15, c_int, c_void_p, c_int)  # MoveEndpointByRange
        if stopped() or move(tail, 0, item, 1) != 0:
            return None
        if stopped() or _get(tail, 14, c_int(0), c_int(0), c_int(-1), kind=c_int).value != -1:
            return None
        # UIA 的字符单位由控件定义，检查两个端点仍在原选区内。
        if stopped() or _get(tail, 5, c_int(0), item, c_int(0), kind=c_int).value < 0:
            return None
        if stopped() or _get(tail, 5, c_int(1), item, c_int(1), kind=c_int).value != 0:
            return None
        if stopped():
            return None
        row = _bounds(tail, stopped)
        if not row:
            return None
        pixels = _pixel_rect(row)
        # 补查只认实际穿过末字且松手仍在该行内的拖选，不借用上下空白。
        if (pixels[2] and pixels[1] <= points[1][1] < pixels[1] + pixels[3]
                and _crosses_line(pixels, points) and _near_selection(row, points)):
            return row


def _selected(stack, element, stopped, fallback=None, points=None):
    if stopped() or _integer(element, 35):  # CurrentIsPassword，读取失败也不进入 TextPattern。
        return None
    ranges = _ranges(stack, element)
    if ranges is None:
        return fallback() if fallback and not stopped() else None
    count = _integer(ranges, 3)
    text = ""
    rect = None
    candidate = None
    crossed = False
    below = True

    def match(row):
        nonlocal candidate, crossed, below
        pixels = _pixel_rect(row)
        if not pixels[2] or not pixels[3]:
            return None
        # 滚屏后起点可能已不可见，经过的文字行和松手靠近的行也可能分属不同范围。
        if _near_selection(row, points):
            candidate = row
        crossed = crossed or _crosses_line(pixels, points)
        # 只有松手低于全部已报行时，才可能需要补查末行。
        below = below and points[1][1] >= row[1] + row[3]
        return candidate if crossed else None

    truncated = count > _MAX_RANGES
    text_full = False
    for i in range(min(count, _MAX_RANGES)):
        if stopped():
            return None
        with ExitStack() as scope:
            item = _interface(scope, _get(ranges, 4, c_int(i)))
            if stopped():
                return None
            # 文本已截断时，松手处可能还在后续段落，只查可见行，不再取原文。
            if text_full:
                rect = _bounds(item, stopped, match)
                if rect:
                    break
                continue
            # BSTR 长度按 UTF-16 单元计。为代理对、前导空白和截断探测留出有限余量。
            remaining = _LIMIT - len(text)
            limit = remaining * 2 + 64
            bstr = _get(item, 12, c_int(limit))
            if not bstr.value:
                continue
            scope.callback(_ole.SysFreeString, bstr)
            if stopped():
                return None
            length = _ole.SysStringLen(bstr)
            part = C.wstring_at(bstr, min(length, limit)).replace("\0", " ")
            text = text + "\n" + part if text else part.lstrip()
            # 浏览器可能按段返回独立范围。先匹配松手所在行，再按字数截断译文来源。
            if points is not None and rect is None and part.strip() and not stopped():
                rect = _bounds(item, stopped, match)
                if (count == 1 and rect is None and crossed and below and "\n" in part
                        and points[1][1] > points[0][1] and is_drag(*points) and not stopped()):
                    rect = _last_character(item, stopped, points)
            if length >= limit or len(text) > _LIMIT or (points and len(text) == _LIMIT):
                truncated = length >= limit or i + 1 < count
                if points is None or rect:
                    break
                text_full = True
            if points is None and text and i == 0 and not stopped():
                rect = _bounds(item, stopped)
    if not stopped():
        result = normalize(text, rect, truncated)
        return fallback() if result is None and fallback else result


def _allowed(pid, *, copying=False):
    return bool(_allowed_image(pid, copying=copying))


def _allowed_image(pid, *, copying):
    # 即使托盘自身以管理员身份运行，也不读取提升权限的目标。
    process = c_void_p(_kernel.OpenProcess(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process.value:
        return None
    with ExitStack() as stack:
        stack.callback(_kernel.CloseHandle, process)
        image = C.create_unicode_buffer(32768)
        size = W.DWORD(len(image))
        if not _kernel.QueryFullProcessImageNameW(process, 0, image, byref(size)):
            return None
        name = PureWindowsPath(image.value).stem.casefold()
        if name in _MEETING_APPS or name.startswith("gridstruct"):
            return None
        if copying and not copy_allowed(image.value):
            return None
        token = c_void_p()
        if not _security.OpenProcessToken(process, 8, byref(token)):  # TOKEN_QUERY
            return None
        stack.callback(_kernel.CloseHandle, token)
        elevated, size = c_int(), W.DWORD()
        if (_security.GetTokenInformation(token, 20, byref(elevated), C.sizeof(elevated),
                                         byref(size)) and not elevated.value):
            return name


def _process_parents():
    if sys.platform != "win32":
        return {}
    snapshot = _kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == W.HANDLE(-1).value:
        return {}
    try:
        entry = _ProcessEntry(C.sizeof(_ProcessEntry))
        parents = {}
        found = _kernel.Process32FirstW(snapshot, byref(entry))
        while found:
            parents[entry.pid] = entry.parent
            found = _kernel.Process32NextW(snapshot, byref(entry))
        return parents
    finally:
        _kernel.CloseHandle(snapshot)


def renderer_pid(target, owner):
    host_pid = window_pid(target.hwnd)
    pid = window_pid(owner)
    # 同进程的其他文档窗口仍走原有归属检查，不能借渲染进程例外放行。
    if host_pid not in target.pids or pid == host_pid:
        return None
    host = _allowed_image(host_pid, copying=True)
    writer = _allowed_image(pid, copying=True)
    if (host in ("teams", "ms-teams") and writer in ("teams", "ms-teams", "msedgewebview2")
            or host == "zoom" and writer in ("zoom", "zcefagent", "msedgewebview2")):
        # 多个应用共用 WebView2，仅接受当前前台进程的后代。逐级移除避免 PID 复用形成环。
        parents = _process_parents()
        current = pid
        while current in parents:
            current = parents.pop(current)
            if current == host_pid:
                return pid


def foreground():
    if sys.platform == "win32":
        return _user.GetForegroundWindow()


def window_pid(hwnd):
    pid = W.DWORD()
    _user.GetWindowThreadProcessId(W.HWND(hwnd), byref(pid))
    return pid.value


def focused_window(hwnd):
    info = _ThreadInfo(C.sizeof(_ThreadInfo))
    if _user.GetGUIThreadInfo(0, byref(info)) and info.active == hwnd and not info.flags & ~1:
        # 兼容旧式 Edit 控件。即使 UIA 没有上报密码属性，也不能向密码样式的输入框发送复制。
        focus = W.HWND(info.focus)
        name = C.create_unicode_buffer(256)
        if not info.focus or not _user.GetClassNameW(focus, name, len(name)):
            return None
        if name.value.casefold().startswith(("edit", "richedit")) and _user.GetWindowLongW(focus, -16) & 0x20:
            return None
        return info.focus


def web_focus(hwnd):
    if sys.platform == "win32":
        focus = focused_window(hwnd)
        name = C.create_unicode_buffer(256)
        if focus and _user.GetClassNameW(W.HWND(focus), name, len(name)):
            if name.value == "Chrome_RenderWidgetHostHWND" or name.value.startswith("Chrome_WidgetWin_"):
                return focus


def _runtime_id(stack, element):
    # 同一 HWND 可承载多个网页输入框。跨请求只传 UIA 标识，不保留 COM 指针。
    array = _get(element, 4)  # GetRuntimeId
    if not array.value:
        return ()
    stack.callback(_arrays.SafeArrayDestroy, array)
    if _ole.SafeArrayGetDim(array) != 1 or _ole.SafeArrayGetElemsize(array) != C.sizeof(c_int):
        return ()
    lower, upper = C.c_long(), C.c_long()
    _arrays.SafeArrayGetLBound(array, 1, byref(lower))
    _arrays.SafeArrayGetUBound(array, 1, byref(upper))
    if upper.value - lower.value >= 128:
        return ()
    values = []
    for index in range(lower.value, upper.value + 1):
        value = c_int()
        _arrays.SafeArrayGetElement(array, byref(C.c_long(index)), byref(value))
        values.append(value.value)
    return tuple(values)


def _copy_target(hwnd, pid, owner, app_pid, runtime_id):
    focus = focused_window(hwnd)
    if not focus or not runtime_id:
        return None
    pids = frozenset((pid, owner, window_pid(focus)))
    if app_pid not in pids and all(_allowed(p, copying=True) for p in pids):
        return CopyTarget(hwnd, focus, pids, runtime_id)


def _client_area(stack, automation, hwnd, point):
    # 非客户区命中测试可能调用别的进程，只能在可回收的取词子进程里做。
    x, y = point
    pos = W.POINT(x, y)
    child = _user.WindowFromPoint(pos)
    if not child or _user.GetAncestor(W.HWND(child), 2) != hwnd:
        return False
    hit = C.c_size_t()
    coords = (x & 0xffff) | ((y & 0xffff) << 16)
    if not _user.SendMessageTimeoutW(W.HWND(child), 0x84, 0, coords, 2, 25, byref(hit)):
        return False
    if hit.value != 1:  # HTCLIENT
        return False
    item = _interface(stack, _get(automation, 7, pos))
    return _integer(item, 21) not in (50000, 50014, 50027, 50037, 50038) and not _integer(item, 35)


def is_drag(start, end):
    return math.dist(start, end) >= 8


def _pixel_rect(row):
    # 整数鼠标坐标落在 [x, x + width) 内，等价于落在两端分别向上取整的半开区间内。
    x, y, width, height = row
    left, top = math.ceil(x), math.ceil(y)
    return left, top, math.ceil(x + width) - left, math.ceil(y + height) - top


def _crosses_line(rect, points):
    # 只有按下和松手坐标。将两点连线分别裁到行内的横、纵像素区间，
    # 两段重叠才算经过文字，避免斜拖只擦过行角外的空白。
    first, last = 0, 1
    for start, end, origin, size in zip(*points, rect[:2], rect[2:]):
        if start == end:
            if not origin <= start < origin + size:
                return False
            continue
        a = (origin - start) / (end - start)
        b = (origin + size - 1 - start) / (end - start)
        first = max(first, min(a, b))
        last = min(last, max(a, b))
    return first <= last


def _near_selection(rect, points):
    if not rect:
        return False
    x, y, width, height = rect
    # 双击、三击不能借用拖选的边缘容差，否则行旁空白会唤起旧选区。
    if not is_drag(*points):
        return all(x <= px < x + width and y <= py < y + height for px, py in points)
    point = points[-1]
    # 松手可能比实际字形略靠外。没有可见选区坐标时只保留主动取词。
    margin = max(8, min(24, height // 2))
    return (width > 0 and height > 0 and x - margin <= point[0] <= x + width + margin
            and y - 8 <= point[1] <= y + height + 8)


def _automation(stack):
    _com.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    stack.callback(_uninitialize)
    automation = c_void_p()
    _com.CoCreateInstance(_AUTOMATION, None, 1, _IID, byref(automation))
    return _interface(stack, automation)


def read(hwnd, stopped, *, points=None, clipboard=False, app_pid=None, automation=None, renderer=None):
    """只复用同线程的 UIA 客户端。焦点、权限、元素与范围每次重新读取和释放。"""
    if stopped() or not hwnd or hwnd != foreground():
        return None
    try:
        pid = window_pid(hwnd)
        if pid == app_pid or not _allowed(pid) or renderer and focused_window(hwnd) != renderer:
            return None
        with ExitStack() as stack:
            if automation is None:
                automation = _automation(stack)
            if points and not all(_client_area(stack, automation, hwnd, p) for p in points):
                return None
            if stopped():
                return None
            focus = focused_window(hwnd) if clipboard and points is None else None
            element = _interface(stack, _get(automation, 8))  # GetFocusedElement
            owner = _integer(element, 20)
            if owner == app_pid or owner != pid and not _allowed(owner):
                return None

            def same_focus():
                # 同窗换页后旧选区仍可能可读。比较 UIA 元素身份，不能比较接口指针。
                current = _interface(stack, _get(automation, 8))
                return (not stopped() and _get(automation, 3, element, current, kind=c_int).value
                        and not stopped() and not _integer(current, 35))

            def fallback():
                target = _copy_target(hwnd, pid, owner, app_pid, _runtime_id(stack, element))
                if target and (points or target.focus == focus) and not stopped() and same_focus():
                    return target

            can_copy = clipboard and (points or focus)
            copy_target = fallback if can_copy else None
            result = _selected(stack, element, stopped, None if renderer else copy_target, points)
            if renderer and (not result or points and not result.rect):
                # Chromium 首次查询可能只返回窗口外壳。向焦点子窗请求文本接口，
                # 给网页建立无障碍树的时间，仍只从原焦点取词，失败后才考虑兼容复制。
                if stopped() or foreground() != hwnd or focused_window(hwnd) != renderer or not same_focus():
                    return None
                target = _interface(stack, _get(automation, 6, W.HWND(renderer)))
                owner_pid = _integer(target, 20)
                if owner_pid == app_pid or not _allowed(owner_pid) or _integer(target, 35):
                    return None
                _text_pattern(stack, target)
                sleep(.1)
                if stopped() or foreground() != hwnd or focused_window(hwnd) != renderer or not same_focus():
                    return None
                result = _selected(stack, element, stopped, None if result else copy_target, points)
            if (points and isinstance(result, Selection)
                    and (not _near_selection(result.rect, points) or not same_focus())):
                return None
            # 松手容差从 UIA 原始边界计算，复核通过后才转换成 Qt 的整数锚点。
            if isinstance(result, Selection) and result.rect:
                result = Selection(result.text, _pixel_rect(result.rect), result.truncated)
        return result if foreground() == hwnd and not stopped() else None
    except OSError:
        return None


def serve(pipe):
    """每个子进程只驻留一条 MTA 工作线程，主进程可以连同挂死的提供程序调用一起回收。"""
    # spawn 不继承托盘进程的 DPI 模式，须在创建 UIA 客户端前与鼠标钩子统一为物理坐标。
    from dpi import initialize_dpi_awareness
    initialize_dpi_awareness()

    def run():
        try:
            with pipe, ExitStack() as stack:
                # 首次加载 UIAutomationCore 也属于启动，不能挤占 280/480 ms 的取词时限。
                automation = _automation(stack) if sys.platform == "win32" else None
                pipe.send("ready")
                while True:
                    hwnd, deadline, options = pipe.recv()
                    result = read(hwnd, lambda: monotonic() >= deadline or pipe.poll(),
                                  automation=automation, **options)
                    # 以提供程序完成时间为准。过期时主进程会回收管道，不能把超时当作空选区。
                    if monotonic() < deadline:
                        pipe.send(result)
        except (EOFError, OSError):
            return

    thread = Thread(target=run)
    thread.start()
    thread.join()
