"""点命中吸附回归：不调用原生 MSAA，也不读取桌面。

1. _Accessibility.hit_path 逐层 accHitTest 的路径、简单子元素、越界停止、引用释放，
   窗口对象同一会话只取一次；浏览器式 accHitTest 直接返回最深元素时，沿 accParent
   补回被跳过的表格、行；
2. RegionDetector 用常驻工作线程查询、信号回传：命中矩形内移动不再查询，
   换控件时保留旧框直到新结果到达（不闪回外层），滚轮能切到父层，慢窗口降级；
3. 静止悬停仍能细化懒加载控件；查询卡死时丢弃线程、拉黑窗口，新线程继续服务，丢弃迟到结果；
4. 查询完成与 UI 超时检查交错时不崩溃、不误判卡死。
用法：QT_QPA_PLATFORM=offscreen python tools/check_snap_hit.py
"""

from pathlib import Path
import ctypes
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QRect, QPoint
from PySide6.QtWidgets import QApplication
import capture.snap as snap


class FakeAccessible(snap._Accessibility):
    """objects: {id: (rect, [子对象 id 或 ("item", 子元素编号, rect)])}，1 是窗口对象。
    deepest=True 模拟 Chrome：accHitTest 跳过中间层，直接返回最深的对象；
    也可给 {对象 id: 它命中时直接返回的对象 id}，只让某一层跳层。
    broken: accLocation 会失败（抛 OSError）的对象 id。failing_parents: 这些对象各有一次 get_accParent 失败。
    browsers: 算作浏览器类程序的窗口 hwnd。cold: 前几次在非窗口对象上的 accHitTest 只返回自己（树还没建好）。
    uia: 走 UIA 的窗口 hwnd，配合 provider._uia 注入假树。"""

    def __init__(self, objects, deepest=False, broken=(), browsers=(), cold=0, uia=()):
        self._ctypes = ctypes
        self._iid = (ctypes.c_byte * 16)()
        self._roots = {}
        self._deep = None
        self._walks = {}
        self._names = {}
        self._woken = set()
        self._child_retry = {}
        self._uia = FakeUiaTree({})  # 默认 UIA 什么也取不到
        self.browser_hwnds = set(browsers)
        self.uia_hwnds = set(uia)
        self.widgets = {}  # hwnd -> Chromium 网页内容子窗口
        self.processes = {}  # hwnd -> 进程名
        self.cold = cold
        self.name_calls = 0
        self._com_owned = False
        self.objects = objects
        self.deepest = deepest
        self.broken = set(broken)
        self.parents = {c: node for node, (_rect, children) in objects.items()
                        for c in children if not isinstance(c, tuple)}
        self.released = []
        self.acquired = []
        self.calls = 0
        self.parent_calls = 0
        self.failing_parents = []
        self.opened = 0
        fake = self

        class User32:
            @staticmethod
            def ScreenToClient(*_args):
                return True

            @staticmethod
            def ChildWindowFromPointEx(hwnd, *_args):
                return next((w for w in reversed(fake.widgets.get(hwnd, ())) if User32.IsWindowVisible(w)), hwnd)

            @staticmethod
            def IsWindowVisible(_hwnd):
                return True

            @staticmethod
            def SendMessageTimeoutW(*_args):
                return 1

            @staticmethod
            def GetWindowRect(hwnd, out):
                out._obj.right, out._obj.bottom = WINDOW.width(), WINDOW.height()
                return 1

        class OleAcc:
            @staticmethod
            def AccessibleObjectFromWindow(_hwnd, _id, _iid, out):
                fake.opened += 1
                fake.acquired.append(1)
                out._obj.value = 1
                return 0

        self._user32, self._oleacc = User32(), OleAcc()

    def _is_browser(self, hwnd):
        return hwnd in self.browser_hwnds

    def _class(self, hwnd):
        return "Chrome_RenderWidgetHostHWND" if any(hwnd in group for group in self.widgets.values()) else ""

    def _render_widgets(self, hwnd, point=None):
        return self.widgets.get(hwnd, [])

    def _process(self, hwnd):
        return self.processes.get(hwnd, "")

    def _uses_uia(self, hwnd):
        return hwnd in self.uia_hwnds

    @staticmethod
    def _id(pointer):
        return pointer.value if isinstance(pointer, ctypes.c_void_p) else pointer

    def _call(self, pointer, index, argtypes, *args):
        node = self._id(pointer)
        if index == 24:  # accHitTest
            self.calls += 1
            x, y, variant = args[0], args[1], args[2]._obj
            if self.cold and node != 1:
                self.cold -= 1
                variant.vt, variant.value.lVal = snap._Accessibility._VT_I4, 0
                return 0
            for child in self.objects[node][1]:
                if isinstance(child, tuple):
                    if child[2].contains(x, y):
                        variant.vt, variant.value.lVal = snap._Accessibility._VT_I4, child[1]
                        return 0
                elif self.objects[child][0].contains(x, y):
                    if isinstance(self.deepest, dict) and node in self.deepest:
                        child = self.deepest[node]
                    while self.deepest is True and self.objects[child][1]:
                        inner = next((c for c in self.objects[child][1] if not isinstance(c, tuple)
                                      and self.objects[c][0].contains(x, y)), None)
                        if inner is None:
                            break
                        child = inner
                    # 返回 IDispatch：用 1000+id 区分，QueryInterface 后换回真正的对象 id。
                    variant.vt, variant.value.pointer = snap._Accessibility._VT_DISPATCH, 1000 + child
                    self.acquired.append(1000 + child)
                    return 0
            variant.vt, variant.value.lVal = snap._Accessibility._VT_I4, 0
            return 0
        if index == 7:  # get_accParent
            self.parent_calls += 1
            if node in self.failing_parents:
                self.failing_parents.remove(node)
                raise OSError(-2147467259, "E_FAIL")
            parent = self.parents.get(node)
            args[0]._obj.value = None if parent is None else 1000 + parent
            if parent is not None:
                self.acquired.append(1000 + parent)
            return 0
        if index == 13:  # get_accRole
            args[1]._obj.vt, args[1]._obj.value.lVal = 3, 43
            return 0
        if index == 10:  # get_accName
            self.name_calls += 1
            return 0
        if index == 0:  # QueryInterface
            args[1]._obj.value = node - 1000
            self.acquired.append(node - 1000)
            return 0
        if index == 22:  # accLocation
            if node in self.broken:
                raise OSError(-2147467259, "E_FAIL")  # 真实 _call 把负 HRESULT 转成 OSError
            child = args[4].value.lVal
            rect = self.objects[node][0] if child == 0 else next(
                c[2] for c in self.objects[node][1] if isinstance(c, tuple) and c[1] == child)
            for slot, value in zip(args[:4], (rect.x(), rect.y(), rect.width(), rect.height())):
                slot._obj.value = value
            return 0
        if index == 2:
            self.released.append(node)
            return 0
        raise AssertionError(f"unexpected vtable index {index}")


