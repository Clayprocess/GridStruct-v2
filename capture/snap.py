# 智能吸附：鼠标悬停时自动识别窗口/控件矩形。结构参考 PixPin：
#   1. 截图开始时拍一次窗口快照（画面已冻结，期间不再刷新），鼠标所在窗口同步命中；
#   2. 一条常驻工作线程做 MSAA 点命中：从窗口对象起逐层 accHitTest，最多 31 层，
#      每层 accLocation 得到“窗口 → … → 最内层控件”的路径；COM 只初始化一次，
#      每个窗口的 IAccessible 对象建一次反复用；
#      浏览器的 accHitTest 会跳层（直接返回单元格里的文字），整张表格、行不在路径里。
#      所以分两段：点命中结果先送回界面出框；再沿 accParent 补全祖先（每层一次跨进程调用，
#      Edge 里 9 层约 200ms），新请求一来就中断，补过的元素缓存，鼠标停住时滚轮就能切到整张表格；
#   3. 请求只保留最新一个，结果用 Qt 信号立刻送回界面线程；
#   4. 移动后按原生点重查，序号过期的回包不能改动当前缓存；
#   5. 超过 300ms 的窗口限制查询频率，不撤回有效命中；
#      卡住超过 2s 的线程丢弃、换新线程，那个窗口冷却 30s 后再试；
#   6. 截图一开始就为鼠标下和前台窗口建好 IAccessible，浏览器类程序再“戳”一下客户区，
#      Chromium 收到无障碍查询才建完整的树；浏览器第一次点命中常给大容器，同一点再查一次取小的；
#   7. 按程序适配（2026-11 真机诊断）：Excel、Word、Zoom 的 MSAA 只到整个表格区/文档区/窗口，
#      改用 UIA 逐层找子元素（Excel 能到单元格）。
# 非 Windows 平台返回空（Linux 开发机不断）。

import ctypes
from dataclasses import dataclass
import sys
from threading import Condition, Event, Lock, Thread
import time
from PySide6.QtCore import QObject, QTimer, Signal, QRect, QPoint, Slot, Qt, QThreadPool

from ._accessibility import (
    _Accessibility, _HIT_REUSE_S, _MIN_ELEMENT, _PROBE_MS, _TEAMS,
    _UIA_EMPTY_RETRY_S as _UIA_EMPTY_RETRY_S, _UIA_VISITS as _UIA_VISITS,
    _UiaTree, _same_box, _shallow, _valid_rect, _win32_api,
)
from .teams import TeamsProbe
from .visual_grid import CellGrid, local_grids, visual_grids
from .visual_hit import visible_sibling

_Accessibility._rect_cls = QRect
_UiaTree._rect_cls = QRect
_IS_WIN = sys.platform == "win32"


@dataclass(frozen=True)
class _Request:
    token: object
    key: tuple
    point: tuple
    sequence: int
    check_role: bool = False


@dataclass(frozen=True)
class _Result:
    request: _Request
    rects: list
    elapsed_ms: float = 0
    cells: tuple = ()
    parents: bool = False
    control: QRect | None = None
    one_off: bool = False
    weak: bool = False
    siblings: tuple = ()
    more_parents: bool = False


class _Results(QObject):
    """住在界面线程的转发器：工作线程发信号会自动排队到界面线程，不用轮询。"""

    done = Signal(object)
    gridReady = Signal(object, object)


_results = None
# 外部 COM 调用可能不返回：卡住的窗口冷却期内只用窗口吸附；卡住的线程留给它自己结束，
# 最多容忍 _MAX_ABANDONED 条，再多就整体停用点命中，避免无限堆积。
_hung_hwnds = {}  # hwnd -> 判为卡死的时刻


def _hung(hwnd):
    # 偶尔一次卡顿（首次查询、页面正忙）不该让窗口在整个运行期间都只能吸附整窗。
    since = _hung_hwnds.get(hwnd)
    return since is not None and time.monotonic() - since < _HUNG_COOLDOWN_S


_Accessibility._hung = staticmethod(_hung)
_abandoned_lock = Lock()
_abandoned = 0


def _result_channel():
    global _results
    if _results is None:
        _results = _Results()
    return _results


