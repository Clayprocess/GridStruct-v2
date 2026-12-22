"""合成短框、原生像素与被打断的采样，不读取真实桌面。"""

from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame
from capture.longshot import ImageStitcher, LongShotFlow, MAX_STITCH_LENGTH
from capture.longshot_matching import context_matches, find_overlap, find_shift
from styles import apply_theme, tokens as T


def texture(rows, width=240):
    return np.random.default_rng(702).integers(10, 246, (rows, width, 3), dtype=np.uint8)


def pixmap(rows, dpr=1):
    image = QImage(rows.data, rows.shape[1], len(rows), rows.strides[0], QImage.Format_RGB888)
    pm = QPixmap.fromImage(image.copy())
    pm.setDevicePixelRatio(dpr)
    return pm


@pytest.fixture
def session(qapp):
    page = texture(1400)
    shot = pixmap(page[:720], 1.5)
    desktop = DesktopCapture([ScreenFrame(qapp.primaryScreen(), QRect(0, 0, 160, 480), shot, QPoint())])
    rect = QRect(0, 120, 160, 144)
    pixels = QRect(0, 180, 240, 216)
    delivered = []
    flow = LongShotFlow(qapp, delivered.append)
    flow._manager = SimpleNamespace(screens=[], cursor_position=rect.center, screen_at=lambda p: qapp.primaryScreen(),
                                    capture_region=lambda r, p: shot.copy(p))
    with patch('capture.wheelhook.WheelHook.start', return_value=True):
        flow.start_region(desktop, rect, pixels)
    qapp.processEvents()
    flow._bar.move(500, 0)
    try:
        yield flow, page, delivered
    finally:
        flow.cancel()
        flow.deleteLater()
        qapp.processEvents()


def test_first_hover_and_blink_refresh_baseline(session):
    flow, page, _ = session
    with patch('capture.longshot.QCursor.setPos'), patch('capture.longshot._focus_scroll_target', return_value=12):
        flow._bar.mode.click()
    page[242:255, 30:95] = page[0, 0]
    flow._sample_frame(pixmap(page[:612], 1.5))
    page[290:305, 110] = page[1, 1]
    flow._sample_frame(pixmap(page[:612], 1.5))
    assert not flow._recovering and flow._auto_timer.isActive() and not flow._has_increment
    assert flow._stitcher.result.toImage() == pixmap(page[180:396]).toImage()
    assert flow._reference.toImage() == pixmap(page[:612]).toImage()


@pytest.mark.parametrize('height', [216, 512, 830])
def test_consensus_keeps_native_rows_under_noise(qapp, height):
    shift = height // 4
    page = texture(height + shift)
    before = page[:height].copy()
    after = page[shift:].copy()
    after[:24] = before[:24]
    after[-16:] = before[-16:]
    after[:, -12:] = page[0, 0]
    after[45:60, 30:92] = page[1, 0]
    after[95:112, 140] = page[2, 0]
    after[::3, ::2] += 2
    a, b = pixmap(before), pixmap(after)
    assert find_overlap(a, b) == 0
    assert find_shift(a, b) == (height - 16 - shift, 24, 16)
    assert [m.delta for m in context_matches(a, b, 0, height)] == [shift]
    stitcher = ImageStitcher()
    assert stitcher.feed(a) and stitcher.feed(b)
    expected = np.vstack([before[:-16], after[-16 - shift:]])
    assert stitcher.result.toImage() == pixmap(expected).toImage()