WINDOW = QRect(0, 0, 800, 600)
TOOLBAR = QRect(0, 0, 800, 40)
TAB = QRect(10, 4, 120, 32)
CLOSE = QRect(110, 12, 14, 14)  # 标签页关闭按钮这类小控件
NEXT_TAB = QRect(140, 4, 120, 32)
BODY = QRect(0, 40, 800, 560)


def tree():
    return {1: (WINDOW, [2, 5]), 2: (TOOLBAR, [3, 4]), 3: (TAB, [("item", 1, CLOSE)]),
            4: (NEXT_TAB, []), 5: (BODY, [])}


TABLE = QRect(100, 100, 400, 200)
ROW = QRect(100, 140, 400, 40)
CELL = QRect(200, 140, 100, 40)
TEXT = QRect(210, 150, 60, 20)


def page():
    """网页：窗口 → 正文 → 表格 → 行 → 单元格 → 文字。"""
    return {1: (WINDOW, [5]), 5: (BODY, [6]), 6: (TABLE, [7]), 7: (ROW, [8]), 8: (CELL, [9]), 9: (TEXT, [])}


class FakeUser32:
    cursor = (0, 0)
    foreground = 0

    @staticmethod
    def IsWindow(_hwnd):
        return True

    IsWindowVisible = IsWindow

    @classmethod
    def GetCursorPos(cls, point):
        point._obj.x, point._obj.y = cls.cursor
        return 1

    @classmethod
    def GetForegroundWindow(cls):
        return cls.foreground

    @staticmethod
    def GetAncestor(hwnd, _flags):
        return hwnd


def settle(app, detector):
    """等工作线程空闲、信号送达。"""
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        app.processEvents()
        worker = detector._worker
        if worker is None or (worker._pending is None and worker.busy is None):
            time.sleep(0.02)
            app.processEvents()
            return


def full_path(provider, x, y):
    """两段合起来：点命中，再补祖先（与工作线程的顺序一致）。"""
    rects = provider.hit_path(1, x, y)
    return provider.ancestors(lambda: False) or rects