class _Worker:
    """一次截图会话一条线程；只引用结果转发器，不引用 detector，旧会话可以立即销毁。"""

    def __init__(self, results, warm=()):
        self._warm = list(reversed(warm))
        self._cond = Condition()
        self._pending = None
        self._current = None
        self._stopped = False
        self._abandoned = False
        self.busy = None  # (hwnd, 开始时刻)：正在执行的查询
        self._results = results
        Thread(target=self._run, name="GridStruct-snap", daemon=True).start()

    def submit(self, request):
        # 只留最新位置：鼠标划过的中间点没有必要再查。
        with self._cond:
            self._pending = request
            if request is None:
                self._current = None
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._stop_locked()

    def _stop_locked(self):
        global _abandoned
        if self._stopped:
            return
        # 判断在途、登记名额、停止接单必须和查询完成互斥，否则会漏计或永久占住名额。
        if self.busy is not None:
            with _abandoned_lock:
                _abandoned += 1
            self._abandoned = True
        self._stopped = True
        self._pending = None
        self._cond.notify()

    def abandon_if_hung(self, now):
        with self._cond:
            busy = self.busy
            if busy is None or now - busy[1] < _HUNG_S:
                return None
            self._stop_locked()
            return busy[0]

    def _run(self):
        global _abandoned
        local = _try_init_msaa()
        request = None

        def interrupted():
            return self._pending is not None or self._stopped or request is not self._current

        def first_parent(rects):
            self._results.done.emit(_Result(request, rects, parents=True, more_parents=True))

        def is_teams(hwnd):
            return isinstance(local, _Accessibility) and local._process(hwnd) in _TEAMS

        def teams_hard_stop():
            if self._stopped:
                return True
            pending = self._pending
            return pending is not None and not is_teams(pending.key[0])

        teams = TeamsProbe(interrupted, hard_stop=teams_hard_stop)
        if isinstance(local, _Accessibility):
            local.interrupted = interrupted

        def for_window(hwnd):
            if is_teams(hwnd):
                return teams
            return local

        try:
            while True:
                with self._cond:
                    while self._pending is None and not self._warm and not self._stopped:
                        self._cond.wait()
                    if self._stopped:
                        return
                    request, self._pending = self._pending, None
                    self._current = request
                    if request is None:
                        hwnd, cursor = self._warm.pop()
                    else:
                        hwnd = request.key[0]
                    self.busy = (hwnd, time.monotonic())
                if request is None:
                    try:
                        if local is not None and not interrupted():
                            provider = for_window(hwnd)
                            if provider is not teams:
                                teams.close()
                            provider.warm(hwnd, cursor)
                    except OSError as error:
                        print(f"[GridStruct-V2] 预热无障碍对象失败：{error}", flush=True)
                    with self._cond:
                        self.busy = None
                    continue
                x, y = request.point
                started = time.perf_counter()
                rects, cells, control, weak, siblings = [], (), None, False, ()
                more = False
                provider = for_window(hwnd)
                if provider is not teams:
                    # 切离 Teams 前立即回收子进程，避免后续非 Teams COM 阻塞时滞留孤儿进程。
                    teams.close()
                if provider is not None:
                    try:
                        if isinstance(provider, _Accessibility):
                            provider.check_role = request.check_role
                        rects = provider.hit_path(hwnd, x, y)
                        cells = provider.cells
                        if isinstance(provider, (_Accessibility, TeamsProbe)):
                            control, weak, siblings = provider.control, provider.weak, provider.siblings
                            more = provider.has_parents
                    except OSError as error:
                        print(f"[GridStruct-V2] 点命中查询失败：{error}", flush=True)
                elapsed = (time.perf_counter() - started) * 1000
                full = None
                if not interrupted():
                    one_off = provider is not None and provider.one_off
                    self._results.done.emit(_Result(request, rects, elapsed, cells, control=control,
                                                    one_off=one_off, weak=weak, siblings=siblings, more_parents=more))
                    if more and not interrupted():
                        full = provider.ancestors(interrupted, first_parent)
                with self._cond:
                    self.busy = None
                    self._current = None
                    if self._stopped:
                        return
                if more:
                    # 补全耗时不计入慢窗口判断：点命中本身已经出框了。
                    self._results.done.emit(_Result(request, full or rects, parents=True))
        finally:
            # COM 的创建、调用和释放必须在同一线程。
            teams.close()
            if local is not None:
                local.close()
            if self._abandoned:
                with _abandoned_lock:
                    _abandoned -= 1