@pytest.mark.parametrize('width', [64, 240])
def test_short_context_scrollbar_does_not_move_fixed_margins(qapp, width):
    page = texture(700, width)
    after = page[52:].copy()
    after[:240] = page[:240]
    after[416:] = page[416:648]
    after[260:275, 10:width // 2] = page[0, 0]
    after[:, -10:] = page[1, 1]
    after[::3, ::2] += 2
    motions = context_matches(pixmap(page[:648]), pixmap(after), 216, 216)
    assert [(m.delta, m.header, m.footer) for m in motions] == [(52, 24, 16)]


@pytest.mark.parametrize('layout', ['CNY', '', 'Edit | Delete', 'chapters', 'cards'],
                         ids=['currency', 'empty-grid', 'order-actions', 'hidpi-chapters', 'hidpi-cards'])
def test_scrollbar_does_not_hide_unique_content(qapp, layout):
    dpr = 2 if layout in ('chapters', 'cards') else 1
    height, shift = 480 * dpr + 1, 107 * dpr + 1
    paper, ink, rule, thumb = (QColor(T.LIGHT[key]).getRgb()[:3]
                               for key in ('card', 'foreground', 'table_grid', 'muted_foreground'))
    page = np.full((height + shift, 760 * dpr, 3), paper, dtype=np.uint8)
    width = page.shape[1]
    # 使用内置矢量字形，避免离屏环境的系统字体缺失把不同编号画成相同方框。
    def text(value, x, y):
        cv2.putText(page, value, (x * dpr, y), cv2.FONT_HERSHEY_SIMPLEX, .55 * dpr, ink, dpr, cv2.LINE_AA)

    if layout == 'cards':
        rng = np.random.default_rng(72)
        for y in range(0, len(page), 160):
            card = page[y:y + 144, 20:-20]
            colors = rng.integers(0, 256, (3, 5, 3), dtype=np.uint8)
            card[:] = cv2.resize(colors, (card.shape[1], len(card)), interpolation=cv2.INTER_CUBIC)
        page = cv2.GaussianBlur(page, (15, 15), 3)
    elif layout == 'chapters':
        for row, y in enumerate(range(0, len(page), 80)):
            cv2.line(page, (0, y), (width, y), rule, 4)
            text(f'Chapter {row + 1}: invoice {row * 7919:07d} / order {row * 757:06d}', 25, y + 52)
    else:
        for x in (20, 260, 500, 740):
            cv2.line(page, (x, 0), (x, len(page)), rule)
        for row, y in enumerate(range(0, len(page), 32)):
            cv2.line(page, (0, y), (width, y), rule)
            text(f'{row * 7919:08d}', 36, y + 23)
            text(f'{row * 123.57:,.2f}', 276, y + 23)
            text(layout, 516, y + 23)
    before, after = page[:height].copy(), page[shift:].copy()
    before[:, -12:] = after[:, -12:] = rule
    before[:90, -12:] = after[12:102, -12:] = thumb
    a, b = pixmap(before, dpr), pixmap(after, dpr)
    assert find_overlap(a, b) == 0
    assert find_shift(a, b) == (height - shift, 0, 0)
    stitcher = ImageStitcher()
    assert stitcher.feed(a) and stitcher.feed(b)
    assert stitcher.result.toImage() == pixmap(np.vstack([before, after[-shift:]]), dpr).toImage()


def test_repeated_noisy_rows_are_ambiguous(qapp):
    repeated = np.tile(texture(48), (12, 1, 1))
    after = repeated[23:535].copy()
    after[:, -8:] = repeated[0, 0]
    after[42:51, 20:72] += 8
    a, b = pixmap(repeated[:512]), pixmap(after)
    assert find_shift(a, b) == (0, 0, 0)
    stitcher = ImageStitcher()
    assert stitcher.feed(a) and not stitcher.feed(b)
    assert stitcher.result.toImage() == a.toImage()


def test_auto_smooth_step_blink_and_unscrollable_target(session):
    flow, page, _ = session
    flow._bar.mode.setChecked(True)
    flow._begin_sampling(False)
    for y in (30, 70, 150, 150, 150, 150):
        part = page[y:y + 612].copy()
        part[244:264, 38] = page[0, flow._samples]
        flow._sample_frame(pixmap(part, 1.5))
    assert not flow._sample_timer.isActive() and flow._auto_timer.interval() < 650
    assert flow._stitcher.viewport_start == 150
    flow._manager.capture_region = lambda *args: pixmap(page[150:762], 1.5)
    with patch('capture.longshot._check_scroll_target'), patch('capture.longshot._send_scroll') as send:
        flow._auto_tick()
    assert send.call_args.args[1] == .5
    flow._on_injected_wheel(-60)
    assert flow._sample_timer.isActive() and not flow._auto_pending
    flow._enter_recovery()
    assert flow._settled_step == 0


def test_first_no_motion_is_not_bottom_or_recovery(session):
    flow, _, _ = session
    flow._bar.mode.setChecked(True)
    flow._begin_sampling(False)
    flow._sample_frame()
    flow._sample_deadline = -1
    flow._sample_frame()
    assert not flow._running and not flow._recovering
    assert '当前位置无法滚动' in flow._bar._status.text()


def test_manual_worker_drains_latest_frame_before_finish(session, qapp, monkeypatch):
    flow, page, delivered = session
    entered, release = Event(), Event()
    ui = get_ident()
    feed = ImageStitcher.feed

    def delayed(self, frame, *args, **kwargs):
        assert isinstance(frame, QImage) and get_ident() != ui
        entered.set()
        assert release.wait(3)
        return feed(self, frame, *args, **kwargs)

    monkeypatch.setattr(ImageStitcher, 'feed', delayed)
    flow._on_wheel(-1)
    assert flow._sample_timer.isActive()
    flow._manager.capture_region = lambda r, p: pixmap(page[64:676], 1.5)
    flow._sample_tick()
    assert entered.wait(2)
    flow._manager.capture_region = lambda r, p: pixmap(page[128:740], 1.5)
    flow._sample_tick()
    release.set()
    flow._finish()
    qapp.processEvents()
    assert len(delivered) == 1 and delivered[0].toImage() == pixmap(page[180:524]).toImage()
    assert not flow.is_active and flow._executor is None


def test_small_manual_wheel_without_reference_and_cancel(session, qapp):
    flow, page, delivered = session
    flow._reference = None
    flow._on_wheel(-1)
    assert flow._sample_timer.isActive()
    flow._manager.capture_region = lambda r, p: pixmap(page[193:409], 1.5)
    flow._sample_tick()
    flow.cancel()
    qapp.processEvents()
    assert not delivered and flow._executor is None and not flow._sample_timer.isActive()


def drag(flow, dy):
    grip = flow._handle
    start = grip.rect().center()
    finish = grip.mapToGlobal(start) + QPoint(38, dy)
    QTest.mousePress(grip, Qt.LeftButton, pos=start)
    QTest.mouseMove(grip, grip.mapFromGlobal(finish))
    QTest.mouseRelease(grip, Qt.LeftButton, pos=grip.mapFromGlobal(finish))


@pytest.mark.parametrize('mode', ['light', 'dark'])
def test_tail_preview_adjust_undo_finish(session, qapp, mode):
    flow, page, delivered = session
    apply_theme(qapp, mode)
    assert flow._handle is None
    flow._toggle_capture()
    assert flow._handle.isVisible()
    drag(flow, 40)
    assert flow._bar._size.text() == '240 × 276 px'
    assert not flow._bar.mode.isEnabled() and flow._bar._toggle.text() == '撤销'
    drag(flow, -10)
    assert flow._bar._size.text() == '240 × 261 px'
    flow._bar._toggle.click()
    assert not flow._running and flow._bar._size.text() == '240 × 216 px'
    assert flow._stitcher.result.toImage() == pixmap(page[180:396]).toImage()
    drag(flow, 400)
    flow._finish()
    qapp.processEvents()
    assert delivered[0].toImage() == pixmap(page[180:720]).toImage()
    assert delivered[0].devicePixelRatio() == 1.5


def test_tail_rejects_moved_original_and_preserves_previous_extension(session, qapp):
    flow, page, delivered = session
    flow._toggle_capture()
    drag(flow, 20)
    flow._manager.capture_region = lambda r, p: pixmap(page[1:721], 1.5).copy(p)
    drag(flow, 40)
    assert '原框' in flow._bar._status.text()
    flow._finish()
    qapp.processEvents()
    assert delivered[0].toImage() == pixmap(page[180:426]).toImage()


def test_bottom_and_height_limit(session, qapp):
    flow, page, delivered = session
    flow._on_wheel(-120)
    flow._sample_frame(pixmap(page[40:652], 1.5))
    flow._on_wheel(-120)
    flow._sample_deadline = -1
    flow._sample_frame(pixmap(page[40:652], 1.5))
    assert '疑似已到底' in flow._bar._status.text() and flow._handle.isVisible()
    flow._manager.capture_region = lambda r, p: pixmap(page[40:760], 1.5).copy(p)
    flow._stitcher._stitched = pixmap(texture(MAX_STITCH_LENGTH - 5), 1.5).toImage()
    flow._stitcher._viewport_end = flow._stitcher.height
    drag(flow, 60)
    flow._finish()
    qapp.processEvents()
    assert delivered[0].height() == MAX_STITCH_LENGTH
    assert delivered[0].copy(0, MAX_STITCH_LENGTH - 5, 240, 5).toImage() == pixmap(page[436:441]).toImage()


@pytest.mark.parametrize('interrupt', ['dpi', 'cancel', 'finish'])
def test_drag_preview_is_not_committed_if_interrupted(session, qapp, interrupt):
    flow, page, delivered = session
    flow._toggle_capture()
    grip = flow._handle
    start = grip.rect().center()
    QTest.mousePress(grip, Qt.LeftButton, pos=start)
    QTest.mouseMove(grip, start + QPoint(0, 20))
    assert flow._bar._size.text() == '240 × 246 px'
    assert flow._tail is None
    if interrupt == 'cancel':
        flow.cancel()
        qapp.processEvents()
        assert not delivered and flow._handle is None
        return
    if interrupt == 'dpi':
        flow._screens_changed()
        assert flow._handle is None and not flow._bar.mode.isEnabled()
    flow._finish()
    qapp.processEvents()
    assert len(delivered) == 1 and delivered[0].toImage() == pixmap(page[180:396]).toImage()


def test_no_tail_for_gap_relocated_history_or_dpi_change(session, qapp):
    flow, page, delivered = session
    flow._on_wheel(-120)
    flow._sample_frame(pixmap(page[80:692], 1.5))
    flow._enter_recovery()
    flow._toggle_capture()
    assert flow._handle is None
    flow._toggle_capture()
    flow._sample_frame(pixmap(page[:612], 1.5))
    assert not flow._recovering and flow._stitcher.viewport_start == 0
    flow._toggle_capture()
    assert flow._handle is None
    flow._screens_changed()
    flow._finish()
    qapp.processEvents()
    assert delivered[0].toImage() == pixmap(page[180:476]).toImage()