def check_hit_path():
    provider = FakeAccessible(tree())
    assert full_path(provider, 115, 18) == [TOOLBAR, TAB, CLOSE]
    assert full_path(provider, 400, 300) == [BODY]
    assert provider.opened == 1, "同一窗口的 IAccessible 应只取一次"
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    full = [BODY, TABLE, ROW, CELL, TEXT]
    provider = FakeAccessible(page(), deepest=True)
    assert provider.hit_path(1, 220, 155) == [TEXT], "第一段只做点命中，不等补祖先"
    assert provider.ancestors(lambda: False) == full
    parents = provider.parent_calls
    assert full_path(provider, 220, 155) == full
    assert provider.parent_calls == parents, "同一元素补过祖先后应直接用缓存"
    assert provider.hit_path(1, 220, 155) == full, "补过父链的元素第一段就给完整路径，静止刷新不退回短路径"
    provider.hit_path(1, 285, 175)
    assert provider.ancestors(lambda: True) is None, "有新请求时应放弃补祖先"
    assert full_path(provider, 50, 400) == [BODY]
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # 只有窗口一层跳到单元格，单元格往下正常逐层命中：单元格之上的行、表格也要补回。
    provider = FakeAccessible(page(), deepest={1: 8})
    assert provider.hit_path(1, 220, 155) == [CELL, TEXT]
    assert provider.ancestors(lambda: False) == full
    # 取父对象偶发失败：这次先用已有路径，不缓存，下次重试能补全。
    provider = FakeAccessible(page(), deepest=True)
    provider.failing_parents = [9]
    assert full_path(provider, 220, 155) == [TEXT]
    assert full_path(provider, 220, 155) == full, "补链失败后应重试"
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # 单元格和文字之间有一层同样大小的包装：不能因为矩形重复就停止向上。
    wrapped = page()
    wrapped[8], wrapped[10] = (CELL, [10]), (TEXT, [9])
    provider = FakeAccessible(wrapped, deepest=True)
    assert full_path(provider, 220, 155) == full
    provider.hit_path(1, 220, 155)  # 留一个未补的对象，close 也要释放
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # 最深对象取位置失败：保留已有路径，也不能漏放它的引用。
    provider = FakeAccessible(page(), deepest=True, broken={9})
    for _ in range(20):
        full_path(provider, 220, 155)
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # 浏览器类程序第一次命中只给大容器（树还没建好）：同一点再查一次，取更小的。
    provider = FakeAccessible(page(), browsers={1}, cold=1)
    assert provider.hit_path(1, 220, 155) == [BODY, TABLE, ROW, CELL, TEXT]
    provider = FakeAccessible(page(), cold=1)
    assert provider.hit_path(1, 220, 155) == [BODY], "非浏览器不做二次命中"
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    provider = FakeAccessible(page(), browsers={1})
    assert provider.hit_path(1, 220, 155) == [BODY, TABLE, ROW, CELL, TEXT]
    # 首次粗命中仍须细化（上方 cold=1）；已命中细目标时不再每点双查。
    calls = provider.calls
    assert provider.hit_path(1, 221, 155) == [BODY, TABLE, ROW, CELL, TEXT]
    assert provider.calls == calls + 6, "稳定的细目标只需逐层查一次"
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # 预热：建好窗口对象；浏览器再取一次客户区名字唤醒无障碍树。
    provider = FakeAccessible(page())
    provider.warm(1, None)
    assert provider.opened == 1 and provider.name_calls == 0
    provider = FakeAccessible(page(), browsers={1})
    provider.warm(1, None)
    assert provider.opened == 2 and provider.name_calls == 1, (provider.opened, provider.name_calls)
    provider.hit_path(1, 220, 155)
    assert provider.opened == 2, "预热过的窗口对象应复用"
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    print("PASS: hit_path descends window → toolbar → tab → close button; ancestors() recovers skipped table/row, "
          "caches the walk, stops on a new request, releases every reference")