def _local_region(window, point):
    # 相邻块重叠，指针在分块边缘时也能看见整格及共享边的邻格。
    tile = QRect(point.x() // 256 * 256, point.y() // 128 * 128, 256, 128)
    return tile.adjusted(-288, -256, 288, 256).intersected(window)


class _LocalGrid(CellGrid):
    """局部扫描的边界不是表格的边界；按下后沿拖动方向逐块验证共用格。"""

    def __init__(self, cells, target, frame, grids):
        super().__init__(cells)
        self._target = target
        self._frame = frame
        self._grids = grids
        self._window = QRect(*target[0][1])
        self._bounds = self._window.intersected(QRect(frame.physical_origin, frame.pixmap.size()))

    def nearest(self, pos):
        if not self._bounds.contains(pos):
            return None
        while (cell := self.at(pos)) is None:
            if not self._extend(super().nearest(pos), pos):
                return None
        return cell

    def _extend(self, edge, pos):
        # 松手可能直接跳过几块。步长小于块的外扩量，让新块能复核旧边缘。
        delta = pos - edge.center()
        point = edge.center() + QPoint(max(-192, min(192, delta.x())), max(-128, min(128, delta.y())))
        region = _local_region(self._window, point)
        tile = (*self._target, region.getRect())
        if tile not in self._grids:
            self._grids[tile] = local_grids(self._frame.pixmap.toImage(), self._frame.physical_origin, region)
        # 原边缘格及至少一格邻格都须完整重合，不能跨过空白把相邻表接进来。
        group = next((g for g in self._grids[tile] if edge in g), ())
        known = set(self.cells)
        extra = tuple(r for r in group if r not in known)
        if not extra or len(group) - len(extra) < 2:
            return False
        self._set_cells(self.cells + extra)
        return True


def _scan_grid(channel, cancel, image, origin, window, scan):
    # 只读取冻结的 QImage，屏幕、QPixmap 和吸附状态留在界面线程。
    grids = scan(image, origin, window, cancel.is_set)
    if not cancel.is_set():
        channel.gridReady.emit(cancel, grids)


class RegionDetector(QObject):
    """同步命中窗口快照，后台用 MSAA 点命中补出鼠标下的控件层级。"""

    regionDetected = Signal(QRect)

    def __init__(self, only_window: bool = True, ignored_hwnd: int = 0, *, ignored_hwnds=(), frames=()):
        super().__init__()
        self._only_window = only_window
        # key=(hwnd, 窗口矩形) -> (最内层矩形, 由外到内的路径, 查询时刻)
        self._hits = {}
        self._paths = {}  # 同一冻结图内，只复用同窗同原生点已确认的父链。
        # key -> Excel 当前屏幕上同一表格区的所有单元格（物理像素），供按格拖选。
        self._cells = {}
        self._frames = {frame.screen: frame for frame in frames}
        self._grids = {}
        self._indexes = {}
        self._grid_request = None
        self._visual_cells = ()
        self._cell = None
        self._slow = {}
        self._control = {}
        self._empty_count = {}
        self._stopping = False
        self._token = object()
        self._sequence = 0
        self._active = None
        self._accepted = False
        self._worker = None
        self._windows = _snapshot_windows(frozenset(ignored_hwnds) | {ignored_hwnd}) if _IS_WIN else []
        self._window_api = _win32_api() if _IS_WIN else None
        self._last_rect = QRect()
        self.pixels = self.source = None
        self.confirmed = False
        self._last = None
        self._point = None  # 鼠标的物理坐标
        self._shown_key = None  # 当前高亮属于哪个窗口
        # 滚轮选中的层级：0 是鼠标下最小的元素，越大越接近整个窗口。
        self._chain = []
        self._level = 0
        self._level_point = None
        self._pending_steps = 0
        self._parent_limit = None
        self.wheel_transition = False
        self._channel = _result_channel()
        self._channel.done.connect(self._on_result)
        self._channel.gridReady.connect(self._on_grid)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setTimerType(Qt.PreciseTimer)
        self._refresh_timer.timeout.connect(self._refresh_hover)
        self._watchdog = QTimer(self, interval=max(1, round(_HUNG_S * 250)))
        self._watchdog.timeout.connect(self._check_worker)
        if _IS_WIN and not only_window and _abandoned < _MAX_ABANDONED:
            # 第一次悬停前就在工作线程里建好对象，首个框不用再等 AccessibleObjectFromWindow。
            self._worker = _Worker(self._channel, _warm_targets(self._window_api, self._windows))
            self._watchdog.start()

    def _cancel_grid(self):
        if self._grid_request is not None:
            self._grid_request[1].set()
            self._grid_request = None

    def _request_grid(self, target, window, scan):
        if self._grid_request is not None and self._grid_request[0] == target:
            return
        self._cancel_grid()
        frame = self._frames[target[1]]
        image, origin = frame.pixmap.toImage(), QPoint(frame.physical_origin)
        cancel = Event()
        self._grid_request = target, cancel
        channel = self._channel
        QThreadPool.globalInstance().start(lambda: _scan_grid(channel, cancel, image, origin, window, scan))

    def _visual_at(self, key, screen, window, point):
        target = key, screen
        if target not in self._grids:
            self._request_grid(target, window, visual_grids)
            return
        if self._find_cell(target, point, local=False):
            return
        # 同窗别处有精确格，不代表本点所在的扫描页已经命中。
        region = _local_region(window, point)
        tile = key, screen, region.getRect()
        if tile not in self._grids:
            self._request_grid(tile, region, local_grids)
        else:
            self._find_cell(tile, point, local=True)

    def _find_cell(self, target, point, *, local):
        for cells in self._grids[target]:
            grid = self._index(cells, target[:2] if local else None)
            cell = grid.at(point)
            if cell is None:
                continue
            self._visual_cells = cells
            # 贴边按钮和表格可以像素完全相同；新增候选须等同点控件查询返回。
            hits = self._hits.get(target[0])
            if not (local or grid.paired) or (hits and hits[3] == self._point):
                self._cell = cell
            return True
        return False

    @Slot(object, object)
    def _on_grid(self, cancel, grids):
        if self._grid_request is None or self._grid_request[1] is not cancel:
            return
        target, _ = self._grid_request
        self._grid_request = None
        self._grids[target] = grids
        self._refresh_hover()

    def _refresh_hover(self):
        self.detect(self._last, QPoint(*self._point), self._screen)

    def detect(self, pos: QPoint, point=None, screen=None):
        from .screen import ScreenManager

        if self._stopping:
            return
        manager = ScreenManager.instance()
        screen = screen or manager.screen_at(pos)
        hit = None
        if screen is not None:
            if point is None:
                point = manager.logical_to_physical(pos, screen)
            hit = self._lookup(point.x(), point.y())
        # 只在已确认的小框内等滚轮要的父层。以原查询点为锚，不能靠连续小步跨过边界。
        if (hit and self._pending_steps and self._parent_limit is not None and screen is self._screen
                and self._shown_key == (hit[0], hit[1].getRect()) and self._chain[0].contains(point)
                and 0 < (point - QPoint(*self._point)).manhattanLength() <= 3):
            return
        self._refresh_timer.stop()
        previous_cell = self._cell
        self._cell = None
        self._visual_cells = ()
        self._last = QPoint(pos)
        self._screen = screen
        if hit is None:
            self.pause()
            self._chain = []
            self._publish(None)
            return
        self._point = point.toTuple()
        hwnd, window_rect = hit
        key = (hwnd, window_rect.getRect())
        if self._active and (self._active.key != key or self._active.point != self._point):
            self._pending_steps = 0
            self._parent_limit = None
            self._active = None
        x, y = self._point
        previous = self._hits.get(key)
        if (previous and previous[3] != self._point and (key, self._point) in self._paths
                and not self._over_control(key, point)):
            # 回到旧点先给出已验证的路径，但不延迟新一轮点查询。
            inner, path, control = self._paths[key, self._point]
            self._hits[key] = inner, path, 0, self._point
            if control is not None:
                self._control[key] = control
            else:
                self._control.pop(key, None)
        if self._grid_request and (self._grid_request[0][:2] != (key, screen) or self._cells.get(key)):
            self._cancel_grid()
        if not self._only_window and not self._over_control(key, point):
            native = self._cells.get(key)
            if native:
                self._cell = self._index(native).at(point)
                if self._cell is not None:
                    self._cell = self._cell.intersected(window_rect)
            elif screen in self._frames:
                self._visual_at(key, screen, window_rect, point)
        if self._only_window:
            self._show(key, x, y)
            return
        if self._cooling_down(key, x, y):
            return
        hits = self._hits.get(key)
        covered = hits is not None and hits[0].contains(x, y)
        waiting = self._visual_cells and self._cell is None
        if self._shown_key != key or (not waiting and (covered or self._cell is not None or previous_cell is not None)):
            self._show(key, x, y)
            # 同步信号可能刚好完成等待中的单击，不能再为它启动轮询。
            if self._shown_key is None:
                return
        else:
            # 同窗等新点时保留旧框仅为防闪；滚轮选中的大父框不能替代新点的叶子。
            self.confirmed = False
        # 只有鼠标停在上次查询的同一点才沿用结果：在框内移动也要重查，否则停在大容器空白处后
        # 移到里面的按钮上要等结果过期才收紧（Qoder 等网页界面最明显，同 PixPin 每次移动都查）。
        # 停住时结果只沿用 1 秒：Chrome 等程序首次被查询后才逐步建好无障碍树，停住不动也要能细化。
        same_point = covered and hits[3] == (x, y)
        reuse = _HIT_REUSE_S
        if key in self._empty_count:
            reuse = min(reuse, (.12, .3, .5, 1)[min(3, self._empty_count[key] - 1)])
        remaining = reuse - (time.monotonic() - hits[2]) if same_point else 0
        if remaining <= 0:
            self._request(key, hwnd, x, y)
            if self._cooling_down(key, x, y):
                return
            remaining = min(_HIT_REUSE_S, _HUNG_S)
        # 无鼠标事件时也要重查懒加载控件，并检查永久不返回的查询；不恢复窗口枚举或结果轮询。
        self._refresh_timer.start(max(1, int(remaining * 1000) + 1))

    def _cooling_down(self, key, x, y):
        # 不能只等下一次鼠标移动，停在同一按钮上也要能从单次超时恢复。
        deadline = self._slow.get(key, 0)
        if key[0] in _hung_hwnds:
            deadline = max(deadline, _hung_hwnds[key[0]] + _HUNG_COOLDOWN_S)
        if not deadline:
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            self._slow.pop(key, None)
            return False
        self._refresh_timer.start(int(remaining * 1000) + 1)
        self._show(key, x, y)
        return True

    def _show(self, key, x, y):
        window_rect = QRect(*key[1])
        chain = [] if _hung(key[0]) else self._element_chain(key, window_rect, x, y)
        control = self._control.get(key)
        if control is not None and control.contains(x, y) and control in chain:
            chain = [control] + [r for r in chain if r != control and r.contains(control)]
        if self._cell is not None:
            cell = self._cell
            chain = [cell] + [r for r in chain if r != cell and r.contains(cell)]
        chain.append(window_rect)
        # 换到另一个元素上时回到最内层；在同一元素内移动、或父链补全后，保持滚轮选中的那个框。
        level = 0
        if self._level and key == self._shown_key and self._chain and self._chain[0].contains(x, y):
            selected = self._chain[self._level]
            same_leaf = _same_box(chain[0], self._chain[0])
            if selected in chain and (same_leaf or self._level_point == self._point):
                level = chain.index(selected)
        self._chain = chain
        self._level = level
        if self._pending_steps and self._accepted:
            self._advance()
        self._publish(key, wheel=level != self._level)

    def _element_chain(self, key, window_rect, x, y):
        """点命中路径里包含该点的控件由内到外，去重后按面积排序。"""
        hits = self._hits.get(key)
        if hits is None:
            return []
        found = {c.intersected(window_rect).getRect() for c in hits[1] if c.contains(x, y)}
        found.discard(window_rect.getRect())
        return sorted((QRect(*r) for r in found if r[2] >= _MIN_ELEMENT and r[3] >= _MIN_ELEMENT),
                      key=lambda r: r.width() * r.height())

    def _check_worker(self):
        hung_hwnd = self._worker.abandon_if_hung(time.monotonic())
        if hung_hwnd is not None:
            self._token = object()
            resume = self._active is not None
            self._pending_steps = 0
            self._parent_limit = None
            self._active = self._worker = None
            self._watchdog.stop()
            _hung_hwnds[hung_hwnd] = time.monotonic()
            print(f"[GridStruct-V2] 点命中超过 {_HUNG_S:.0f}s 未返回，窗口 {hung_hwnd} "
                  f"{_HUNG_COOLDOWN_S:.0f}s 内改用窗口吸附", flush=True)
            if resume:
                self._refresh_hover()

    def _request(self, key, hwnd, x, y):
        if self._worker is not None:
            self._check_worker()
        if self._worker is None:
            if _hung(hwnd) or _abandoned >= _MAX_ABANDONED:
                return
            self._worker = _Worker(self._channel)
            self._watchdog.start()
        if (self._active and (not self._accepted or self._parent_limit is not None)
                and self._active.key == key and self._active.point == (x, y)):
            return
        self._sequence += 1
        check_role = bool(self._visual_cells or self._cell or self._grid_request or key in self._control)
        self._active = _Request(self._token, key, (x, y), self._sequence, check_role)
        self._accepted = False
        self._worker.submit(self._active)

    @Slot(object)
    def _on_result(self, result):
        request = result.request
        if (self._stopping or request != self._active or request.token is not self._token
                or request.key != self._shown_key or request.point != self._point
                or result.parents != self._accepted):
            return
        key = request.key
        x, y = request.point
        if result.parents:
            inner, path, stamp, point = self._hits[key]
            if not result.more_parents:
                self._active = None
                self._parent_limit = None
            if inner not in result.rects:
                if not result.more_parents:
                    self._pending_steps = 0
                return
            path = path + [r for r in result.rects if r.contains(inner) and r not in path]
            self._hits[key] = inner, path, stamp, point
            self._paths[key, point] = inner, path, self._control.get(key)
            if result.more_parents:
                self._parent_limit = result.rects[0]
            self._show(key, x, y)
            return
        self._accepted = True
        window = QRect(*key[1])
        rects = [r for r in result.rects if _valid_rect(r.intersected(window), x, y, _MIN_ELEMENT)]
        self._parent_limit = rects[-1] if rects and result.more_parents else None
        if (result.siblings and rects and rects[-1] in result.siblings and self._screen in self._frames):
            front = visible_sibling(self._frames[self._screen], result.siblings)
            if front and front != rects[-1]:
                # 被挡住的同级元素及其补链不能作为滚轮可选的父级。
                rects = [front]
                self._active = None
                self._parent_limit = None
        if result.control is not None and result.control in rects:
            self._control[key] = result.control.intersected(window)
        else:
            self._control.pop(key, None)
        if result.cells and rects:
            self._cells[key] = result.cells
        elif rects and self._cell is not None and not self._visual_cells:
            self._cells.pop(key, None)
        now = time.monotonic()
        if result.elapsed_ms > _SLOW_POINT_MS and not result.one_off:
            self._slow[key] = now + _HIT_REUSE_S
        previous = self._hits.get(key)
        if result.weak or _shallow(rects, window):
            count = self._empty_count.get(key, 0) if previous and previous[3] == request.point else 0
            self._empty_count[key] = count + 1
        else:
            self._empty_count.pop(key, None)
        inner = rects[-1] if rects else window
        if previous and previous[0] == inner and previous[3] == request.point:
            rects.extend(r for r in previous[1] if r.contains(inner) and r not in rects)
        self._hits[key] = (inner, rects, now, request.point)
        if any(r != inner and r != window and r.contains(inner) for r in rects):
            self._paths[key, request.point] = inner, rects, self._control.get(key)
        else:
            self._paths.pop((key, request.point), None)
        self._refresh_hover()

    def pause(self):
        self._refresh_timer.stop()
        self._cancel_grid()
        self._shown_key = None
        self.confirmed = False
        self._level, self._chain = 0, []
        self._pending_steps = 0
        self._parent_limit = None
        if self._active is not None:
            self._active = None
            self._worker.submit(None)

    def press(self, pos, point, screen):
        """按下只信任该点的已知目标，空框让遮罩短暂等待同点结果。"""
        if self._stopping:
            return None
        self._pending_steps = 0
        self.detect(pos, point, screen)
        key = self._shown_key
        if key is None:
            return None
        if self.confirmed and self.pixels.contains(point):
            return self._last_rect
        # 慢窗口只限流悬停，按下仍须在单击截止前复核新点。
        if key in self._slow and not _hung(key[0]):
            self._request(key, key[0], *self._point)
        return QRect()

    def redetect(self, pos: QPoint, point=None, screen=None):
        """选区取消后重新显示高亮：结果和取消前相同也要再发一次。"""
        self._last_rect = QRect()
        self.detect(pos, point, screen)

    def _publish(self, key, *, wheel=False):
        from .screen import ScreenManager

        pixels = self._chain[self._level] if self._chain else None
        source = None
        if pixels is not None:
            source = "window" if self._level == len(self._chain) - 1 else "element"
            if self._level == 0 and self._cell is not None:
                source = "visual" if self._visual_cells else "native"
        hits = self._hits.get(key)
        confirmed = key is not None and (
            self._only_window or self._level > 0 or self._cell is not None
            or (hits is not None and hits[3] == self._point) or _hung(key[0]))
        # 逻辑框相同不代表原生边界相同；同框从临时预览变为精确命中也要唤醒在等的单击。
        ready = confirmed and not self.confirmed
        self.confirmed = confirmed
        if not ready and (key, pixels, source) == (self._shown_key, self.pixels, self.source) and self._last_rect:
            return
        self._shown_key, self.pixels, self.source = key, pixels, source
        self.wheel_transition = wheel
        self._last_rect = ScreenManager.instance().physical_rect_to_logical(pixels) if pixels else QRect()
        self.regionDetected.emit(QRect(self._last_rect))

    def _lookup(self, x, y):
        for hwnd, rect in self._windows:
            if (rect.contains(x, y) and self._window_api.IsWindow(hwnd)
                    and self._window_api.IsWindowVisible(hwnd)):
                return hwnd, rect
        return None

    def _over_control(self, key, point):
        control = self._control.get(key)
        return control is not None and control.contains(point)

    def _index(self, cells, local_target=None):
        if id(cells) not in self._indexes:
            if local_target is None:
                grid = CellGrid(cells)
            else:
                grid = _LocalGrid(cells, local_target, self._frames[local_target[1]], self._grids)
            self._indexes[id(cells)] = grid
        return self._indexes[id(cells)]

    def grid_at(self, point):
        """按下和悬停共用同一套命中优先级。"""
        if self._level or self._over_control(self._shown_key, point):
            return None
        cells = self._cells.get(self._shown_key) or (self._visual_cells if self._cell is not None else ())
        if cells:
            grid = self._index(cells)
            if grid.at(point) is not None:
                return grid
        return None

    def cells_at(self, point: QPoint):
        grid = self.grid_at(point)
        return grid.cells if grid else ()

    @property
    def automatic_element(self):
        return not self._only_window and self._level == 0 and self._cell is None

    def step_level(self, delta):
        """delta>0 选更外层的父元素，<0 回到更内层的子元素。"""
        if self._active and not self._accepted and not self.confirmed:
            self._pending_steps = max(0, self._pending_steps + delta)
            return
        if not self._chain or not self._chain[0].contains(*self._point):
            return
        self._pending_steps += delta
        self._advance()
        self._publish(self._shown_key, wheel=True)

    def _advance(self):
        # 只对滚轮折叠近似重合的边界，保留原始像素、普通悬停和按格拖选的命中链。
        levels = [0]
        for i, rect in enumerate(self._chain[1:], 1):
            # 首包可能只给出文字和整张表，尚未证实中间没有单元格。
            if self._parent_limit is not None and i > self._level and not self._parent_limit.contains(rect):
                break
            if not _same_box(rect, self._chain[levels[-1]]):
                levels.append(i)
        current = sum(i <= self._level for i in levels) - 1
        target = max(0, current + self._pending_steps)
        index = min(target, len(levels) - 1)
        self._pending_steps = target - index if self._parent_limit is not None else 0
        self._level = levels[index]
        self._level_point = self._point

    def shutdown(self):
        if self._stopping:
            return
        self._stopping = True
        self._watchdog.stop()
        self._refresh_timer.stop()
        self._cancel_grid()
        self._channel.gridReady.disconnect(self._on_grid)
        self._channel.done.disconnect(self._on_result)
        if self._worker is not None:
            # 还卡在查询里的线程计入丢弃名额，反复截图同一个卡住的程序时不会越堆越多。
            self._worker.stop()
            self._worker = None


# ---------- Windows API 边界 ----------


def _dwm_api():
    import ctypes
    from ctypes import wintypes
    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    return dwm


def _usable_window(user32, dwm, hwnd, ignored_hwnd):
    import ctypes
    from ctypes import wintypes
    excluded = hwnd in ignored_hwnd if isinstance(ignored_hwnd, (set, frozenset)) else hwnd == ignored_hwnd
    if (not hwnd or excluded or not user32.IsWindow(hwnd)
            or not user32.IsWindowVisible(hwnd) or user32.IsHungAppWindow(hwnd)):
        return False
    # 同 PixPin：鼠标穿透（WS_EX_TRANSPARENT）的窗口点不到，也不吸附。
    if user32.GetWindowLongW(hwnd, -20) & 0x20:
        return False
    cloaked = wintypes.DWORD()
    result = dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return result != 0 or cloaked.value == 0


def _snapshot_windows(ignored_hwnd):
    """按 Z 序保存物理矩形；查询点和结果统一走 Qt 屏幕原点/DPR 转换。"""
    import ctypes
    from ctypes import wintypes
    user32, dwm = _win32_api(), _dwm_api()
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    windows = []

    @enum_proc
    def visit(hwnd, _):
        if not _usable_window(user32, dwm, hwnd, ignored_hwnd):
            return True
        rc = wintypes.RECT()
        if dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rc), ctypes.sizeof(rc)) != 0:
            if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                return True
        rect = QRect(rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)
        if _valid_rect(rect, rc.left, rc.top):
            windows.append((hwnd, rect))
        return True

    user32.EnumWindows(visit, 0)
    return windows


