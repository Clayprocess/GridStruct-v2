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

from .teams import TeamsProbe
from .visual_grid import CellGrid, local_grids, visual_grids
from .visual_hit import visible_sibling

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


def _same_box(a, b):
    return all(abs(x - y) <= 2 for x, y in zip(a.getCoords(), b.getCoords()))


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

        teams = TeamsProbe(lambda: self._stopped or (self._current is None and interrupted()))
        if isinstance(local, _Accessibility):
            local.interrupted = interrupted

        def for_window(hwnd):
            if isinstance(local, _Accessibility) and local._process(hwnd) in _TEAMS:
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
                            for_window(hwnd).warm(hwnd, cursor)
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


def _win32_api():
    import ctypes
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


# 控件最小边长（物理像素）：任务栏、托盘、标签页关闭按钮这类小图标也要能框到。
_MIN_ELEMENT = 4
# 单次点命中（不含补祖先）超过这个耗时的窗口，等一次缓存周期再试。
_SLOW_POINT_MS = 300
# 点命中结果的沿用时长（秒）。
_HIT_REUSE_S = 1.0
# 单次点命中超过它视为卡死。
_HUNG_S = 2.0
_HUNG_COOLDOWN_S = 30.0
_MAX_ABANDONED = 2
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


def _valid_rect(rect, x, y, minimum=8):
    return (minimum <= rect.width() <= 10000 and minimum <= rect.height() <= 10000
            and rect.contains(x, y))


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
                self._uia = _UiaTree(self._call, self._release, self._ole32)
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
        if _hung(hwnd) or time.monotonic() < self._child_retry.get(hwnd, 0):
            return False
        if self._responsive(hwnd):
            return True
        self._child_retry[hwnd] = time.monotonic() + _HIT_REUSE_S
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
        return QRect(left.value, top.value, width.value, height.value)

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
        full = sorted((QRect(*r) for r in unique), key=lambda r: r.width() * r.height(), reverse=True)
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


def _area(rect):
    return rect.width() * rect.height()


def _shallow(rects, window_rect):
    """最内层仍几乎是整个窗口：等于没取到元素。"""
    return not rects or _area(rects[-1]) * 10 >= _area(window_rect) * 9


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
        """node 之下含鼠标的最深一串矩形，以及它是否落在实际控件上。

        同层重叠先看弹窗，再按控件类型和面积选择；走到底只是没有子元素的空容器（窗格/分组）时，
        换同层其他含鼠标的子元素往下试：任务栏上有盖在图标上方的空整组容器，图标在另一个和
        任务栏等宽的子元素下面（2026-11 真机第三轮）；Chromium 也有和内容等大的空子窗口。
        按钮、滚动条这类实际控件即使没有子元素也直接用。都只到空容器时取最内层最小的那条。
        最多看 _UIA_VISITS 个节点，防止大树上走太久。
        """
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
            self._wide[node.value] = CellGrid(tuple(r for _, r in kids)), wrappers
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
                kids[-1] = (element, QRect(rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top))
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


def _try_init_msaa():
    try:
        return _Accessibility()
    except OSError:
        return None