def check_two_phase():
    """浏览器式跳层：先发点命中结果出框，停住后再发补全路径，滚轮能切到整张表格。"""
    app = QApplication.instance() or QApplication([])
    provider = FakeAccessible(page(), deepest=True)
    original = (snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows)
    snap._IS_WIN, snap._win32_api, snap._try_init_msaa = True, FakeUser32, lambda: provider
    snap._snapshot_windows = lambda _ignored: [(7, WINDOW)]
    detectors = []

    def start():
        detector = snap.RegionDetector(only_window=False)
        detectors.append(detector)
        results = []
        detector.regionDetected.connect(results.append)
        return detector, results

    try:
        detector, results = start()
        detector.detect(QPoint(220, 155))
        settle(app, detector)
        assert results[-1] == TEXT, results
        for expected in (CELL, ROW, TABLE, BODY):
            detector.step_level(1)
            assert results[-1] == expected, (expected, results)
        assert (7, WINDOW.getRect()) not in detector._slow
        print("PASS: two-phase query shows the hit first, then the wheel reaches the whole table")
        # 补链还没回来时保留一档意图，不能把临时的整窗当作相邻父级。
        provider = FakeAccessible(page(), deepest=True)
        gate = threading.Event()
        walk = provider.ancestors
        provider.ancestors = lambda interrupted, first: (gate.wait(3), walk(interrupted, first))[1]
        detector, results = start()
        detector.detect(QPoint(220, 155))
        deadline = time.monotonic() + 3
        while results[-1] != TEXT and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert results[-1] == TEXT, results
        detector.step_level(1)
        assert results[-1] == TEXT, results
        gate.set()
        settle(app, detector)
        assert detector._chain[-1] == WINDOW and len(detector._chain) == 6, detector._chain
        assert results[-1] == CELL and WINDOW not in results[results.index(TEXT):], results
        detector.step_level(-1)
        assert results[-1] == TEXT, results
        detector.shutdown()
        # 补链中途失败，滚轮选中单元格；静止到期自动重试时仍选中单元格，不能先退成整窗。
        provider = FakeAccessible(page(), deepest=True)
        provider.failing_parents = [8]
        detector, results = start()
        detector.detect(QPoint(220, 155))
        settle(app, detector)
        assert detector._chain == [TEXT, CELL, WINDOW], detector._chain
        detector.step_level(1)
        assert results[-1] == CELL, results
        count = len(results)
        deadline = time.monotonic() + snap._HIT_REUSE_S + 1
        while len(detector._chain) < 6 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        settle(app, detector)
        assert len(detector._chain) == 6, detector._chain
        assert set(results[count:]) <= {CELL}, ("自动重试不应改变已选层级", results[count:])
        assert results[-1] == CELL, results
        print("PASS: completing the chain keeps the level the wheel already selected, also across a retried walk")
    finally:
        for detector in detectors:
            detector.shutdown()
        snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows = original


def check_detector():
    app = QApplication.instance() or QApplication([])
    from capture import ScreenManager
    manager = ScreenManager.instance()
    provider = FakeAccessible(tree())
    original = (snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows)
    snap._IS_WIN, snap._win32_api, snap._try_init_msaa = True, FakeUser32, lambda: provider
    snap._snapshot_windows = lambda _ignored: [(7, WINDOW)]
    detector = snap.RegionDetector(only_window=False)
    # 离屏平台单屏、原点 (0,0)、DPR 1：逻辑坐标即物理坐标。
    assert manager.logical_to_physical(QPoint(115, 18), manager.screen_at(QPoint(0, 0))) == QPoint(115, 18)
    results = []
    detector.regionDetected.connect(results.append)
    try:
        detector.detect(QPoint(115, 18))
        assert results == [WINDOW], "刚进入窗口先框整个窗口"
        settle(app, detector)
        assert results[-1] == CLOSE, results
        calls = provider.calls
        detector.detect(QPoint(115, 18))
        settle(app, detector)
        assert provider.calls == calls, "停在同一点、结果未过期时不应再查询"
        count = len(results)
        detector.detect(QPoint(117, 20))
        assert results[-1] == CLOSE and WINDOW not in results[count:], "框内移动先沿用旧框"
        settle(app, detector)
        assert provider.calls > calls, "框内移动也要重查（大容器里的按钮）"
        assert results[-1] == CLOSE, results
        detector.step_level(1)
        assert results[-1] == TAB, results
        detector.step_level(1)
        assert results[-1] == TOOLBAR, results
        detector.step_level(-2)
        assert results[-1] == CLOSE, results
        count = len(results)
        detector.detect(QPoint(200, 18))
        assert len(results) == count, "等结果时应保留旧框，不先退回外层"
        settle(app, detector)
        assert results[count:] == [NEXT_TAB], results[count:]
        detector.detect(QPoint(400, 300))
        settle(app, detector)
        assert results[-1] == BODY, results
        assert WINDOW not in results[1:], "换控件时不应闪回整个窗口"
        key = (7, WINDOW.getRect())
        detector._hits.clear()
        original_hit = provider.hit_path
        provider.hit_path = lambda *a: (time.sleep(0.35), original_hit(*a))[1]
        detector.detect(QPoint(115, 18))
        settle(app, detector)
        assert key in detector._slow, "超过 300ms 的窗口应限制新请求频率"
        assert results[-1] == CLOSE, "慢但准确的命中不能撤回整窗"
        calls = provider.calls
        detector._hits.clear()
        detector.detect(QPoint(400, 300))
        settle(app, detector)
        assert provider.calls == calls, "降级后的窗口不再点命中"
        assert results[-1] == WINDOW, results
        detector._cells[key], detector._shown_key = (QRect(100, 100, 72, 19), QRect(172, 100, 72, 19)), key
        assert detector.cells_at(QPoint(180, 110)) == detector._cells[key]
        assert detector.cells_at(QPoint(400, 300)) == (), "不在单元格上不给网格"
        # 异点空包不是覆盖证据；只有当前查询命中的覆盖控件才应清掉旧网格。
        stale = snap._Request(detector._token, key, (180, 110), detector._sequence)
        detector._on_result(snap._Result(stale, [], 350))
        assert detector.cells_at(QPoint(180, 110)) == detector._cells[key]
        detector._slow.clear()
        provider.hit_path = original_hit
        detector.detect(QPoint(180, 110))
        settle(app, detector)
        assert detector.cells_at(QPoint(180, 110)) == (), "命中覆盖单元格的其他控件后丢弃旧网格"
        print("PASS: detector keeps valid slow hits, limits repeat queries and rejects stale empty results")
    finally:
        detector.shutdown()
        snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows = original