def _window_at(user32, x, y, ignored_hwnd, *, check_response=True):
    import ctypes
    from ctypes import wintypes
    dwm = _dwm_api()
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    root = user32.GetAncestor(hwnd, 2) if hwnd else None
    covered = root == ignored_hwnd
    target = root if _usable_window(user32, dwm, root, ignored_hwnd) else None
    if target is None:
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

        @enum_proc
        def visit(candidate, _):
            nonlocal target
            if not _usable_window(user32, dwm, candidate, ignored_hwnd):
                return True
            rc = wintypes.RECT()
            if (user32.GetWindowRect(candidate, ctypes.byref(rc))
                    and rc.left <= x < rc.right and rc.top <= y < rc.bottom):
                target = candidate
                return False
            return True
        user32.EnumWindows(visit, 0)
    if target and check_response:
        result = ctypes.c_size_t()
        # 只发送无副作用的 WM_NULL，提前隔离尚未被系统标记 hung 的窗口。
        if not user32.SendMessageTimeoutW(target, 0, 0, 0, 2, _PROBE_MS, ctypes.byref(result)):
            return None, covered, hwnd
    return target, covered or target != root, hwnd


def _warm_targets(user32, windows):
    """截图开始时要预热的 (窗口, 鼠标位置)：鼠标下的窗口在前，再加前台窗口；只取快照里的（自身遮罩已排除）。"""
    from ctypes import wintypes
    known = {hwnd for hwnd, _rect in windows}
    point = wintypes.POINT()
    under, cursor = None, None
    if user32.GetCursorPos(ctypes.byref(point)):
        cursor = (point.x, point.y)
        under = next((hwnd for hwnd, rect in windows if rect.contains(*cursor)), None)
    foreground = user32.GetForegroundWindow()
    foreground = user32.GetAncestor(foreground, 2) if foreground else None
    return [(hwnd, cursor) for hwnd in dict.fromkeys((under, foreground)) if hwnd in known and not _hung(hwnd)]


# 单次点命中（不含补祖先）超过这个耗时的窗口，等一次缓存周期再试。
_SLOW_POINT_MS = 300
# 单次点命中超过它视为卡死。
_HUNG_S = 2.0
_HUNG_COOLDOWN_S = 30.0
_MAX_ABANDONED = 2


def _try_init_msaa():
    try:
        return _Accessibility()
    except OSError:
        return None

