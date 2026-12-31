"""纯 Win32/COM 无障碍点命中（MSAA + UIA），不依赖 Qt 或 numpy，供 Teams 子进程隔离加载。"""

import ctypes
import sys
import time


class _Rect:
    """无 Qt 依赖的轻量矩形，接口对齐 QRect（getCoords 右下角含首像素）。"""

    __slots__ = ("_x", "_y", "_w", "_h")

    def __init__(self, x=0, y=0, w=0, h=0):
        self._x = int(x)
        self._y = int(y)
        self._w = int(w)
        self._h = int(h)

    def x(self):
        return self._x

    def y(self):
        return self._y

    def width(self):
        return self._w

    def height(self):
        return self._h

    def isEmpty(self):
        return self._w <= 0 or self._h <= 0

    def getRect(self):
        return self._x, self._y, self._w, self._h

    def getCoords(self):
        return self._x, self._y, self._x + self._w - 1, self._y + self._h - 1

    def contains(self, a, b=None):
        if self.isEmpty():
            return False
        if b is not None:
            return self._x <= a < self._x + self._w and self._y <= b < self._y + self._h
        if a.isEmpty():
            return False
        ox, oy, ow, oh = a.getRect()
        return (self._x <= ox and ox + ow <= self._x + self._w
                and self._y <= oy and oy + oh <= self._y + self._h)

    def __eq__(self, other):
        return hasattr(other, "getRect") and self.getRect() == other.getRect()

    def __repr__(self):
        return f"_Rect({self._x}, {self._y}, {self._w}, {self._h})"


class _WideIndex:
    """纯 Python 矩形索引，供 UIA 宽容器点查，不拉起 numpy 或 Qt。"""

    def __init__(self, rects):
        self._boxes = [(i, *r.getCoords()) for i, r in enumerate(rects) if not r.isEmpty()]

    def indices(self, x, y):
        return [i for i, left, top, right, bottom in self._boxes
                if left <= x <= right and top <= y <= bottom]


# 控件最小边长（物理像素）：任务栏、托盘、标签页关闭按钮这类小图标也要能框到。
_MIN_ELEMENT = 4
# 点命中结果的沿用时长（秒）。
_HIT_REUSE_S = 1.0
# 跨进程前用 WM_NULL 探活的等待（同 PixPin 50ms），没响应的窗口不做 COM 调用。
_PROBE_MS = 50
# 浏览器及 Chromium/Electron 内核程序（进程名小写）：首次点命中常给大容器，需要唤醒和二次命中。
_TEAMS = frozenset({"ms-teams.exe", "teams.exe", "msedgewebview2.exe"})
_BROWSERS = frozenset({
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "chromium.exe",
    "arc.exe", "360se.exe", "360chrome.exe", "360chromex.exe", "qqbrowser.exe", "sogouexplorer.exe",
    "2345explorer.exe", "liebao.exe", "maxthon.exe", "quark.exe",
    "code.exe", "cursor.exe", "windsurf.exe", "feishu.exe", "lark.exe", "dingtalk.exe", "qq.exe",
    "wxwork.exe", "slack.exe", "discord.exe", "notion.exe", "obsidian.exe", "typora.exe",
    "postman.exe", "figma.exe", *_TEAMS, "spotify.exe", "yuque.exe",
})

# 一次取回这么多子元素（表格整屏单元格）算一次性开销，之后都走缓存。
_BIG_FETCH = 100
# MSAA 取不细、UIA 能取到单元格/列表项的程序（tools/probe_snap_apps.py 真机诊断结果）。
_UIA_PROCESSES = frozenset({"excel.exe", "winword.exe", "zoom.exe"})
# Windows 11 任务栏是 XAML 画的，MSAA 取不到单个图标，UIA 能取到每个按钮。
_UIA_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
# 支持按格拖选的程序（先只做 Excel）。
_CELL_PROCESSES = frozenset({"excel.exe"})
# UIA 一次点查询最多看的节点数（含鼠标的分支都往下试，要有上限）。
_UIA_VISITS = 64
# 取到 0 个子元素的节点，过这么久再取一次。
_UIA_EMPTY_RETRY_S = 0.12


def _same_box(a, b):
    return all(abs(x - y) <= 2 for x, y in zip(a.getCoords(), b.getCoords()))