def check_hung_query():
    """点命中卡死：丢弃那条线程并拉黑窗口，新线程服务别的窗口，迟到结果被丢弃。"""
    import threading
    app = QApplication.instance() or QApplication([])
    release = threading.Event()
    other = QRect(0, 620, 400, 150)  # 离屏屏幕 800×800，放在 WINDOW 下方
    seen = []

    class Hanging:
        one_off, cells = False, ()

        def hit_path(self, hwnd, x, y):
            seen.append(hwnd)
            if hwnd == 7:
                release.wait(5)
            return [TOOLBAR] if hwnd == 7 else []

        def ancestors(self, _interrupted):
            return None

        def warm(self, _hwnd, _cursor):
            pass

        def close(self):
            pass

    original = (snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows, snap._HUNG_S)
    snap._IS_WIN, snap._win32_api, snap._HUNG_S = True, FakeUser32, 0.3
    snap._try_init_msaa = Hanging
    snap._snapshot_windows = lambda _ignored: [(7, WINDOW), (8, other)]
    detector = snap.RegionDetector(only_window=False)
    results = []
    detector.regionDetected.connect(results.append)
    try:
        detector.detect(QPoint(115, 18))
        deadline = time.monotonic() + 1
        while 7 not in seen and time.monotonic() < deadline:
            app.processEvents()
        key = (7, WINDOW.getRect())
        detector._hits[key] = (TAB, [TOOLBAR, TAB], time.monotonic() - snap._HIT_REUSE_S, None)
        detector._show(key, 115, 18)
        time.sleep(0.35)
        hung = detector._worker
        app.processEvents()
        assert snap._hung(7), "卡住超过阈值的窗口应改用窗口吸附"
        assert detector._worker is None and snap._abandoned == 1
        assert results[-1] == WINDOW
        point = QPoint(116, 18)
        assert detector.press(point, point, app.primaryScreen()) == WINDOW
        assert detector._worker is None
        detector.detect(QPoint(100, 650))
        deadline = time.monotonic() + 2
        while 8 not in seen and time.monotonic() < deadline:
            app.processEvents()
        assert 8 in seen and detector._worker is not hung, "卡死线程不应占住后续查询"
        release.set()
        deadline = time.monotonic() + 2
        while snap._abandoned and time.monotonic() < deadline:
            app.processEvents()
        assert snap._abandoned == 0, "卡死线程返回后应归还计数"
        app.processEvents()
        assert TOOLBAR not in results, "被丢弃线程的迟到结果不应发布"
        print("PASS: hung point query abandons its thread, demotes its window, serves other windows and drops the late result")
    finally:
        release.set()
        detector.shutdown()
        snap._hung_hwnds.pop(7, None)
        snap._IS_WIN, snap._try_init_msaa, snap._win32_api, snap._snapshot_windows, snap._HUNG_S = original


def check_stationary_refinement():
    """首查只得到外层，之后不再发鼠标事件，也应按缓存时限查询到内层。"""
    from PySide6.QtTest import QTest
    app = QApplication.instance() or QApplication([])
    calls = []

    class LazyProvider:
        one_off, cells = False, ()

        def hit_path(self, *_args):
            calls.append(time.monotonic())
            return [TOOLBAR] if len(calls) == 1 else [TOOLBAR, TAB, CLOSE]

        def ancestors(self, _interrupted):
            return None

        def warm(self, _hwnd, _cursor):
            pass

        def close(self):
            pass

    with patch.object(snap, "_IS_WIN", True), \
            patch.object(snap, "_win32_api", FakeUser32), \
            patch.object(snap, "_snapshot_windows", return_value=[(7, WINDOW)]), \
            patch.object(snap, "_try_init_msaa", LazyProvider):
        detector = snap.RegionDetector(only_window=False)
        results = []
        detector.regionDetected.connect(results.append)
        try:
            detector.detect(QPoint(115, 18))
            settle(app, detector)
            assert results[-1] == TOOLBAR
            QTest.qWait(250)
            assert len(calls) == 1, "缓存未到期不应重复查询"
            QTest.qWait(1200)
            settle(app, detector)
            assert len(calls) >= 2 and results[-1] == CLOSE, \
                f"静止悬停未细化：queries={len(calls)}, results={results}"
            detector.shutdown()
            count = len(calls)
            QTest.qWait(1200)
            assert len(calls) == count, "退出后不能继续定时查询"
        finally:
            detector.shutdown()
    print("PASS: stationary hover refines a lazy accessibility tree and stops refreshing on shutdown")


