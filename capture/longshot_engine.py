"""长截图：GUI 只调度采样和输入；单一有序线程拥有所有定位、条带和预览。"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from enum import Enum
from statistics import median
from threading import Condition, RLock, Thread
from time import monotonic
import weakref

import numpy as np
from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCursor, QGuiApplication, QImage, QRegion

from . import longshot_platform as platform
from .longshot_canvas import MAX_STITCH_LENGTH, CommitStats, StripCanvas
from .longshot_match import (
    MatchResult, MatchVerdict as V, classify_and_match, context_consistent, locate_in_history,
    match_with_context, plan_overlay_patches,
)
from .longshot_seam import verify_tail_seam
from .wheelhook import WheelHook


_DETACHED = '内容重复/跳帧，请手动微滚对齐'
_LAYOUT = '屏幕已变，请完成或重截'
_BOTTOM = '疑似已到底，可拖底边补截'


class EngineState(Enum):
    IDLE = 'idle'
    CAPTURING = 'capturing'
    PAUSED = 'paused'
    TAIL_DRAG = 'tail_drag'
    FINISHING = 'finishing'


class TrackStatus(Enum):
    LOCKED = 'locked'
    DETACHED_GAP = 'detached_gap'
    DETACHED_AMBIGUOUS = 'detached_ambiguous'


@dataclass(frozen=True)
class EngineSnapshot:
    state: EngineState = EngineState.IDLE
    automatic: bool = False
    horizontal: bool = False
    track: TrackStatus = TrackStatus.LOCKED
    status_text: str = ''
    status_tooltip: str = ''
    size_px: tuple[int, int] = (0, 0)
    viewport_range: tuple[int, int] = (0, 0)
    can_finish: bool = False
    can_switch_direction: bool = False
    can_drag_tail: bool = False
    tail_committed: bool = False
    locked_out: bool = False
    extra_rows: int = 0
    can_resize: bool = False


@dataclass(frozen=True)
class Frame:
    pixels: np.ndarray
    reverse: bool = True
    expected_delta: float | None = None
    timestamp: float = 0
    expected_tolerance: float | None = None
    manual_notches: float = 0
    probe_px: float = 0
    operation: tuple[int, bool] = (0, False)
    backtracking: bool = False
    final: bool = False


class BridgeFrameQueue:
    """调用者在同一条件锁下入队/出队；满载只淘汰与相邻画面最相似的中间帧。"""
    def __init__(self):
        self.items = []

    def __len__(self):
        return len(self.items)

    def push(self, frame):
        self.items.append(frame)
        if len(self.items) > 8:
            h, w = frame.pixels.shape[:2]
            samples = np.stack([f.pixels[::max(1, h//16), ::max(1, w//16), :3][:16, :16]
                                for f in self.items]).astype(np.int16)
            distance = np.abs(np.diff(samples, axis=0)).sum((1, 2, 3))
            self.items.pop(1+int(np.minimum(distance[1:], distance[:-1]).argmin()))

    def pop(self):
        return self.items.pop(0)


@dataclass(frozen=True)
class _Observation:
    rows: np.ndarray
    positions: tuple[int, ...]
    motion: MatchResult


_ACCEPT = (V.EXACT, V.TOLERANT)
_STILL = (V.STATIC, V.IN_PLACE_DYNAMIC)


def _opaque_copy(pixels):
    """Worker 线程复制帧所有权并用连续 uint32 写入不透明 alpha。"""
    if pixels.shape[-1] != 4:
        return pixels.copy(order='C')
    result = pixels.copy(order='C')
    words = result.view(np.uint32).reshape(-1)
    words |= np.uint32(0xFF000000)
    return result


class ScrollSequence:
    """单个方向的可交付前缀。参考带只提供绝对位置证据，不是像素来源。"""
    def __init__(self, seed, *, horizontal=False, dpr=1., start=0, span=None):
        self.horizontal = horizontal
        self.dpr = dpr
        self.anchor = self.rows(_opaque_copy(seed))
        self.start, self.span = start, span or len(self.anchor)
        self.canvas = StripCanvas(horizontal=horizontal, dpr=dpr)
        self.stats = self.canvas.seed(self.rows(self.inner))
        self.previous = self.rivals = None
        self._gap = None
        self.track = TrackStatus.LOCKED
        self.reset_hold()

    def rows(self, frame):
        return frame.swapaxes(0, 1) if self.horizontal else frame

    @property
    def inner(self):
        return self.anchor[self.start:self.start+self.span]

    def aligned_tail(self, pixels):
        return (self.track == TrackStatus.LOCKED and self.stats.viewport_end == self.stats.total_length
                and verify_tail_seam(self.inner, pixels[:self.span], footer=self.stats.footer,
                                     canvas_bands=self.canvas.tail_bands(), dpr=self.dpr).accepted)

    def extend(self, sample, start, tail):
        inner = sample[start:start+self.span+len(tail)]
        if not self.aligned_tail(inner) or not np.array_equal(inner[self.span:, :, :3], tail[:, :, :3]):
            return False
        self.stats = self.canvas.extend_viewport(tail)
        self.start, self.span = start, len(inner)
        self.anchor = _opaque_copy(sample)
        self.previous = self.rivals = self._gap = None
        self.reset_hold()
        return True

    def _history(self, rows):
        return locate_in_history(self.canvas.history_index(), rows, header=self.stats.header, footer=self.stats.footer)

    def _context(self, sample):
        start, span = self.start, self.span
        base = self.canvas.viewport_start
        prior = self.previous
        direct = match_with_context(self.anchor, sample, start, span)
        if len(direct) == 1 and not direct[0].delta:
            if self.track != TrackStatus.LOCKED:
                history = self._history(sample[start:start+span])
                if history.verdict in _ACCEPT:
                    return history
            return direct[0]
        if not direct:
            if self.track != TrackStatus.LOCKED and prior:
                history = self._history(sample[start:start+span])
                if history.verdict in _ACCEPT and abs(history.delta) >= span:
                    pos = base + history.delta
                    lo, hi = prior.motion.body_bounds
                    first = max(lo, start-pos+history.header)
                    last = min(hi, start+self.canvas.length-pos-history.footer)
                    if self.canvas.history_index().agrees(pos+first-start, sample[first:last]):
                        return history
            return MatchResult(V.NO_OVERLAP)
        if direct[0].verdict == V.TOLERANT:
            return direct[0]

        def agrees(rows, delta, motion):
            return context_consistent(rows, sample, delta, start, span, motion)

        def possible(pos, motion):
            return (pos >= 0 and agrees(self.anchor, pos-base, motion)
                    and (not prior or agrees(prior.rows, pos-prior.positions[0], prior.motion)))

        # 只允许当前锚点授权；较早视口即使不足以独立提名，也能以交集排除假解。
        choices = {base+m.delta: m for m in direct}
        if prior:
            prev, = prior.positions
            choices = {p: m for p, m in choices.items() if agrees(prior.rows, p-prev, prior.motion)}
            links = match_with_context(prior.rows, sample, start, span)
            for link in links:
                pos = prev + link.delta
                if pos not in choices and pos >= 0 and agrees(self.anchor, pos-base, prior.motion):
                    choices[pos] = None
        if self.rivals and len(self.rivals.positions) == 1:
            old = self.rivals
            choices = {p: m for p, m in choices.items() if agrees(old.rows, p-old.positions[0], old.motion)}
        if not choices:
            return MatchResult(V.CONFLICT)
        pos, motion = next(iter(choices.items()))
        if len(choices) == 1 and motion and prior and pos > base:
            period = pos-prev
            lo, hi = motion.body_bounds
            if (0 < period < hi-lo and context_consistent(sample, sample, period, start, span, motion, period=True)
                    and possible(pos+period, motion)):
                choices[pos+period] = None
        if len(choices) != 1 or not motion:
            if not self.rivals and motion:
                self.rivals = _Observation(sample, tuple(choices), motion)
            return MatchResult(V.AMBIGUOUS)
        # 周期副本离开视野不算消歧；必须有新交集排除它，或退回全部候选之前补采。
        if self.rivals:
            old = self.rivals
            if len(old.positions) > 1:
                links = match_with_context(old.rows, sample, start, span)
                if not links or any(p != pos and possible(p, old.motion)
                                    for m in links for origin in old.positions for p in (origin+m.delta,)):
                    return MatchResult(V.AMBIGUOUS)
            remaining = tuple(p for p in old.positions if agrees(old.rows, pos-p, old.motion))
            if not remaining:
                return MatchResult(V.AMBIGUOUS)
            if len(remaining) == 1 and remaining[0] > pos:
                self.rivals = _Observation(old.rows, remaining, old.motion)
            else:
                self.rivals = None
        lo, hi = motion.body_bounds
        if 2*abs(motion.delta) > hi-lo or abs(motion.delta) > span-motion.header-motion.footer:
            if (self.track == TrackStatus.LOCKED and 2*motion.delta <= hi-lo
                    and pos > self.canvas.length-motion.header-motion.footer):
                self.previous = _Observation(sample, (pos,), motion)
            if self.canvas.preserve_tail or self.track != TrackStatus.LOCKED:
                history = self._history(sample[start:start+span])
                if history.verdict in _ACCEPT and history.delta == motion.delta:
                    return history
            return MatchResult(V.NO_OVERLAP, motion.delta)
        return MatchResult(V.EXACT, motion.delta, motion.header, motion.footer, motion.seam_row,
                           body_bounds=motion.body_bounds)

    def reset_hold(self):
        self._held = 0
        self._held_since = self._travel = self._offset = self._projected = 0
        self._operation = None

    def _hold(self, frame, motion):
        # 只有近屏周期的边缘副本可能靠微滚消歧。密集重复行、候选溢出或
        # 框外证据冲突无法估计安全步幅，保持原有的立即脱锁行为。
        height = self.span-motion.header-motion.footer
        if frame.final or motion.period*4 < 3*height:
            return False
        now = frame.timestamp or monotonic()
        # 自动回执超时切手动时 generation 不变，也要开始新的暂缓窗口。
        if frame.operation != self._operation:
            self.reset_hold()
            self._operation = frame.operation
            self._held_since = now
        # 候选相对于未动的锚点，只累计相邻差值，绝不据此写入画布。
        offset = min(motion.competitors, key=abs)
        changed = not self._held or offset != self._offset
        self._travel += abs(offset-self._offset)
        self._offset = offset
        self._held += 1
        self._projected = max(self._travel, self._projected, abs(frame.expected_delta or 0))
        if changed:
            self._projected += frame.probe_px
        return self._held < 6 and now-self._held_since < .5 and self._projected <= height-48

    def _recover_gap(self, sample, motion, frame):
        gap = self._gap
        if self.canvas.viewport_start+motion.delta+self.span <= self.canvas.length:
            history = self._history(sample)
            return history if history.verdict in _ACCEPT else gap.motion

        if gap.motion.unverifiable:
            # 缺口后 +1 行就可能让 +648 的副本变成看似唯一的 +25。反向回执
            # 仅允许复核，必须同时看到原缺口帧和新帧在真实回退位置的交集。
            if not frame.backtracking and frame.manual_notches >= 0:
                return gap.motion
            shift = motion.delta-gap.motion.delta
            if shift >= 0 or not context_consistent(gap.rows, sample, shift, 0, self.span, motion, period=True):
                return gap.motion
            # 缺口帧若也能按小步副本解释当前交集，就没有证据证明已回退。
            for rival in gap.positions:
                if (rival not in gap.motion.unverifiable
                        and context_consistent(gap.rows, sample, motion.delta-rival, 0, self.span, motion)):
                    return gap.motion
        else:
            # 普通失配可能只是无关的过渡帧。若两帧仍可配准，则须能解释
            # 从缺口退回锚点覆盖范围的行程，不能靠继续前滚的副本增长。
            link = classify_and_match(gap.rows, sample, header_hint=self.stats.header,
                                      footer_hint=self.stats.footer)
            body = self.span-self.stats.header-self.stats.footer
            returned = link.verdict in _ACCEPT and link.delta < 0 and motion.delta-link.delta >= body-48
            if link.verdict != V.NO_OVERLAP and not returned:
                return gap.motion
        return motion

    def advance(self, frame: Frame):
        sample = self.rows(_opaque_copy(frame.pixels))
        inner = sample[self.start:self.start+self.span]
        context = self.span != len(sample)
        if context:
            motion = self._context(sample)
        else:
            motion = classify_and_match(self.inner, inner, header_hint=self.stats.header,
                                        footer_hint=self.stats.footer, expected_delta=frame.expected_delta,
                                        expected_tolerance=frame.expected_tolerance)
            if self._gap and motion.verdict in _ACCEPT:
                motion = self._recover_gap(sample, motion, frame)
            elif self.track != TrackStatus.LOCKED and motion.verdict in _STILL:
                history = self._history(inner)
                if history.verdict in _ACCEPT:
                    motion = history
            elif (motion.verdict == V.NO_OVERLAP and not motion.unverifiable
                  and self.canvas.length > self.span):
                history = self._history(inner)
                if history.verdict != V.NO_OVERLAP:
                    motion = history
        detached = self.track != TrackStatus.LOCKED
        if not detached and motion.verdict == V.AMBIGUOUS and self._hold(frame, motion):
            return motion
        self.reset_hold()
        return self.commit(sample, motion, frame.reverse, detached)

    def commit(self, sample, motion, reverse, detached):
        inner = sample[self.start:self.start+self.span]
        context = self.span != len(sample)
        if motion.verdict in _STILL:
            # 脱锁后同一歧义帧的静止/悬停只代表未变化，不是历史唯一定位。
            if not detached:
                self.track = TrackStatus.LOCKED
            return motion
        if motion.verdict in _ACCEPT:
            pos = self.canvas.viewport_start + motion.delta
            overlap = min(self.span, self.canvas.length-pos)-motion.header-motion.footer
            if (self.canvas.preserve_tail or motion.delta <= -self.span) and overlap > 0 and motion.verdict == V.EXACT:
                body = inner[motion.header:motion.header+overlap]
                if not self.canvas.history_index().agrees(pos+motion.header, body):
                    motion = MatchResult(V.CONFLICT)
        if motion.verdict in _ACCEPT:
            patches = plan_overlay_patches(self.inner, inner, motion.delta, motion.header, motion.seam_row)
            stats = self.canvas.apply_match(self.rows(inner), motion, reverse_trim=reverse and not detached,
                                            relocate_only=detached and pos+self.span <= self.canvas.length,
                                            patches=patches)
            if stats:
                if context and (not detached or stats.total_length != self.stats.total_length):
                    self.previous = _Observation(self.anchor, (self.stats.viewport_start,), motion)
                self.stats, self.anchor = stats, sample
                self.track = TrackStatus.LOCKED
                self._gap = None
                return motion
            motion = MatchResult(V.NO_OVERLAP)
        if (not context and motion.verdict == V.NO_OVERLAP
                and (not self._gap or (motion.unverifiable and not self._gap.motion.unverifiable))):
            self._gap = _Observation(sample, motion.competitors, motion)
        self.track = (TrackStatus.DETACHED_GAP if motion.verdict == V.NO_OVERLAP
                      else TrackStatus.DETACHED_AMBIGUOUS)
        return motion


@dataclass(frozen=True)
class _Result:
    stats: CommitStats
    track: TrackStatus
    motion: MatchResult | None = None
    preview: QImage | None = None
    elapsed: float = 0
    timestamp: float = 0
    extra: int = 0
    message: str = ''
    manual_notches: float = 0
    seq: int = 0


class _Mailbox(QObject):
    ready = Signal(int, str, object)

    def __init__(self, parent):
        super().__init__(parent)
        self._lock = RLock()
        self._generation = 0
        self._alive = True

    def generation(self, value):
        with self._lock:
            self._generation = value

    def publish(self, generation, kind, result):
        # 信号桥始终属于 GUI 引擎；Worker 只持有弱引用，旧代次在投递前丢弃。
        with self._lock:
            if not self._alive or generation != self._generation:
                return
            self.ready.emit(generation, kind, result)



class LongShotWorker(Thread):
    """先在共享只读前缀上试拼；GUI 确认代次后才推进锚点，绝不反向等待。"""
    def __init__(self, generation, seed, preview_size, mailbox):
        super().__init__(daemon=True, name='LongShotWorker')
        self.generation = generation
        self.mail_ref = weakref.ref(mailbox)
        self.condition = Condition()
        self.queue = BridgeFrameQueue()
        self.commands = []
        self.stopped = False
        self.busy = self.accepted = False
        self.seed = seed
        self.preview_size = preview_size
        self.sequence = self.active_seed = None
        self.tail = None

    def invalidate(self, generation, stop=False):
        with self.condition:
            self.generation = generation
            self.stopped = stop
            self.commands.clear()
            self.queue.items.clear()
            self.condition.notify()

    def post(self, kind, data=None):
        with self.condition:
            if kind == 'frame':
                self.queue.push(data)
            else:
                if kind == 'finish':
                    # 完成前须保留桥接帧和已确认的调整，未松手的预览不能写入成图。
                    self.commands = [command for command in self.commands if command[0] != 'drag']
                if kind in ('drag', 'park') and self.commands and self.commands[-1][0] == kind:
                    self.commands.pop()
                self.commands.append((kind, data))
            self.condition.notify()

    def accept(self):
        with self.condition:
            self.accepted = True
            self.condition.notify()

    def _publish(self, generation, kind, result):
        mailbox = self.mail_ref()
        if mailbox is not None:
            mailbox.publish(generation, kind, result)

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopped or self.commands or self.queue)
                if self.stopped:
                    return
                gen, seed = self.generation, self.seed
                if self.queue and (not self.commands or self.commands[0][0] in ('finish', 'drag', 'tail', 'park')):
                    kind, data = 'frame', self.queue.pop()
                else:
                    kind, data = self.commands.pop(0)
                self.accepted = False
                self.busy = True
            try:
                sequence, tail, result = self._process(kind, data, seed)
            except Exception as exc:
                # 后台边界：不能因未捕获异常让完成按钮一直卡在等待状态。
                self._publish(gen, 'error', str(exc))
                self.busy = False
                continue
            with self.condition:
                if gen == self.generation:
                    self._publish(gen, kind, result)
                    self.condition.wait_for(lambda: self.accepted or self.generation != gen)
                if self.accepted:
                    self.sequence, self.tail, self.active_seed = sequence, tail, seed
                elif self.sequence:
                    self.sequence.canvas.invalidate_preview()
                self.busy = False

    def _process(self, kind, data, seed):
        started = monotonic()
        if self.active_seed is not seed:
            pixels, options = seed
            sequence = ScrollSequence(pixels, **options)
        else:
            sequence = copy(self.sequence)
            sequence.canvas = sequence.canvas.branch()
        tail = self.tail
        canvas = sequence.canvas
        if kind == 'finish':
            image = canvas.materialize(tail_bgra=tail)
            image.reinterpretAsFormat(QImage.Format_RGB32)
            return sequence, tail, image
        if kind == 'park':
            try:
                point = platform.find_quiet_cursor_point(sequence.rows(sequence.inner), *data)
            except OSError:
                point = None
            return sequence, tail, point
        message = ''
        motion = None
        seq = 0
        shown = tail
        if kind == 'frame':
            motion = sequence.advance(data)
        elif kind in ('drag', 'tail'):
            data, seq = data
            sequence.reset_hold()
            if data is None:
                shown = None
            elif sequence.aligned_tail(data):
                shown = data[sequence.span:sequence.span+MAX_STITCH_LENGTH-canvas.length].copy()
            else:
                message = '原框未对齐，已保留原图'
            if kind == 'tail':
                tail = shown
        elif kind == 'extend':
            if sequence.extend(*data, tail):
                shown = tail = None
            else:
                message = '原框已变化，请恢复或撤销调整'
        preview = None
        if not motion or motion.verdict in _ACCEPT:
            preview = canvas.render_preview(*self.preview_size, tail_bgra=shown)
        result = _Result(sequence.stats, sequence.track, motion, preview, monotonic()-started,
                         data.timestamp if motion else 0, 0 if shown is None else len(shown), message,
                         data.manual_notches if motion else 0, seq)
        return sequence, tail, result


@dataclass
class _Step:
    notches: float
    sent: float
    received: float = 0
    distance: int = 0
    still: int = 0
    last_move: float = 0
    grace: float = .35
    gaps: int = 0
    corrected: bool = False
    tag: int = 0
    learn: bool = False
    backtracking: bool = False
    probe_offset: int | None = None
    expected_delta: float | None = None
    expected_tolerance: float | None = None


@dataclass
class _ManualScroll:
    """每次实际增长开启新一轮，按采样时间判断停滚，避免把后台积压算作静止。"""
    still: int = 0
    since: float = 0
    bottom_candidate: bool = False

    def observe_still(self, timestamp):
        if not self.still:
            self.since = timestamp
        self.still += 1
        self.bottom_candidate = self.still >= 3 and timestamp-self.since >= .35


class LongShotEngine(QObject):
    snapshotChanged = Signal(object)
    previewUpdated = Signal(QImage)
    finalized = Signal(QImage, QRect, object)
    errorOccurred = Signal(str, str)

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.snapshot = EngineSnapshot()
        self._state = EngineState.IDLE
        self._manual_scroll = None
        self._generation = 0
        self._tail_seq = 0
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._on_timer)
        self._settle = QTimer(self, singleShot=True, interval=200)
        self._settle.timeout.connect(self._last_frame)
        self._release = QTimer(self, singleShot=True)
        self._release.timeout.connect(lambda: self._sample_tail(self._extra, True))
        self._worker = self._hook = self._grabber = None
        self._retiring = set()
        self._mailbox = _Mailbox(self)
        self._mailbox.ready.connect(self._receive, Qt.QueuedConnection)

    @Slot()
    def _on_timer(self):
        # stop() 不能撤销已经排入 GUI 事件队列的 timeout；旧回调不得再抓首帧。
        if self._timer.isActive():
            self.capture_tick()

    @Slot()
    def _hook_finished(self):
        self._retiring.discard(self.sender())

    def start_session(self, capture, region, physical_rect, bar_rect_fn, mask_hwnd_fn, controls_hwnd_fn,
                      preview_size=(400, 180, 1.)):
        if self._state != EngineState.IDLE:
            return
        self.region, self.physical_rect = QRect(region), physical_rect
        self._original_region = QRect(region)
        self._bar, self._mask, self._controls = bar_rect_fn, mask_hwnd_fn, controls_hwnd_fn
        self._target = 0
        self._automatic = self._locked = False
        self._committed = self._extra = 0
        self._track = TrackStatus.LOCKED
        self._step = None
        self._sign = 1
        self._reverse = True
        self._next = 1
        self._small = self._backtracks = 0
        self._rates = []
        self._wheel_notches = 0
        self._last_wheel = -1.
        self._state = EngineState.CAPTURING
        self._seeds = {}
        self.tail_space = 0
        try:
            parts = capture._parts(region, physical_rect)
            full = capture.crop(region, physical_rect)
            pixels = platform.pixmap_bgra(full)
        except (OSError, RuntimeError) as exc:
            self.errorOccurred.emit('无法开始长截图', str(exc))
            self.cancel()
            return
        self.dpr = full.devicePixelRatio()
        self._bounds = capture.pixel_bounds(region, physical_rect)
        for axis, span in ((False, full.height()), (True, full.width())):
            area, start, seed = physical_rect, 0, pixels
            if len(parts) == 1:
                frame, local, origin = parts[0]
                self.tail_screen, self.tail_geometry = frame.screen, frame.geometry
                self._screen_pixels = frame.pixmap.rect().translated(frame.physical_origin)
                self.tail_origin = local.bottom()+1
                self.tail_space = frame.pixmap.height()-self.tail_origin
                if span <= 512:
                    margin = min(span, 216)
                    x, y = (margin, 0) if axis else (0, margin)
                    band = local.adjusted(-x, -y, x, y).intersected(frame.pixmap.rect())
                    area = band.translated(frame.physical_origin)
                    start = (local.x()-band.x()) if axis else (local.y()-band.y())
                    seed = platform.pixmap_bgra(frame.pixmap.copy(band))
            self._seeds[axis] = (seed, dict(horizontal=axis, dpr=self.dpr, start=start, span=span)), area
        self._generation += 1
        self._mailbox.generation(self._generation)
        self._worker = LongShotWorker(self._generation, self._seeds[False][0], preview_size, self._mailbox)
        self._worker.start()
        self._hook = WheelHook()
        if platform.native_windows():
            if not self._hook.start():
                self.errorOccurred.emit('无法开始长截图', '无法响应鼠标滚轮，请重新开始长截图。')
                self.cancel()
                return
            self._hook.wheel.connect(self._wheel, Qt.QueuedConnection)
            self._hook.horizontalWheel.connect(self._horizontal_wheel, Qt.QueuedConnection)
            self._hook.scrollReceipt.connect(self.receipt, Qt.QueuedConnection)
            self._hook.finished.connect(self._hook_finished, Qt.QueuedConnection)
            try:
                _, self._target = platform._scroll_window(self._probe())
            except OSError as exc:
                self.errorOccurred.emit('无法确认滚动窗口', str(exc))
                self.cancel()
                return
        self._select_axis(False)

    def _select_axis(self, horizontal):
        self._horizontal = horizontal
        seed, area = self._seeds[horizontal]
        self._worker.seed = seed
        self._frame_shape = seed[0].shape
        self._span = seed[1]['span']
        width = seed[0].shape[0 if horizontal else 1]
        length = min(self._span, MAX_STITCH_LENGTH)
        self._stats = CommitStats(length, width, 0, length, 0, 0, 0, False, length == MAX_STITCH_LENGTH)
        if self._grabber:
            self._grabber.close()
        try:
            self._grabber = platform.RegionGrabber(self.manager, self.region, area)
        except OSError as exc:
            self.errorOccurred.emit('无法开始长截图', str(exc))
            return
        self._worker.post('seed')
        if self._stats.at_limit:
            self._limit()
        elif self._state == EngineState.CAPTURING:
            self._manual()
        else:
            self._publish('已暂停')

    def _publish(self, text):
        stats = self._stats
        length = stats.total_length + self._extra
        size = (length, stats.width) if self._horizontal else (stats.width, length)
        enabled = not self._locked and self._state in (EngineState.CAPTURING, EngineState.PAUSED)
        aligned = self._track == TrackStatus.LOCKED
        direction = enabled and aligned and not (self._automatic or self._committed or self._increment)
        direction = direction and self.region == self._original_region
        candidate = (self._state == EngineState.CAPTURING and not self._automatic
                     and self._manual_scroll is not None and self._manual_scroll.bottom_candidate)
        resize = (not self._locked and not self._horizontal and aligned and self.tail_space > 0
                  and stats.viewport_end == stats.total_length and self._state != EngineState.FINISHING)
        drag = resize and (candidate or self._state in (EngineState.PAUSED, EngineState.TAIL_DRAG))
        if text == _BOTTOM:
            text = hint = _BOTTOM if drag else '疑似已到底'
        else:
            # 手滚短暂停顿只更新可操作状态，避免在「已拼接」和操作提示之间反复切换。
            hint = text + ('，可拖底边调范围，无需到底' if resize and not self._extra else '')
        if text in ('已拼接', '正在自动滚动') and MAX_STITCH_LENGTH-length < self._span:
            text = hint = f'剩余 {MAX_STITCH_LENGTH-length} px 即达上限'
        if text == _DETACHED:
            hint += '。已保留当前内容，请往回慢滚或拖动滚动条，看到已对齐后小步滚动；仍无法对齐请扩大选区。'
        finish = self._state != EngineState.FINISHING and not self._release.isActive() and not self._settle.isActive()
        snapshot = EngineSnapshot(self._state, self._automatic, self._horizontal, self._track, text, hint,
                                  size, (stats.viewport_start, stats.viewport_end+self._extra),
                                  finish, direction, drag,
                                  bool(self._committed), self._locked, self._extra, resize)
        if snapshot != self.snapshot:
            self.snapshot = snapshot
            self.snapshotChanged.emit(snapshot)

    @property
    def _increment(self):
        return self._stats.total_length > self._span

    def _reset_scroll(self):
        self._release.stop()
        self._last_wheel = -1.
        self._settle.stop()
        self._timer.stop()
        self._manual_scroll = None
        if self._hook is not None:
            self._hook.cancel_scroll()
        self._step = None
        self._backtracks = self._small = 0
        self._next = 1
        self._rates.clear()
        self._wheel_notches = 0

    def _invalidate(self, stop=False):
        self._reset_scroll()
        self._tail_seq += 1
        self._generation += 1
        if self._worker is not None:
            self._worker.invalidate(self._generation, stop)
        self._mailbox.generation(self._generation)
        self._extra = self._committed

    def set_direction(self, horizontal):
        if self.snapshot.can_switch_direction and horizontal != self._horizontal:
            self._invalidate()
            self._select_axis(horizontal)

    def _manual(self, text=''):
        self._automatic = False
        self._step = None
        self._rates.clear()
        self._wheel_notches = 0
        self._reverse = True
        self._timer.start(16)
        if self._track != TrackStatus.LOCKED:
            text = _DETACHED
        if not text and not self._horizontal and self.tail_space and not self._increment:
            recommended = min(round(500*self.dpr), self._screen_pixels.height()//3)
            if self._span < recommended:
                text = '选区较矮，建议慢滚'
        self._publish(text or ('向右' if self._horizontal else '向下') + '滚动开始拼接')

    def set_mode(self, automatic):
        if self._state not in (EngineState.CAPTURING, EngineState.PAUSED) or self._locked or self._committed:
            return
        self._reset_scroll()
        self._state = EngineState.CAPTURING
        if not automatic or self._track != TrackStatus.LOCKED:
            self._manual()
            if automatic:
                self.snapshotChanged.emit(self.snapshot)
            return
        self._automatic = True
        self._publish('正在准备自动滚动')
        self._worker.post('park', (self._bounds, self.manager.logical_rect_to_physical(self._bar()),
                                   self._mask(self.region.center())))

    def pause_for_user(self):
        """按钮按下立即停采，已采集的桥接帧仍按原顺序校验。"""
        if self._state != EngineState.CAPTURING:
            return
        self._timer.stop()
        if self._step or monotonic()-self._last_wheel < .35:
            self._settle.start()
        self._step = None
        self._hook.cancel_scroll()
        self._state = EngineState.PAUSED
        self._publish(self._pause_status())

    def _pause_status(self):
        if self._worker.queue or self._settle.isActive():
            return '已暂停，正在整理'
        return '已暂停' if self._track == TrackStatus.LOCKED else '已暂停，需继续对齐'

    def _last_frame(self):
        # 只接收点击前已发出的滚动惯性，不再发滚轮事件。新滚轮会取消本次收尾。
        area = self._grabber.physical_rect or self._bounds
        pixels = self._read_range(self.region, area)
        if pixels is not None:
            self._worker.post('frame', Frame(pixels, not self._automatic and self._reverse,
                                             timestamp=monotonic(), final=True))
        elif self._state == EngineState.PAUSED and not self._locked:
            self._publish(self._pause_status())

    def pause(self, reason='已暂停'):
        if self._state != EngineState.CAPTURING:
            return
        self._invalidate()
        self._state = EngineState.PAUSED
        self._publish(reason)

    def resume(self):
        if self._state != EngineState.PAUSED or self._locked:
            return
        if not self._committed:
            self.set_mode(self._automatic)
            return
        if self._stats.total_length + self._committed >= MAX_STITCH_LENGTH:
            self._publish('已达长度上限，请撤销调整或完成')
            return
        # 继续前重新读取新视口。短选区的参考带只参与定位，不写入成图。
        rect, bounds, area = self._extended_area()
        pixels = self._read_range(rect, area)
        if pixels is None:
            self._restore_tail()
            return
        self._state = EngineState.TAIL_DRAG
        self._publish('正在核对新范围')
        self._worker.post('extend', (pixels, bounds.top()-area.top()))

    def _extended_area(self):
        bounds = self._bounds.adjusted(0, 0, 0, self._committed)
        margin = min(bounds.height(), 216) if bounds.height() <= 512 else 0
        area = bounds.adjusted(0, -margin, 0, margin).intersected(self._screen_pixels)
        return self.tail_region(self._committed), bounds, area

    def _apply_extension(self, stats):
        rect, bounds, area = self._extended_area()
        extra = self._committed
        try:
            grabber = platform.RegionGrabber(self.manager, rect, area)
        except OSError:
            self.on_layout_changed()
            return
        self._grabber.close()
        self._grabber = grabber
        self._frame_shape = (area.height(), area.width(), 4)
        self.region, self._bounds, self.physical_rect = rect, bounds, bounds
        self.tail_origin += extra
        self.tail_space -= extra
        self._span += extra
        self._stats = stats
        self._committed = self._extra = 0
        self._worker.accept()
        self._state = EngineState.PAUSED
        self.set_mode(self._automatic)

    def _limit(self):
        self._locked = True
        self._invalidate()
        self._state = EngineState.PAUSED
        self._publish(f'已达 {MAX_STITCH_LENGTH} px 上限，请完成')

    def on_layout_changed(self):
        if self._state in (EngineState.IDLE, EngineState.FINISHING):
            return
        self._invalidate()
        self._state = EngineState.PAUSED
        self._locked = True
        self._publish(_LAYOUT)
        self._worker.post('preview')

    def _probe(self):
        visible = QRegion(self.region) - QRegion(self._bar())
        if visible.isEmpty():
            raise OSError('控制条遮住了选区')
        point, pixel = self.region.center(), self._bounds.center()
        if self._bar().contains(point):
            point = max(visible, key=lambda r: r.width()*r.height()).center()
            pixel = self.manager.logical_to_physical(point, self.manager.screen_at(point))
        return platform.WindowProbe(self._mask(point), pixel)

    def _verify(self):
        if self._automatic and self._state == EngineState.CAPTURING:
            cursor = self.manager.cursor_position()
            if not self.region.contains(cursor) or self._bar().contains(cursor):
                raise OSError('鼠标已移出选区')
            platform.verify_scroll_target(self._target, self._mask(cursor))
        elif platform.native_windows():
            probe = self._probe()
            if not self._target:
                _, self._target = platform._scroll_window(probe)
            platform.verify_capture_target(self._target, self._controls(), probe)

    def _park(self, pixel):
        if pixel is None:
            self._manual('无法定位窗口，请手动滚动')
            return
        point = self.manager.physical_to_logical(pixel, self.manager.physical_screen_at(pixel))
        QCursor.setPos(point)
        try:
            self._target = platform.focus_scroll_target(self._mask(point), self._target)
        except OSError:
            self._manual('无法激活窗口，请手动滚动')
            return
        self._timer.start(16)
        self._publish('正在自动滚动')

    @Slot(int)
    def _wheel(self, delta):
        if not self._horizontal or QGuiApplication.keyboardModifiers() & Qt.ShiftModifier:
            self._user_scroll(delta)

    @Slot(int)
    def _horizontal_wheel(self, delta):
        if self._horizontal:
            self._user_scroll(-delta)

    def _user_scroll(self, delta):
        if not delta or self.sender() not in (None, self._hook):
            return
        if self._state != EngineState.CAPTURING:
            if self._settle.isActive():
                self._settle.stop()
                self._publish(self._pause_status() if self._state == EngineState.PAUSED else self.snapshot.status_text)
            return
        cursor = self.manager.cursor_position()
        if self.region.contains(cursor) and not self._bar().contains(cursor):
            if self._automatic:
                self.set_mode(False)
            self._last_wheel = monotonic()
            if self._reverse != (delta > 0):
                self._rates.clear()
                self._wheel_notches = 0
            self._reverse = delta > 0
            if self._dragging():
                self._rates.clear()
                self._wheel_notches = 0
            else:
                self._wheel_notches -= delta/120
            if self._timer.interval() != 16:
                self._timer.setInterval(16)

    def capture_tick(self):
        if self._state != EngineState.CAPTURING:
            return
        gen = self._generation
        try:
            self._verify()
            if self._step and not self._step.received:
                if monotonic()-self._step.sent > 1:
                    self._hook.cancel_scroll()
                    self._manual('窗口未响应，请手动滚动')
                return
            if self._automatic and (self._worker.busy or self._worker.queue):
                return
            # Win32 DIB 只借出可复用视图；非 DIB 后端维持既有 grab_bgra 契约。
            frame = (self._grabber.grab_bgra(normalize=False) if self._grabber.dib
                     else self._grabber.grab_bgra())
            # DIB 缓冲会被下一次 BitBlt 复用，GUI 只做一次连续所有权复制。
            if not frame.flags.owndata or not frame.flags.c_contiguous:
                frame = frame.copy(order='C')
            if gen != self._generation:
                return
            self._verify()
            if frame.shape != self._frame_shape:
                self.on_layout_changed()
                return
            self.submit_frame(frame)
        except platform.LayoutChangedError:
            if gen == self._generation:
                self.on_layout_changed()
        except (OSError, RuntimeError) as exc:
            if gen == self._generation:
                self.pause(str(exc))

    def _learn(self, distance, notches):
        self._rates.append(distance/abs(notches))
        del self._rates[:-5]

    def _dragging(self):
        # 外部滚动条的按键不一定送到 Qt；仅 Windows 实际安装的钩子需要查询全局左键。
        return (QGuiApplication.mouseButtons() & Qt.LeftButton
                or (self._hook.isRunning() and platform._scroll_api().GetAsyncKeyState(1) & 0x8000))

    def _prediction(self, notches):
        if len(self._rates) < 3 or not notches:
            return None, None
        rate = median(self._rates)
        mad = median(abs(sample-rate) for sample in self._rates)
        expected = abs(notches)*rate
        return expected, max(12., 3*1.4826*mad*abs(notches), .35*abs(expected))

    def submit_frame(self, pixels):
        if self._state != EngineState.CAPTURING or self._worker is None:
            return
        expected = tolerance = None
        manual = probe = 0
        step = self._step
        if self._automatic:
            if step and step.received:
                if step.expected_delta is not None:
                    # 平滑滚动已经推进了锚点，整步预测只剩尚未提交的部分。
                    expected = max(0., step.expected_delta-step.distance)
                    tolerance = step.expected_tolerance
                probe = self._prediction(.5)[0] or 0
        else:
            # 积压时中间帧可能被淘汰，无法把滚轮事件可靠地归到某一帧。
            if self._dragging():
                self._rates.clear()
            elif not self._worker.busy and not self._worker.queue:
                manual = self._wheel_notches
                expected, tolerance = self._prediction(manual)
            self._wheel_notches = 0
        self._worker.post('frame', Frame(pixels, not self._automatic and self._reverse,
                                         expected_delta=expected, expected_tolerance=tolerance,
                                         timestamp=monotonic(), manual_notches=manual, probe_px=probe,
                                         operation=(self._generation, self._automatic),
                                         backtracking=bool(step and step.backtracking)))

    def _send(self, notches, corrected=False, *, probe_offset=None):
        try:
            self._verify()
        except OSError as exc:
            self.pause(str(exc))
            return
        self._step = _Step(notches, monotonic(), corrected=corrected, probe_offset=probe_offset)
        tag = self._hook.expect_scroll(round((120 if self._horizontal else -120)*notches), self._horizontal)
        self._step.tag = tag
        try:
            platform.send_scroll_step(self._horizontal, notches*self._sign, tag)
        except OSError:
            self._hook.cancel_scroll()
            self._manual('无法自动滚动，请手动滚动')

    @Slot(int, object)
    def receipt(self, delta, tag=None):
        step = self._step
        if not step or step.received or (tag is not None and tag != step.tag):
            return
        desired = round((120 if self._horizontal else -120)*step.notches)
        if delta == desired:
            step.received = monotonic()
            step.backtracking = tag == step.tag and step.notches < 0
            if tag == step.tag and step.notches > 0 and not step.corrected:
                step.learn = step.probe_offset is None and not self._backtracks
                if step.learn:
                    step.expected_delta, step.expected_tolerance = self._prediction(step.notches)
            else:
                self._rates.clear()
        elif delta == -desired and not step.corrected:
            self._rates.clear()
            self._sign *= -1
            self._send(step.notches, True, probe_offset=step.probe_offset)
        else:
            self._manual('方向不明，请手动滚动')

    def _drive(self, result):
        motion, now = result.motion, result.timestamp
        step = self._step
        if step and (not step.received or now < step.received):
            return
        if self._track != TrackStatus.LOCKED:
            self._rates.clear()
            if (self._track == TrackStatus.DETACHED_AMBIGUOUS or not step or not step.notches
                    or (abs(motion.delta) > self._span and motion.delta not in motion.unverifiable)):
                self._manual()
                return
            step.learn = False
            step.gaps += 1
            # 至少再取一个新样本确认不是合成器的过渡帧，未回执绝不补偿。
            if step.gaps >= 2 and now-step.received >= step.grace:
                if self._backtracks >= 2:
                    self._manual()
                else:
                    self._backtracks += 1
                    self._send(-.5)
            return
        if motion.verdict == V.AMBIGUOUS:
            self._next = .5
            # 回执只证明收到滚轮，合成器可能还反复交付同一帧。
            offset = min(motion.competitors, key=abs)
            if not step or step.probe_offset != offset:
                self._send(self._next, probe_offset=offset)
            return
        if not step:
            if motion.verdict in _STILL:
                self._send(self._next)
            else:
                # 切自动前尚有手滚惯性，等它收敛；这不是一次有回执的注轮。
                self._rates.clear()
                self._step = _Step(0, now, received=now, last_move=now)
            return
        step.gaps = 0
        if motion.delta:
            if motion.delta < 0 or motion.competitors or (step.last_move and step.still):
                step.learn = False
                step.expected_delta = None
                self._rates.clear()
            step.distance += motion.delta
            step.last_move, step.still = now, 0
            return
        step.still += 1
        if motion.bottom_dynamic:
            step.grace = .75
        if step.last_move or step.notches < 0:
            if step.still < 2 or now-(step.last_move or step.received) < .1:
                return
            if step.notches == 0:
                self._send(self._next)
                return
            h = self._span-self._stats.header-self._stats.footer
            if step.learn:
                self._learn(step.distance, step.notches)
            rate = abs(step.distance)/abs(step.notches)
            self._small = self._small+1 if rate < .25*h else 0
            self._next = (.5 if self._backtracks or rate > .45*h else 2 if self._small >= 2 else 1)
            self._backtracks = 0
            self._send(self._next)
        elif now-step.received >= step.grace:
            if step.notches < 1:
                self._send(1)
            elif self._increment:
                self.pause('疑似已到右端' if self._horizontal else _BOTTOM)
            else:
                self.pause('当前位置无法滚动，请手动滚动')

    def _manual_status(self, result, old_track, old_length):
        motion, notches = result.motion, result.manual_notches
        if (old_track != TrackStatus.LOCKED or self._track != TrackStatus.LOCKED
                or motion.verdict == V.AMBIGUOUS or motion.competitors):
            self._rates.clear()
        elif motion.delta:
            if motion.delta*notches > 0 and (notches < 0) == self._reverse:
                self._learn(motion.delta, notches)
            else:
                self._rates.clear()
        if self._stats.total_length > old_length:
            self._manual_scroll = _ManualScroll()
        elif result.motion.verdict not in _STILL:
            # 回滚裁掉尾部后视口仍在画布末端，不能沿用上一轮的增长证据。
            self._manual_scroll = None
        elif self._manual_scroll is not None:
            self._manual_scroll.observe_still(result.timestamp)

        if self._track != TrackStatus.LOCKED:
            return _DETACHED
        if old_track != self._track:
            return '已对齐，可继续滚动'
        if result.motion.delta:
            return '已裁剪，可继续滚动' if self._stats.trimmed else '已拼接'
        return self.snapshot.status_text

    @Slot(int, str, object)
    def _receive(self, generation, kind, result):
        if generation != self._generation:
            return
        if kind == 'error':
            self.errorOccurred.emit('无法继续长截图', result)
            return
        if kind == 'extend' and not result.message and self._state != EngineState.FINISHING:
            self._apply_extension(result.stats)
            return
        # 确认后线程就能取走停靠命令。此前积压的静止帧只参与对齐，不能触发注轮。
        parking = self._automatic and any(cmd == 'park' for cmd, _ in self._worker.commands)
        self._worker.accept()
        if kind == 'finish':
            rect, physical = self.tail_region(self._committed), self.physical_rect
            if self._committed:
                physical = self._bounds.adjusted(0, 0, 0, self._committed)
            self.cancel()
            self.finalized.emit(result, rect, physical)
            return
        if self._state == EngineState.FINISHING and kind != 'tail':
            return
        if kind == 'park':
            if self._state == EngineState.CAPTURING and self._automatic and not self._timer.isActive():
                self._park(result)
            return
        old_track, old_length = self._track, self._stats.total_length
        self._stats, self._track = result.stats, result.track
        text = self.snapshot.status_text
        if kind in ('drag', 'tail', 'extend'):
            # 松手命令按序提交，但只有最后一次拖动能改变当前选择和预览。
            if kind == 'tail':
                self._committed = result.extra
            if kind != 'extend' and result.seq != self._tail_seq:
                return
            self._extra = result.extra
            if kind != 'drag':
                if self._state != EngineState.FINISHING:
                    self._state = EngineState.PAUSED
                text = result.message or ('范围已更新' if self._extra else '已暂停')
        elif kind == 'frame':
            interval = min(48, max(16, round(result.elapsed*1000)))
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
            if self._stats.at_limit:
                self._limit()
                text = self.snapshot.status_text
            elif self._state != EngineState.CAPTURING:
                if self._track != TrackStatus.LOCKED:
                    self._tail_seq += 1
                    self._release.stop()
                    self._extra = self._committed
                    self._state = EngineState.PAUSED
                if self._state == EngineState.PAUSED:
                    text = self._pause_status()
            elif self._automatic:
                if not parking or self._track != TrackStatus.LOCKED:
                    self._drive(result)
                    text = self.snapshot.status_text
            else:
                text = self._manual_status(result, old_track, old_length)
        self._publish(text)
        if result.preview is not None:
            self.previewUpdated.emit(result.preview)

    def tail_region(self, extra):
        rect = QRect(self.region)
        if extra:
            rect.setBottom(min(self.tail_geometry.bottom(), self.tail_geometry.top()+round((self.tail_origin+extra)/self.dpr)-1))
        return rect

    def update_tail_drag(self, extra_rows, final):
        if not self.snapshot.can_resize:
            return
        if self._state == EngineState.CAPTURING:
            # 只在手滚转入补截时作废在途采样，后续拖动和撤销沿用同一命令队列。
            self._invalidate()
        self._tail_seq += 1
        self._state = EngineState.TAIL_DRAG
        extra = max(0, min(extra_rows, self.tail_space, MAX_STITCH_LENGTH-self._stats.total_length))
        self._release.stop()
        if extra and (self._settle.isActive() or self._cursor_over_tail(extra)):
            # 拖动期间只预览边框。松手后等惯性采样和桌面合成结束，不依赖下一次鼠标移动。
            self._extra = extra
            if final:
                self._release.start(max(0, self._settle.remainingTime()) + 120)
            self._publish('正在调整范围')
            return
        self._sample_tail(extra, final)

    def _cursor_over_tail(self, extra):
        if not platform.native_windows():
            return False
        band = self.tail_region(extra)
        band.setTop(self.region.bottom())
        return band.adjusted(-64, -64, 64, 64).contains(self.manager.cursor_position())

    def _sample_tail(self, extra, final):
        data = None
        if extra:
            data = self._read_range(self.tail_region(extra), self._bounds.adjusted(0, 0, 0, extra))
            if data is None:
                self._restore_tail()
                return
        self._publish('正在调整范围')
        self._worker.post('tail' if final else 'drag', (data, self._tail_seq))

    def _read_range(self, rect, area):
        gen = self._generation
        try:
            self._verify()
            pm = self.manager.capture_region(rect, area)
            if gen != self._generation:
                return None
            self._verify()
            if pm.size() != area.size() or pm.devicePixelRatio() != self.dpr:
                raise OSError('原框尺寸改变')
            return platform.pixmap_bgra(pm)
        except (OSError, RuntimeError):
            return None

    def _restore_tail(self):
        # 抓屏期间的布局变化会同步锁定会话，不能冲掉布局提示。
        if self._locked or self._state == EngineState.IDLE:
            return
        self._state = EngineState.PAUSED
        self._extra = self._committed
        self._publish('原框无法读取，已保留原图')
        self._worker.post('preview')

    def undo_tail(self):
        self.update_tail_drag(0, True)

    def finish(self):
        if not self.snapshot.can_finish or self._worker is None:
            return
        self._timer.stop()
        self._step = None
        self._state = EngineState.FINISHING
        self._publish('正在生成长截图…')
        self._worker.post('finish')

    def cancel(self):
        if self._state == EngineState.IDLE and self._worker is None and self._hook is None and self._grabber is None:
            return
        self._invalidate(stop=True)
        self._state = EngineState.IDLE
        if self._hook is not None and self._hook.isRunning():
            # 消息泵收到 WM_QUIT 后异步释放，不能在 GUI 等待钩子线程退出。
            self._retiring.add(self._hook)
            self._hook.request_stop()
        if self._grabber:
            self._grabber.close()
        self._worker = self._hook = self._grabber = None
        self._seeds.clear()
        self._bar = self._mask = self._controls = None
        self.snapshot = EngineSnapshot()