def _valid_rect(rect, x, y, minimum=8):
    return (minimum <= rect.width() <= 10000 and minimum <= rect.height() <= 10000
            and rect.contains(x, y))


def _area(rect):
    return rect.width() * rect.height()


def _shallow(rects, window_rect):
    """最内层仍几乎是整个窗口：等于没取到元素。"""
    return not rects or _area(rects[-1]) * 10 >= _area(window_rect) * 9


def _win32_api():
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    signatures = {
        "WindowFromPoint": ([wintypes.POINT], wintypes.HWND),
        "GetCursorPos": ([ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        "GetForegroundWindow": ([], wintypes.HWND),
        "GetClassNameW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        "GetWindowThreadProcessId": ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        "GetAncestor": ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
        "GetWindowRect": ([wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        "IsWindow": ([wintypes.HWND], wintypes.BOOL),
        "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
        "IsHungAppWindow": ([wintypes.HWND], wintypes.BOOL),
        "GetWindowLongW": ([wintypes.HWND, ctypes.c_int], ctypes.c_long),
        "ScreenToClient": ([wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        "ChildWindowFromPointEx": ([wintypes.HWND, wintypes.POINT, wintypes.UINT], wintypes.HWND),
        "EnumChildWindows": ([wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM], wintypes.BOOL),
        "SendMessageTimeoutW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                ctypes.POINTER(ctypes.c_size_t)], ctypes.c_ssize_t),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(user32, name)
        function.argtypes, function.restype = arguments, result
    return user32


def _process_name(user32, hwnd):
    """窗口所属进程的文件名（小写）；取不到返回空串。"""
    from ctypes import wintypes
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                     ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ""
        return path.value.rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(handle)


# ---------- MSAA 点命中（oleacc.dll，IAccessible ABI 来自 oleacc.h） ----------


class _VariantValue(ctypes.Union):
    _fields_ = [("lVal", ctypes.c_long), ("boolVal", ctypes.c_short),
                ("pointer", ctypes.c_void_p), ("pad", ctypes.c_byte * 16)]


class _Variant(ctypes.Structure):
    # x64 VARIANT：vt + 3 个保留字，后跟 16 字节联合体，共 24 字节。
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("value", _VariantValue)]


class _Accessibility:
    # IAccessible 虚表：QueryInterface 0、Release 2、get_accParent 7、accLocation 22、accHitTest 24。
    _IID = "618736e0-3c3d-11cf-810c-00aa00389b71"
    _VT_I4, _VT_DISPATCH = 3, 9
    _MAX_DEPTH = 31
    _rect_cls = _Rect
    _hung = staticmethod(lambda _hwnd: False)
    interrupted = staticmethod(lambda: False)
    check_role = False

    def __init__(self):
        from ctypes import wintypes
        from uuid import UUID
        self._ctypes = ctypes
        self._ole32 = ctypes.OleDLL("ole32")
        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._ole32.CoInitializeEx.restype = ctypes.c_long
        self._ole32.CoUninitialize.argtypes = []
        self._ole32.CoUninitialize.restype = None
        # 在已初始化为 STA 的线程上会返回 RPC_E_CHANGED_MODE，此时不能多配一次 CoUninitialize。
        self._com_owned = self._ole32.CoInitializeEx(None, 0) >= 0
        self._oleacc = ctypes.WinDLL("oleacc")
        self._oleacc.AccessibleObjectFromWindow.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        self._oleacc.AccessibleObjectFromWindow.restype = ctypes.c_long
        self._user32 = _win32_api()
        self._iid = (ctypes.c_byte * 16).from_buffer_copy(UUID(self._IID).bytes_le)
        # hwnd -> (窗口的 IAccessible, 它的矩形)：跨进程取一次要往返一趟，同一会话内复用。
        self._roots = {}
        # 上次点命中最深的完整对象，留给 ancestors() 补祖先：(对象, x, y, 窗口矩形, 缓存键, 路径)
        self._deep = None
        # (hwnd, 点命中路径) -> (补全后的路径, 是否走完)：鼠标停住时的重查不再重新走一遍父链；
        # 中途失败的只当已知祖先先用着，下次还会重试补全。
        self._walks = {}
        self._names = {}  # hwnd -> 进程名
        self._classes = {}  # hwnd -> 窗口类名
        self._woken = set()  # 已唤醒无障碍树的浏览器类窗口
        self._child_retry = {}
        self._uia = None  # 首次用到 UIA 的程序时才创建
        # 本次查询含一次性的大批量取子元素（如 Excel 整屏单元格）：耗时不算进慢窗口降级。
        self.one_off = False
        # 本次命中落在 Excel 单元格上时，同一表格区当前屏幕上的所有单元格矩形（按格拖选用）。
        self.cells = ()

    def _call(self, pointer, index, argtypes, *args):
        ctypes = self._ctypes
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        function = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])
        result = function(pointer, *args)
        if result < 0:
            raise OSError(f"IAccessible HRESULT 0x{result & 0xffffffff:08x}")
        return result

    def _release(self, pointer):
        if pointer:
            self._call(pointer, 2, [])

    def close(self):
        self._drop_deep()
        if self._uia is not None:
            self._uia.close()
        for root, _rect in self._roots.values():
            self._release(root)
        self._roots.clear()
        if self._com_owned:
            self._ole32.CoUninitialize()

    def _responsive(self, hwnd):
        # 探活超时不能查任何 provider；MSAA 根不可用则仍可从 HWND 进入 UIA。
        result = ctypes.c_size_t()
        return not self.interrupted() and self._user32.SendMessageTimeoutW(
            hwnd, 0, 0, 0, 2, _PROBE_MS, ctypes.byref(result))

    def _root(self, hwnd):
        entry = self._roots.get(hwnd)
        if entry is not None:
            return entry
        ctypes = self._ctypes
        root = ctypes.c_void_p()
        if self._oleacc.AccessibleObjectFromWindow(hwnd, 0, ctypes.byref(self._iid), ctypes.byref(root)) < 0 or not root:
            return None
        try:
            entry = self._roots[hwnd] = (root, self._location(root, 0))
        except OSError:
            self._release(root)
            return None
        return entry

    def _process(self, hwnd):
        name = self._names.get(hwnd)
        if name is None:
            name = self._names[hwnd] = _process_name(self._user32, hwnd)
        return name

    def _class(self, hwnd):
        name = self._classes.get(hwnd)
        if name is None:
            buffer = self._ctypes.create_unicode_buffer(256)
            self._user32.GetClassNameW(hwnd, buffer, 256)
            name = self._classes[hwnd] = buffer.value
        return name

    def _is_browser(self, hwnd):
        # 名单外的 Electron 程序（Qoder 等）靠 Chromium 的顶层窗口类名认出来。
        return self._process(hwnd) in _BROWSERS or self._class(hwnd) == "Chrome_WidgetWin_1"

    def _uses_uia(self, hwnd):
        return self._process(hwnd) in _UIA_PROCESSES or self._class(hwnd) in _UIA_CLASSES

    def _uia_path(self, hwnd, x, y):
        try:
            if self._uia is None:
                uia_cls = getattr(sys.modules.get("capture.snap"), "_UiaTree", _UiaTree)
                self._uia = uia_cls(self._call, self._release, self._ole32)
            self._uia.interrupted = self.interrupted
            rects = self._uia.path(hwnd, x, y)
            self.control = self._uia.control
            self.weak = self._uia._leaf is None
            self.one_off = self._uia.big_fetch
            if self._process(hwnd) in _CELL_PROCESSES:
                self.cells = self._uia.cells()
            elif self._uia.is_cell():
                # 其他程序的 DataItem 也优先于视觉格，但不能因此把列表变成按格拖选。
                self.control = rects[-1]
            return rects
        except OSError as error:
            # WebView2 重建页面后旧根对象可能已失效，下一次重新从 HWND 建树。
            if self._uia is not None:
                self._uia.close()
                self._uia = None
            print(f"[GridStruct-V2] UIA 查询失败，改用 MSAA：{error}", flush=True)
            return []

    def warm(self, hwnd, cursor):
        """建好窗口对象；浏览器类程序顺便唤醒无障碍树。

        走 UIA 的程序沿鼠标位置和窗口中心各取一遍子元素：Excel 整屏单元格一次要几十到上百毫秒，
        截图一开始就在后台取好，第一次移进表格区时不用再等。
        """
        from ctypes import wintypes
        if not self._responsive(hwnd) or self.interrupted():
            return
        if self._uses_uia(hwnd):
            if cursor:
                self._uia_path(hwnd, *cursor)
            rc = wintypes.RECT()
            if not self.interrupted() and self._user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                center = (rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2
                if center != cursor:
                    self._uia_path(hwnd, *center)
        elif self._root(hwnd) and self._is_browser(hwnd) and hwnd not in self._woken:
            self._wake(hwnd)

    def _child_responsive(self, hwnd):
        # 渲染子窗口可能属于另一进程。短暂缓存失败，避免读名与 UIA 连续等待同一个超时。
        if self._hung(hwnd) or time.monotonic() < self._child_retry.get(hwnd, 0):
            return False
        if self._responsive(hwnd):
            return True
        reuse = getattr(sys.modules.get("capture.snap"), "_HIT_REUSE_S", _HIT_REUSE_S)
        self._child_retry[hwnd] = time.monotonic() + reuse
        return False

    def _wake(self, hwnd, point=None):
        """取一次客户区名字：Chromium/Electron 收到无障碍查询才打开完整的树（同 PixPin），每个窗口一次。

        网页内容的树挂在子窗口 Chrome_RenderWidgetHostHWND 上，只问顶层窗口时 Electron 程序（Qoder）
        常常不建网页的树；UIA 的 ElementFromPoint 能取到正是因为它问到了这个子窗口（2026-11 真机第三轮），
        所以子窗口也各问一次。
        """
        for target in [hwnd] + self._render_widgets(hwnd, point):
            if self.interrupted():
                return
            if target == hwnd or self._child_responsive(target):
                self._read_name(target)
        self._woken.add(hwnd)

    def _render_widgets(self, hwnd, point=None):
        """窗口下的 Chromium 网页内容子窗口（最多 8 个）。"""
        ctypes = self._ctypes
        from ctypes import wintypes
        found = []
        rc = wintypes.RECT()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def collect(child, _param):
            if self.interrupted():
                return False
            if not self._user32.IsWindowVisible(child) or self._class(child) != "Chrome_RenderWidgetHostHWND":
                return True
            if point is None or (self._user32.GetWindowRect(child, ctypes.byref(rc))
                                 and rc.left <= point[0] < rc.right and rc.top <= point[1] < rc.bottom):
                found.append(child)
            return len(found) < 8

        self._user32.EnumChildWindows(hwnd, collect, 0)
        return found

    def _front_render(self, hwnd, x, y):
        # 从冻结的宿主逐层点查，避开截图遮罩。只进入实际命中的网页子窗，不遍历背后的同级窗口。
        from ctypes import wintypes

        for _ in range(self._MAX_DEPTH):
            point = wintypes.POINT(x, y)
            if self.interrupted() or not self._user32.ScreenToClient(hwnd, ctypes.byref(point)):
                break
            child = self._user32.ChildWindowFromPointEx(hwnd, point, 1 | 4)  # 跳过隐藏、透明窗口。
            if not child or child == hwnd:
                break
            if self._class(child) == "Chrome_RenderWidgetHostHWND":
                return child
            hwnd = child
        return None

    def _read_name(self, hwnd):
        ctypes = self._ctypes
        client = ctypes.c_void_p()
        if self._oleacc.AccessibleObjectFromWindow(hwnd, 0xFFFFFFFC, ctypes.byref(self._iid),
                                                   ctypes.byref(client)) < 0 or not client:
            return
        name = ctypes.c_void_p()
        try:
            self._call(client, 10, [_Variant, ctypes.POINTER(ctypes.c_void_p)],
                       _Variant(vt=self._VT_I4), ctypes.byref(name))
        finally:
            if name:
                oleaut32 = ctypes.WinDLL("oleaut32")
                oleaut32.SysFreeString.argtypes, oleaut32.SysFreeString.restype = [ctypes.c_void_p], None
                oleaut32.SysFreeString(name)
            self._release(client)

    def _location(self, accessible, child):
        ctypes = self._ctypes
        left, top, width, height = (ctypes.c_long() for _ in range(4))
        variant = _Variant(vt=self._VT_I4)
        variant.value.lVal = child
        self._call(accessible, 22, [ctypes.POINTER(ctypes.c_long)] * 4 + [_Variant],
                   ctypes.byref(left), ctypes.byref(top), ctypes.byref(width), ctypes.byref(height), variant)
        return self._rect_cls(left.value, top.value, width.value, height.value)

    def _query(self, dispatch):
        """IDispatch 换成 IAccessible，并释放传入的 IDispatch。"""
        ctypes = self._ctypes
        accessible = ctypes.c_void_p()
        try:
            self._call(dispatch, 0, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                       ctypes.byref(self._iid), ctypes.byref(accessible))
        finally:
            self._release(dispatch)
        return accessible

    def _drop_deep(self):
        if self._deep is not None:
            self._release(self._deep[0])
            self._deep = None

    @property
    def has_parents(self):
        return self._deep is not None

    def ancestors(self, interrupted, first_parent=None):
        """沿上次点命中最深对象的 accParent 走到窗口，返回补全后的路径（由外到内）。

        矩形相同不代表是同一个对象（包装层常和子元素一样大），只在到达窗口或越界时停。
        interrupted() 为真时放弃并返回 None；没有可补的对象也返回 None。
        """
        if self._deep is None:
            return None
        node, x, y, stop, key, rects = self._deep
        ctypes = self._ctypes
        found, current, complete = [], node, True
        try:
            for _ in range(self._MAX_DEPTH):
                if interrupted():
                    return None
                parent = ctypes.c_void_p()
                self._call(current, 7, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(parent))
                if not parent:
                    break
                accessible = self._query(parent)
                if current is not node:
                    self._release(current)
                current = accessible
                if not current:
                    break
                rect = self._location(current, 0)
                if rect == stop or not rect.contains(x, y):
                    break
                found.append(rect)
                if first_parent and rect.contains(rects[-1]) and not _same_box(rect, rects[-1]):
                    # 更外层可能还要多次跨进程查询，第一档不必等待全部完成。
                    first_parent([rect, rects[-1]])
                    first_parent = None
        except OSError:
            complete = False  # 某层取父对象失败：先用已经补到的祖先，下次再重试。
        finally:
            if current is not node:
                self._release(current)
            self._drop_deep()
        # 静止重查直接复用整条缓存，不能把只包含鼠标、不包含叶子的伪父框排成新叶子。
        unique = dict.fromkeys(r.getRect() for r in found + rects if r.contains(rects[-1]))
        full = sorted((self._rect_cls(*r) for r in unique), key=lambda r: r.width() * r.height(), reverse=True)
        self._walks[key] = (full, complete)
        return full

    def _role(self, accessible, child):
        item, role = _Variant(vt=self._VT_I4), _Variant()
        item.value.lVal = child
        try:
            self._call(accessible, 13, [_Variant, ctypes.POINTER(_Variant)], item, ctypes.byref(role))
        except OSError:
            return None
        if role.vt == self._VT_I4:
            return role.value.lVal
        ctypes.windll.oleaut32.VariantClear(ctypes.byref(role))
        return None

    def _descend(self, root, x, y):
        """逐层 accHitTest，简单子项另记编号供最终胜出的路径读取角色。"""
        ctypes = self._ctypes
        accessible, rects, child_id = root, [], 0
        try:
            for _ in range(self._MAX_DEPTH):
                if self.interrupted():
                    break
                variant = _Variant()
                self._call(accessible, 24, [ctypes.c_long, ctypes.c_long, ctypes.POINTER(_Variant)],
                           x, y, ctypes.byref(variant))
                if variant.vt == self._VT_DISPATCH and variant.value.pointer:
                    child = self._query(variant.value.pointer)
                    if not child:
                        break
                    try:
                        rect = self._location(child, 0)
                    except OSError:
                        self._release(child)
                        raise
                    if not rect.contains(x, y):
                        self._release(child)
                        break
                    if accessible is not root:
                        self._release(accessible)
                    accessible = child
                    rects.append(rect)
                elif variant.vt == self._VT_I4 and variant.value.lVal != 0:
                    rect = self._location(accessible, variant.value.lVal)
                    if rect.contains(x, y):
                        child_id = variant.value.lVal
                        rects.append(rect)
                    break
                else:
                    break
        except OSError:
            # 某层不支持命中或定位：保留已经得到的外层路径。
            if accessible is not root:
                self._release(accessible)
            return None, rects, True, 0
        return (None if accessible is root else accessible), rects, False, child_id

    def _prefer_uia(self, path, hits, window, preferred, browser, role):
        if not hits:
            return True
        leaf = hits[-1]
        if self._uia.overlap:
            # 同层重叠以窗口自身的 accHitTest 为准。整窗、客户区和文档外壳没有给出具体目标。
            if leaf == path[-1] or role in (None, 9, 10, 15) or leaf == window:
                return True
            # 控件装饰仍归所属按钮，避免单独截到按钮里的图标或标签。
            return self.control is not None and self.control.contains(leaf) and role in (40, 41)
        if preferred:
            return _area(path[-1]) < _area(leaf)
        coarse = _shallow(hits, window) or (browser and _area(leaf) * 2 >= _area(window))
        return coarse and not self.weak and _area(path[-1]) < _area(leaf)

    def hit_path(self, hwnd, x, y):
        """由外到内返回 accHitTest 逐层命中的控件矩形（物理像素），跳过的层由 ancestors() 补。"""
        self._drop_deep()
        self.one_off = False
        self.cells = ()
        self.control = None
        self.weak = False
        self.siblings = ()
        if not self._responsive(hwnd) or self.interrupted():
            return []
        browser = self._is_browser(hwnd)
        if browser and hwnd not in self._woken:
            self._wake(hwnd, (x, y))
        render = self._front_render(hwnd, x, y)
        if render is not None:
            if not self._child_responsive(render):
                return []
            hwnd = render
        preferred = render is not None or self._uses_uia(hwnd)
        # 控件很小也可能在弹层后方。先查缓存的可见分支，明确的前层不再与背景比面积。
        path = self._uia_path(hwnd, x, y)
        if self.interrupted() or (path and self._uia.foreground):
            return path
        overlap = bool(path and self._uia.overlap)
        if overlap and not self.cells and len(self._uia.overlap) == 2:
            self.siblings = self._uia.overlap
        if preferred and path and not self.weak and not overlap:
            return path
        entry = self._root(hwnd)
        if entry is None:
            return path
        root, root_rect = entry
        deep, rects, failed, child_id = self._descend(root, x, y)
        if failed and not rects:
            self._release(self._roots.pop(hwnd)[0])
            return path
        coarse = not rects or _area(rects[-1]) * 2 >= _area(root_rect)
        if browser and coarse and not overlap and not self.interrupted():
            again, rects_again, failed_again, again_id = self._descend(root, x, y)
            if not failed_again and rects_again and (not rects or _area(rects_again[-1]) < _area(rects[-1])):
                deep, again, rects, child_id = again, deep, rects_again, again_id
                failed = False
            if again is not None:
                self._release(again)
        role = None
        if (overlap or self.check_role) and rects and not failed and not self.interrupted():
            role = self._role(deep or root, child_id)
        if path and self._prefer_uia(path, rects, root_rect, preferred, browser, role):
            if deep is not None:
                self._release(deep)
            return path
        self.cells = ()
        self.control = rects[-1] if role in {2, 3, 11, 12, 43, 56, 57, 58, 62} else None
        self.weak = False
        if deep is not None:
            key = (hwnd, tuple(r.getRect() for r in rects))
            walk = self._walks.get(key)
            if walk is None or not walk[1]:
                self._deep, deep = (deep, x, y, root_rect, key, list(rects)), None
            if walk is not None:
                # 补过父链的元素直接给已知的完整路径，静止刷新时不会先退回短路径、丢掉滚轮选中的层。
                rects = walk[0]
            if deep is not None:
                self._release(deep)
        return rects


class _UiaTree:
    """UIA 逐层找含鼠标的子元素，子元素、矩形和控件类型每个节点只取一次。

    不用 ElementFromPoint：它按屏幕找最上层窗口，截图时会命中我们自己的遮罩。
    截图期间画面是冻结的，取过的子元素在整个会话里都有效；Excel 表格区一次取回所有可见单元格的矩形。
    虚表（UIAutomationClient.h）：IUIAutomation ElementFromHandle 6、CreateCacheRequest 20、
    CreateTrueCondition 21；CacheRequest AddProperty 3；Element FindAllBuildCache 8、
    CachedControlType 53、CachedIsOffscreen 70、CachedBoundingRectangle 75；ElementArray Length 3、GetElement 4。
    """

    _CLSID = "ff48dba4-60ef-4201-aa87-54103eef594e"
    _IID = "30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"
    _BOUNDING_RECTANGLE, _CONTROL_TYPE = 30001, 30003
    _IS_OFFSCREEN, _IS_DIALOG = 30022, 30174
    _WINDOW = 50032
    _CONTAINERS = frozenset({0, 50025, 50026, 50030, 50032, 50033})
    _ACTIONS = frozenset({50000, 50009, 50010, 50011, 50014, 50031})
    _rect_cls = _Rect
    interrupted = staticmethod(lambda: False)
    _DATA_ITEM = 50029  # Excel 单元格 XLSpreadsheetCell
    _CHILDREN = 2  # TreeScope_Children

    def __init__(self, call, release, ole32):
        from uuid import UUID
        self._call, self._release = call, release
        self._automation = ctypes.c_void_p()
        clsid = (ctypes.c_byte * 16).from_buffer_copy(UUID(self._CLSID).bytes_le)
        iid = (ctypes.c_byte * 16).from_buffer_copy(UUID(self._IID).bytes_le)
        ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(self._automation))
        self._request, self._condition = ctypes.c_void_p(), ctypes.c_void_p()
        call(self._automation, 20, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(self._request))
        call(self._request, 3, [ctypes.c_int], self._BOUNDING_RECTANGLE)
        call(self._request, 3, [ctypes.c_int], self._CONTROL_TYPE)
        call(self._request, 3, [ctypes.c_int], self._IS_OFFSCREEN)
        call(self._request, 3, [ctypes.c_int], self._IS_DIALOG)
        call(self._automation, 21, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(self._condition))
        self._roots = {}  # hwnd -> 窗口元素
        self._children = {}  # 元素地址 -> [(子元素, 矩形)]
        self._empty_at = {}  # 元素地址 -> 上次取到 0 个子元素的时间
        self._types = {}  # 元素地址 -> 控件类型
        self._dialogs = {}
        self._offscreen = set()
        self._cell_groups = {}
        self._wide = {}

    def path(self, hwnd, x, y):
        """由外到内返回含鼠标的元素矩形，取最内层最小的一条路径。"""
        self.control = None
        self.big_fetch = False
        self.overlap = ()
        self.foreground = False
        self._budget = _UIA_VISITS
        self._leaf = None  # (父元素, 最内层元素)
        return self._best(self._root(hwnd), x, y, _Accessibility._MAX_DEPTH)[0]

    def _best(self, node, x, y, depth):
        """node 之下含鼠标的最深一串矩形，以及它是否落在实际控件上。"""
        if depth <= 0 or self._budget <= 0 or self.interrupted():
            return [], False
        self._budget -= 1
        children = self._kids(node)
        inside, wrappers = [], []
        if node.value in self._wide:
            index, wrappers = self._wide[node.value]
            children = [children[i] for i in index.indices(x, y)]
        for child, rect in children:
            if child.value in self._offscreen:
                continue
            if _valid_rect(rect, x, y, _MIN_ELEMENT):
                inside.append((child, rect))
            elif rect.isEmpty() and self._types[child.value] in self._CONTAINERS:
                wrappers.append((child, rect))

        def priority(item):
            kind = self._types[item[0].value]
            return kind not in self._ACTIONS, kind != self._DATA_ITEM, _area(item[1])

        inside.sort(key=priority)
        if len(inside) > 1:
            self.overlap = tuple(rect for _, rect in inside)
        # 显式弹层优先于普通子窗口，MSAA 仍可能命中下层控件。
        front = next(((c, r) for c, r in inside
                      if self._types[c.value] in self._CONTAINERS and self._is_dialog(c)), None)
        if front is None and len(inside) > 1:
            front = next(((c, r) for c, r in inside if self._types[c.value] == self._WINDOW), None)
        if front is not None:
            child, rect = front
            self.foreground = True
            below, solid = self._best(child, x, y, depth - 1)
            if not solid:
                self._leaf = (node, child)
                return [rect], True
            return [rect] + below, True
        fallback = []
        for child, rect in inside + wrappers:
            if self._budget <= 0 or self.interrupted():
                break
            below, solid = self._best(child, x, y, depth - 1)
            visible = not rect.isEmpty()
            found = [rect] + below if visible else below
            kind = self._types[child.value]
            # 图标和文字是控件的装饰；独立的嵌套控件仍有自己的命中身份。
            if visible and kind in self._ACTIONS and self.control is None and (
                    not solid or self._types[self._leaf[1].value] in (50006, 50020)):
                self.control = rect
                self._leaf = (node, child)
                return [rect], True
            if visible and kind == self._DATA_ITEM and self.control is None:
                self._leaf = (node, child)
                return [rect], True
            if solid:
                return found, True
            if visible and not below and kind not in self._CONTAINERS:
                self._leaf = (node, child)
                return found, True
            if found and (not fallback or _area(found[-1]) < _area(fallback[-1])):
                fallback = found
        return fallback, False

    def is_cell(self):
        return self._leaf is not None and self._types[self._leaf[1].value] == self._DATA_ITEM

    def cells(self):
        """上次 path() 落在单元格（DataItem）上时，它所在表格区当前取到的所有单元格矩形。"""
        if not self.is_cell():
            return ()
        parent = self._leaf[0]
        if parent.value not in self._cell_groups:
            self._cell_groups[parent.value] = tuple(
                rect for child, rect in self._kids(parent) if self._types[child.value] == self._DATA_ITEM
                and child.value not in self._offscreen and min(rect.width(), rect.height()) >= _MIN_ELEMENT)
        return self._cell_groups[parent.value]

    def _root(self, hwnd):
        element = self._roots.get(hwnd)
        if element is None:
            element = ctypes.c_void_p()
            self._call(self._automation, 6, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                       ctypes.c_void_p(hwnd), ctypes.byref(element))
            self._roots[hwnd] = element
        return element

    def _kids(self, node):
        """node 的 [(子元素, 矩形)]；取过的直接用，取到 0 个的过 _UIA_EMPTY_RETRY_S 再取。

        Chromium/Electron 被唤醒后是异步建树的，刚唤醒时取到的空子元素不能一直当真。
        """
        kids = self._children.get(node.value)
        if kids or (kids is not None and time.monotonic() - self._empty_at[node.value] < _UIA_EMPTY_RETRY_S):
            return kids
        kids = self._fetch(node)
        if kids is None:
            return ()
        self._children[node.value] = kids
        if not kids:
            self._empty_at[node.value] = time.monotonic()
        if len(kids) >= _BIG_FETCH:
            self.big_fetch = True
            wrappers = [(child, rect) for child, rect in kids if child.value not in self._offscreen
                        and rect.isEmpty() and self._types[child.value] in self._CONTAINERS]
            self._wide[node.value] = _WideIndex(tuple(r for _, r in kids)), wrappers
        return kids

    def _fetch(self, node):
        from ctypes import wintypes
        found, kids = ctypes.c_void_p(), []
        kinds, hidden = {}, set()
        self._call(node, 8, [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                   self._CHILDREN, self._condition, self._request, ctypes.byref(found))
        try:
            length = ctypes.c_int()
            if found:
                self._call(found, 3, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(length))
            for index in range(length.value):
                if index % 32 == 0 and self.interrupted():
                    return None
                element, rc = ctypes.c_void_p(), wintypes.RECT()
                self._call(found, 4, [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], index, ctypes.byref(element))
                kids.append((element, None))
                self._call(element, 75, [ctypes.POINTER(wintypes.RECT)], ctypes.byref(rc))
                kids[-1] = (element, self._rect_cls(rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top))
                kinds[element.value] = self._cached_int(element, 53)
                if self._cached_int(element, 70):
                    hidden.add(element.value)
            self._types.update(kinds)
            self._offscreen.update(hidden)
            complete, kids = kids, []
            return complete
        finally:
            # 半批不能进缓存；被新点打断和 COM 失败都要释放已取回的引用。
            for element, _rect in kids:
                self._release(element)
            self._release(found)

    def _is_dialog(self, element):
        if element.value in self._dialogs:
            return self._dialogs[element.value]
        # GetCachedPropertyValue(12) 返回 VARIANT，未实现的属性也可能持有 COM 引用。
        value = _Variant()
        self._call(element, 12, [ctypes.c_int, ctypes.POINTER(_Variant)], self._IS_DIALOG, ctypes.byref(value))
        if value.vt == 11:  # VT_BOOL
            self._dialogs[element.value] = bool(value.value.boolVal)
        else:
            ctypes.windll.oleaut32.VariantClear(ctypes.byref(value))
            self._dialogs[element.value] = False
        return self._dialogs[element.value]

    def _cached_int(self, element, index):
        value = ctypes.c_int()
        try:
            self._call(element, index, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(value))
        except OSError:
            return 0  # 缺类型只作弱候选，缺可见性不推定为隐藏。
        return value.value

    def close(self):
        for kids in self._children.values():
            for element, _rect in kids:
                self._release(element)
        for element in self._roots.values():
            self._release(element)
        for pointer in (self._condition, self._request, self._automation):
            self._release(pointer)