def check_completion_during_timeout_check():
    """精确安排查询在 UI 读取超时时钟时结束，复现 busy 被清空的竞态。"""
    import threading
    app = QApplication.instance() or QApplication([])
    entered, release = threading.Event(), threading.Event()

    class Provider:
        one_off, cells = False, ()

        def hit_path(self, *_args):
            entered.set()
            release.wait(3)
            return [TOOLBAR]

        def ancestors(self, _interrupted):
            return None

        def warm(self, _hwnd, _cursor):
            pass

        def close(self):
            pass

    with patch.object(snap, "_try_init_msaa", Provider):
        detector = snap.RegionDetector(only_window=False)
        key = (70, WINDOW.getRect())
        detector._request(key, 70, 115, 18)
        worker = detector._worker
        assert entered.wait(1)
        clock = time.monotonic

        def complete():
            release.set()
            deadline = clock() + 1
            while worker.busy is not None and clock() < deadline:
                time.sleep(0.001)
            assert worker.busy is None, "后台查询没有按预期完成"
            return clock()

        try:
            with patch.object(snap.time, "monotonic", side_effect=complete):
                detector._request(key, 70, 116, 18)
            assert not snap._hung(70), "已完成的查询不能被判为卡死"
            settle(app, detector)
        finally:
            release.set()
            detector.shutdown()
    print("PASS: query completion during timeout checking neither crashes nor blacklists the window")


class FakeUiaTree(snap._UiaTree):
    """tree: {节点: [(子节点, 矩形)]}，记录每个节点取子元素的次数。types: {节点: 控件类型}，默认按钮。"""

    def __init__(self, tree, types=None):
        self.tree, self.fetched, self.closed, self.big_fetch = tree, [], False, False
        self._children, self._empty_at, self._types = {}, {}, dict(types or {})
        self._dialogs, self.dialogs, self.dialog_reads = {}, set(), []
        self._offscreen = set()
        self._cell_groups = {}
        self._wide = {}

    def _root(self, _hwnd):
        return SimpleNamespace(value="window")

    def _call(self, node, index, types, prop, out):
        assert index == 12 and prop == self._IS_DIALOG
        self.dialog_reads.append(node.value)
        out._obj.vt = 11
        out._obj.value.boolVal = -1 if node.value in self.dialogs else 0

    def _fetch(self, node):
        self.fetched.append(node.value)
        for name, _rect in self.tree.get(node.value, []):
            self._types.setdefault(name, 50000)
        return [(SimpleNamespace(value=name), rect) for name, rect in self.tree.get(node.value, [])]

    def close(self):
        self.closed = True


def check_uia_dead_ends():
    """最小的含鼠标子元素是空容器时换路：任务栏图标在等宽的子元素下面；Chromium 刚唤醒取到的空结果会重取。"""
    pane = 50033
    bar, legacy, bridge = QRect(0, 1392, 2560, 48), QRect(55, 1392, 220, 48), QRect(0, 1392, 2560, 48)
    icon, tray_icon = QRect(116, 1392, 44, 48), QRect(2400, 1392, 24, 48)
    tree = {"window": [("bar", bar), ("legacy", legacy), ("tray", QRect(2271, 1392, 289, 48))],
            "bar": [("bridge", bridge)],
            "bridge": [("icon", icon), ("tray_icon", tray_icon)]}
    types = {"bar": pane, "legacy": pane, "tray": pane, "bridge": pane}
    uia = FakeUiaTree(tree, types)
    assert uia.path(1, 138, 1416) == [bar, bridge, icon], uia.path(1, 138, 1416)
    assert uia.path(1, 2410, 1416) == [bar, bridge, tray_icon], uia.path(1, 2410, 1416)
    assert uia.path(1, 60, 1416) == [legacy], "都只到空容器时取最小的"
    # 实际控件即使没有子元素也直接用，不去翻同层更大的分支（Excel 滚动条压在表格上）。
    uia = FakeUiaTree({"window": [("grid", QRect(0, 0, 800, 500)), ("scroll", QRect(780, 0, 20, 500))],
                       "grid": [("cell", QRect(720, 0, 80, 20))]})
    assert uia.path(1, 790, 10) == [QRect(780, 0, 20, 500)]
    assert "grid" not in uia.fetched, uia.fetched
    # 节点数有上限：很宽的一层全是含鼠标的空容器时不会全部走一遍。
    wide = {"window": [(f"p{i}", QRect(0, 0, 100 + i, 100)) for i in range(200)]}
    uia = FakeUiaTree(wide, {f"p{i}": pane for i in range(200)})
    assert uia.path(1, 50, 50) == [QRect(0, 0, 100, 100)]
    assert len(uia.fetched) == snap._UIA_VISITS, len(uia.fetched)
    # Chromium 唤醒后异步建树：取到 0 个子元素的节点过一会儿再取。
    tree = {"window": [("web", QRect(0, 0, 800, 600))]}
    uia = FakeUiaTree(tree, {"web": pane})
    assert uia.path(1, 20, 60) == [QRect(0, 0, 800, 600)]
    tree["web"] = [("button", QRect(10, 50, 30, 30))]
    assert uia.path(1, 20, 60) == [QRect(0, 0, 800, 600)], "刚取过的空结果先照用"
    # 越过重试边界，避免浮点时间相减后比阈值小一个舍入误差。
    uia._empty_at["web"] -= snap._UIA_EMPTY_RETRY_S + .001
    assert uia.path(1, 20, 60) == [QRect(0, 0, 800, 600), QRect(10, 50, 30, 30)]
    assert uia.fetched.count("web") == 2 and uia.fetched.count("window") == 1, uia.fetched
    print("PASS: UIA descent backs out of empty containers (taskbar groups), keeps leaf controls, "
          "is bounded, and refetches empty children after a delay")


