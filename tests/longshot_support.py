"""合成卷轴测试共用的像素转换、事件循环与原帧断言。"""

from contextlib import contextmanager
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QPoint, QRect
from PySide6.QtGui import QImage, QPixmap

from capture import DesktopCapture, ScreenFrame
from capture.longshot_canvas import StripCanvas
from capture.longshot_engine import Frame, LongShotEngine, ScrollSequence, TrackStatus
from capture.longshot_match import (MatchResult, MatchVerdict as V, classify_and_match, locate_in_history,
                                    match_with_context)
from capture.longshot_platform import pixmap_bgra


ACCEPT = (V.EXACT, V.TOLERANT)


def wait(predicate):
    deadline = monotonic()+4
    while not predicate() and monotonic() < deadline:
        QCoreApplication.processEvents()
        sleep(.0002)
    assert predicate()


def pixels(image):
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def as_pixmap(bgra):
    a = np.ascontiguousarray(bgra)
    return QPixmap.fromImage(QImage(a.data, a.shape[1], len(a), a.strides[0], QImage.Format_RGB32).copy())


def image_of(canvas):
    image = canvas.materialize()
    image.reinterpretAsFormat(QImage.Format_RGB32)
    return QPixmap.fromImage(image)


def context_matches(a, b, start, span):
    return match_with_context(pixmap_bgra(a), pixmap_bgra(b), start, span)


def context_delta(a, b, start, span):
    matches = context_matches(a, b, start, span)
    if len(matches) == 1 and matches[0].verdict in ACCEPT:
        return matches[0].delta
    if len(matches) == 1 and matches[0].verdict == V.NO_OVERLAP:
        motion = matches[0]
        lo, hi = motion.body_bounds
        if lo < start and hi > start+span and 0 < motion.delta < span:
            # 两侧都有正文时可独立核对框内交叠；引擎仍须复核跨帧位置。
            if raw_overlap(a.copy(0, start, a.width(), span), b.copy(0, start, b.width(), span)) == span-motion.delta:
                return motion.delta
    return 0


def raw_overlap(a, b):
    # 单向逐字节相等只用来证明反例的构造，不参与实际拼接。
    x, y = pixmap_bgra(a), pixmap_bgra(b)
    candidates = [n for n in range(24, min(len(x), len(y))+1) if np.array_equal(x[-n:], y[:n])]
    if len(candidates) == 1 and len(np.unique(x[-candidates[0]:, 0], axis=0)) >= 4:
        return candidates[0]
    return 0


def measured_shift(a, b):
    m = classify_and_match(pixmap_bgra(a), pixmap_bgra(b))
    return (a.height()-m.delta-m.footer, m.header, m.footer) if m.verdict in ACCEPT else (0, 0, 0)


def history_end(pm, frame, **options):
    canvas = StripCanvas()
    canvas.seed(pixmap_bgra(pm))
    m = locate_in_history(canvas.history_index(), pixmap_bgra(frame), **options)
    return m.delta + frame.height() if m.verdict in ACCEPT else 0


class Replay:
    """属性测试按指令直接驱动生产序列，另可独立复验历史定位和给定接缝。"""
    def __init__(self, horizontal=False):
        self.horizontal = horizontal
        self.sequence = None

    @property
    def result(self):
        return image_of(self.sequence.canvas)

    @property
    def viewport_start(self):
        return self.sequence.canvas.viewport_start

    @property
    def height(self):
        return self.sequence.canvas.length

    def relocate(self, pm):
        return self.feed(pm, recover=True)

    def feed(self, pm, reverse=False, *, shift=None, recover=False, position=None):
        data = pixmap_bgra(pm)
        if self.sequence is None:
            self.sequence = ScrollSequence(data, horizontal=self.horizontal, dpr=pm.devicePixelRatio())
            return True
        s = self.sequence
        if recover:
            m = locate_in_history(s.canvas.history_index(), s.rows(data), header=s.stats.header, footer=s.stats.footer)
        elif shift is not None or position is not None:
            delta = shift if shift is not None else position[0]-self.viewport_start
            m = MatchResult(V.EXACT, delta, s.stats.header, s.stats.footer)
        else:
            # 此处单测手动指令的裁尾契约；恢复由上面的显式指令驱动。
            s.track = TrackStatus.LOCKED
            return s.advance(Frame(data, reverse)).verdict in ACCEPT
        return s.commit(s.rows(data), m, reverse, recover).verdict in ACCEPT


class Desktop:
    layout_epoch = 0
    screens = ()

    def __init__(self, rect):
        self.rect = rect

    def cursor_position(self):
        return self.rect.center()

    def screen_at(self, point):
        return QCoreApplication.instance().primaryScreen()

    def physical_screen_at(self, point):
        return self.screen_at(point)

    def physical_to_logical(self, point, screen):
        return point

    def logical_rect_to_physical(self, rect):
        return rect


@contextmanager
def running(seed, *, region=None, horizontal=False):
    app = QCoreApplication.instance()
    pm = as_pixmap(seed)
    region = region or pm.rect()
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), pm.rect(), pm, QPoint())])
    manager = Desktop(region)
    manager.capture_region = lambda rect, area: pm.copy(area)
    output = []
    e = LongShotEngine(manager)
    e.finalized.connect(lambda image, *_: output.append(image))
    with patch('capture.longshot_platform._scroll_window', return_value=(None, 72)), \
            patch('capture.longshot_platform.focus_scroll_target', return_value=72), \
            patch('capture.longshot_platform.verify_scroll_target'), patch('capture.longshot_engine.QCursor.setPos'), \
            patch('capture.longshot_platform.send_scroll_step') as send:
        e.start_session(shot, region, region, QRect, lambda _: 0, lambda: 0)
        e._timer.stop()
        if horizontal:
            e.set_direction(True)
            e._timer.stop()
        wait(lambda: e._worker.sequence is not None)
        try:
            yield e, send, output
        finally:
            e.cancel()
            app.processEvents()


def drain(e):
    worker = e._worker
    wait(lambda: not worker.busy and not worker.queue and not worker.commands)


def automatic(e):
    e.set_mode(True)
    drain(e)
    e._timer.stop()
    assert e.snapshot.automatic


def observe(e, frame, count=1):
    for _ in range(count):
        e.submit_frame(frame)
        drain(e)