def check_uia():
    """Excel/Word/Zoom 走 UIA：逐层取含鼠标的最小子元素并缓存；UIA 取不到时退回 MSAA。"""
    grid = QRect(0, 100, 800, 500)
    cells = [(f"cell{r}{c}", QRect(c * 72, 100 + r * 19, 72, 19)) for r in range(20) for c in range(11)]
    tree = {"window": [("ribbon", QRect(0, 0, 800, 100)), ("desk", QRect(0, 100, 800, 500))],
            "desk": [("grid", grid), ("scrollbar", QRect(780, 100, 20, 500))],
            "grid": cells}
    uia = FakeUiaTree(tree)
    cell = QRect(72, 119, 72, 19)
    assert uia.path(1, 100, 125) == [QRect(0, 100, 800, 500), grid, cell], uia.path(1, 100, 125)
    assert uia.path(1, 790, 300) == [QRect(0, 100, 800, 500), QRect(780, 100, 20, 500)], "重叠时取最小的"
    assert uia.path(1, 10, 10) == [QRect(0, 0, 800, 100)]
    assert uia.fetched == ["window", "desk", "grid", "cell11", "scrollbar", "ribbon"], uia.fetched
    provider = FakeAccessible(page(), uia={1})
    provider._uia = uia
    assert provider.hit_path(1, 100, 125)[-1] == cell and provider.calls == 0, "走 UIA 时不做 MSAA 点命中"
    assert provider.cells == (), "按格拖选只给 Excel"
    # Excel：命中单元格（DataItem）时带回同一表格区的所有单元格；落在滚动条上时不带。
    excel = FakeAccessible(page(), uia={1})
    excel.processes = {1: "excel.exe"}
    excel._uia = FakeUiaTree(tree, {name: 50029 for name, _rect in cells})
    excel.hit_path(1, 100, 125)
    assert excel.cells == tuple(rect for _name, rect in cells), len(excel.cells)
    excel.hit_path(1, 790, 300)
    assert excel.cells == (), "不在单元格上时不带单元格"
    excel.close()
    assert not provider.one_off, "已缓存的查询照常计入慢窗口判断"
    uia.big_fetch = False
    uia._children.pop("grid")
    provider.hit_path(1, 100, 125)
    assert provider.one_off, "一次取回 220 个单元格算一次性开销"
    # 截图开始预热：沿鼠标位置和窗口中心取好子元素，第一次移进表格区不再有大批量等待。
    provider = FakeAccessible(page(), uia={1})
    provider._uia = FakeUiaTree(tree)
    provider.warm(1, (10, 10))
    assert {"window", "desk", "grid"} <= set(provider._uia.fetched), provider._uia.fetched
    provider.hit_path(1, 100, 125)
    assert not provider.one_off, "预热后首次进入表格区不应再大批量取子元素"
    provider._uia = FakeUiaTree({})
    assert provider.hit_path(1, 220, 155) == [BODY, TABLE, ROW, CELL, TEXT], "UIA 没有结果时退回 MSAA"
    provider.close()
    assert provider._uia.closed
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # MSAA 只到整窗时改用 UIA；细目标复用已检查的 UIA 层级。
    flat = FakeAccessible({1: (WINDOW, [5]), 5: (QRect(0, 0, 800, 590), [])})
    flat._uia = FakeUiaTree({"window": [("sidebar", QRect(0, 40, 200, 560))],
                             "sidebar": [("button", QRect(10, 50, 30, 30))]})
    assert flat.hit_path(1, 20, 60) == [QRect(0, 40, 200, 560), QRect(10, 50, 30, 30)]
    assert flat.hit_path(1, 600, 300) == [QRect(0, 0, 800, 590)], "UIA 也取不到时保留 MSAA 结果"
    flat.close()
    assert sorted(flat.released) == sorted(flat.acquired), (flat.released, flat.acquired)
    deep_msaa = FakeAccessible(page())
    deep_msaa._uia = FakeUiaTree({"window": [("side", QRect(0, 0, 100, 600))]})
    for x in (220, 221):
        assert deep_msaa.hit_path(1, x, 155)[-1] == TEXT
    assert deep_msaa._uia.fetched == ["window"], "复核前层不能随每次移动重新取树"
    # 按进程名/窗口类分流：名单外的 Electron（Qoder）当浏览器；任务栏走 UIA；普通资源管理器窗口不变。
    routing = snap._Accessibility.__new__(snap._Accessibility)
    routing._names = {1: "qoder.exe", 2: "explorer.exe", 3: "explorer.exe", 4: "excel.exe"}
    routing._classes = {1: "Chrome_WidgetWin_1", 2: "Shell_TrayWnd", 3: "CabinetWClass", 4: "XLMAIN"}
    assert routing._is_browser(1) and not routing._uses_uia(1)
    assert routing._uses_uia(2) and not routing._is_browser(2)
    assert not routing._uses_uia(3) and not routing._is_browser(3)
    assert routing._uses_uia(4)
    # 截图开始时没预热到的浏览器类窗口：第一次命中时唤醒一次。
    provider = FakeAccessible(page(), browsers={1})
    provider.hit_path(1, 220, 155)
    provider.hit_path(1, 220, 155)
    assert provider.name_calls == 1, provider.name_calls
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    # Qoder：顶层窗口和网页内容子窗口都唤醒一次。
    provider = FakeAccessible(page(), browsers={1})
    provider.widgets = {1: [7, 8]}
    provider.warm(1, None)
    provider.hit_path(1, 220, 155)
    assert provider.name_calls == 3, provider.name_calls
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired), (provider.released, provider.acquired)
    print("PASS: UIA path descends to the smallest element containing the point, caches children, falls back to MSAA; "
          "taskbar routes to UIA, unlisted Electron windows are woken and treated as browsers")


def check_warm():
    """截图开始就在工作线程里预热鼠标下和前台窗口的无障碍对象；只吸附窗口时不开线程。"""
    app = QApplication.instance() or QApplication([])
    other = QRect(900, 0, 100, 100)
    windows = [(7, WINDOW), (8, other)]
    original = (FakeUser32.cursor, FakeUser32.foreground)
    try:
        FakeUser32.cursor, FakeUser32.foreground = (400, 300), 0
        assert snap._warm_targets(FakeUser32, windows) == [(7, (400, 300))]
        FakeUser32.foreground = 8
        assert snap._warm_targets(FakeUser32, windows) == [(7, (400, 300)), (8, (400, 300))]
        FakeUser32.foreground = 99  # 自身遮罩等不在快照里的窗口不预热
        assert snap._warm_targets(FakeUser32, windows) == [(7, (400, 300))]
        FakeUser32.foreground = 0
        provider = FakeAccessible(tree())
        with patch.object(snap, "_IS_WIN", True), patch.object(snap, "_win32_api", FakeUser32), \
                patch.object(snap, "_try_init_msaa", lambda: provider), \
                patch.object(snap, "_snapshot_windows", lambda _ignored: windows):
            detector = snap.RegionDetector(only_window=True)
            assert detector._worker is None
            detector.shutdown()
            detector = snap.RegionDetector(only_window=False)
            try:
                deadline = time.monotonic() + 3
                while provider.opened == 0 and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert provider.opened == 1 and provider.calls == 0, "应在首次悬停前建好窗口对象"
                detector.detect(QPoint(115, 18))
                settle(app, detector)
                assert provider.opened == 1, "悬停复用预热的对象"
            finally:
                detector.shutdown()
    finally:
        FakeUser32.cursor, FakeUser32.foreground = original
    print("PASS: capture start prewarms the window under the cursor and the foreground window")


if __name__ == "__main__":
    failures = []
    for check in (check_hit_path, check_two_phase, check_detector, check_hung_query, check_stationary_refinement,
                  check_completion_during_timeout_check, check_warm, check_uia, check_uia_dead_ends):
        try:
            check()
        except AssertionError as error:
            failures.append(f"FAIL {check.__name__}: {error}")
    for failure in failures:
        print(failure)
    sys.exit(bool(failures))
