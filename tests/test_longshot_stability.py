"""合成短框、原生像素与被打断的采样，不读取真实桌面。"""

from contextlib import contextmanager
from threading import Event, get_ident
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame
from capture import longshot_engine as engine
from capture.longshot import LongShotFlow, MAX_STITCH_LENGTH
from capture.longshot_engine import ScrollSequence, EngineState, TrackStatus
from capture.longshot_platform import pixmap_bgra
from tests.longshot_support import (Replay, Desktop, context_matches, raw_overlap, measured_shift, drain,
                                    image_of, observe, running, automatic, wait)
from styles import apply_theme, tokens as T


def texture(rows, width=240):
    return np.random.default_rng(702).integers(10, 246, (rows, width, 3), dtype=np.uint8)


def pixmap(rows, dpr=1):
    image = QImage(rows.data, rows.shape[1], len(rows), rows.strides[0], QImage.Format_RGB888)
    pm = QPixmap.fromImage(image.copy())
    pm.setDevicePixelRatio(dpr)
    return pm


@pytest.fixture
def session(qapp, request):
    height = getattr(request, 'param', 216)
    page = texture(1400)
    shot = pixmap(page[:720 if height == 216 else 1080], 1.5)
    screen = QRect(0, 0, 160, round(shot.height()/1.5))
    desktop = DesktopCapture([ScreenFrame(qapp.primaryScreen(), screen, shot, QPoint())])
    rect = QRect(0, 120, 160, round(height/1.5))
    pixels = QRect(0, 180, 240, height)
    delivered = []
    flow = LongShotFlow(qapp, delivered.append)
    flow._manager = Desktop(rect)
    flow._manager.capture_region = lambda r, p: shot.copy(p)
    flow.start_region(desktop, rect, pixels)
    flow.engine._timer.stop()
    drain(flow.engine)
    flow._bar.move(500, 0)
    try:
        yield flow, page, delivered
    finally:
        flow.cancel()
        flow.deleteLater()
        qapp.processEvents()


def test_first_hover_and_blink_preserve_baseline(session):
    flow, page, _ = session
    first = pixmap_bgra(pixmap(page[:612]))
    with running(first, region=flow.region_pixels) as (e, send, _):
        automatic(e)
        page[242:255, 30:95] = page[0, 0]
        observe(e, pixmap_bgra(pixmap(page[:612])))
        page[290:305, 110] = page[1, 1]
        observe(e, pixmap_bgra(pixmap(page[:612])))
        assert send.call_count == 1 and e.snapshot.automatic and e.snapshot.track == TrackStatus.LOCKED
        assert not e._increment and np.array_equal(e._worker.sequence.anchor, first)
        assert np.array_equal(e._worker.sequence.inner, first[180:396])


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
    assert raw_overlap(a, b) == 0
    assert measured_shift(a, b) == (height - 16 - shift, 24, 16)
    assert [m.delta for m in context_matches(a, b, 0, height)] == [shift]
    stitcher = Replay()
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
    assert raw_overlap(a, b) == 0
    assert measured_shift(a, b) == (height - shift, 0, 0)
    stitcher = Replay()
    assert stitcher.feed(a) and stitcher.feed(b)
    assert stitcher.result.toImage() == pixmap(np.vstack([before, after[-shift:]]), dpr).toImage()


def test_repeated_noisy_rows_are_ambiguous(qapp):
    repeated = np.tile(texture(48), (12, 1, 1))
    after = repeated[23:535].copy()
    after[:, -8:] = repeated[0, 0]
    after[42:51, 20:72] += 8
    a, b = pixmap(repeated[:512]), pixmap(after)
    assert measured_shift(a, b) == (0, 0, 0)
    stitcher = Replay()
    assert stitcher.feed(a) and not stitcher.feed(b)
    assert stitcher.result.toImage() == a.toImage()


def test_auto_smooth_step_blink_and_unscrollable_target(session):
    flow, page, _ = session
    with running(pixmap_bgra(pixmap(page[:612])), region=flow.region_pixels) as (e, send, _):
        automatic(e)
        observe(e, pixmap_bgra(pixmap(page[:612])))
        e.receipt(-120)
        for i, y in enumerate((30, 70, 150, 150, 150, 150)):
            part = page[y:y + 612].copy()
            part[244:264, 38] = page[0, i]
            if i == 4:
                e._step.last_move -= .11
            observe(e, pixmap_bgra(pixmap(part)))
        assert e.snapshot.automatic and e.snapshot.viewport_range[0] == 150
        assert send.call_args.args[1] == .5 and send.call_count == 2
        e.receipt(-60)
        assert e._step.received and not e._step.distance
        e.pause()
        assert e._next == 1 and e._step is None


def test_first_no_motion_is_not_bottom_or_recovery(session):
    flow, page, _ = session
    first = pixmap_bgra(pixmap(page[:612]))
    with running(first, region=flow.region_pixels) as (e, send, _):
        automatic(e)
        observe(e, first)
        e.receipt(-120)
        e._step.received -= .36
        observe(e, first)
        assert e.snapshot.state == EngineState.PAUSED and e.snapshot.track == TrackStatus.LOCKED
        assert '当前位置无法滚动' in e.snapshot.status_text


def test_manual_worker_drains_latest_frame_before_finish(session, qapp, monkeypatch):
    flow, page, delivered = session
    e = flow.engine
    entered, release = Event(), Event()
    ui = get_ident()
    advance = ScrollSequence.advance

    def delayed(self, frame):
        assert isinstance(frame.pixels, np.ndarray) and get_ident() != ui
        entered.set()
        assert release.wait(3)
        return advance(self, frame)

    monkeypatch.setattr(ScrollSequence, 'advance', delayed)
    e._wheel(-1)
    flow._manager.capture_region = lambda r, p: pixmap(page[64:676], 1.5)
    e.capture_tick()
    assert entered.wait(2)
    flow._manager.capture_region = lambda r, p: pixmap(page[128:740], 1.5)
    e.capture_tick()
    e.finish()
    assert not delivered and e.snapshot.state == EngineState.FINISHING
    release.set()
    wait(lambda: delivered)
    assert len(delivered) == 1 and delivered[0].toImage() == pixmap(page[180:524]).toImage()
    assert not flow.is_active and e._worker is None


def test_small_manual_wheel_without_reference_and_cancel(session, qapp):
    _, page, _ = session
    with running(pixmap_bgra(pixmap(page[180:396]))) as (e, _, delivered):
        e.resume()
        e._wheel(-1)
        e.manager.capture_region = lambda r, p: pixmap(page[193:409], 1.5)
        e.capture_tick()
        e.cancel()
        qapp.processEvents()
        assert not delivered and e._worker is None and not e._timer.isActive()


def _assert_tail_commit_and_undo_are_fifo_before_finish(test_session, qapp, monkeypatch, undo):
    flow, page, delivered = test_session
    e = flow.engine
    original = engine.LongShotWorker._process
    entered, release = Event(), Event()
    tail_calls = [0]

    def blocked(worker, kind, data, seed):
        if kind == 'tail':
            tail_calls[0] += 1
            if tail_calls[0] == (2 if undo else 1):
                entered.set()
                assert release.wait(3)
        return original(worker, kind, data, seed)

    monkeypatch.setattr(engine.LongShotWorker, '_process', blocked)
    e.pause()
    e.update_tail_drag(24, True)
    if undo:
        drain(e)
        e.undo_tail()
    assert entered.wait(2)
    e.finish()
    release.set()
    wait(lambda: delivered)
    expected = page[180:396] if undo else page[180:420]
    expected_image = QImage(expected.data, expected.shape[1], len(expected), expected.strides[0], QImage.Format_RGB888).convertToFormat(QImage.Format_RGB32)
    expected_image.setDevicePixelRatio(1.5)
    assert delivered[0].toImage() == expected_image


@pytest.mark.parametrize('undo', [False, True])
def test_tail_fifo_cases(session, qapp, monkeypatch, undo):
    _assert_tail_commit_and_undo_are_fifo_before_finish(session, qapp, monkeypatch, undo)


def drag(flow, dy, *, settle=True):
    grip = flow._handle
    start = grip.rect().center()
    finish = grip.mapToGlobal(start) + QPoint(38, dy)
    QTest.mousePress(grip, Qt.LeftButton, pos=start)
    QTest.mouseMove(grip, grip.mapFromGlobal(finish))
    QTest.mouseRelease(grip, Qt.LeftButton, pos=grip.mapFromGlobal(finish))
    if settle:
        drain(flow.engine)


@contextmanager
def pending_redrag(flow, first, second):
    e = flow.engine
    entered, release = Event(), Event()
    process = engine.LongShotWorker._process

    def blocked(worker, kind, data, seed):
        if kind == 'tail':
            entered.set()
            assert release.wait(3)
        return process(worker, kind, data, seed)

    with (patch.object(engine.LongShotWorker, '_process', blocked),
          patch.object(engine.platform, 'native_windows', return_value=True),
          patch.object(e, '_verify', return_value=None),
          patch.object(e.manager, 'cursor_position', lambda: QPoint(80, flow._handle.bottom))):
        drag(flow, first, settle=False)
        wait(entered.is_set)
        try:
            drag(flow, second, settle=False)
            assert e._release.isActive()
            yield
        finally:
            release.set()
        wait(lambda: not e._release.isActive() and e.snapshot.state == EngineState.PAUSED)


@pytest.mark.parametrize('session, first, second, expected', [(216, 60, -40, 246), (600, 20, 40, 690)],
                         indirect=['session'])
def test_redrag_while_first_release_is_in_flight(session, first, second, expected):
    flow, page, delivered = session
    e = flow.engine
    with pending_redrag(flow, first, second):
        assert e.snapshot.size_px == (240, expected)
        updates, previews = [], []
        e.snapshotChanged.connect(updates.append)
        e.previewUpdated.connect(previews.append)
    assert all(s.size_px == (240, expected) and s.state == EngineState.TAIL_DRAG for s in updates[:-1])
    assert len(previews) == 1
    flow._bar._finish_button.click()
    wait(lambda: delivered)
    assert flow.region_pixels == QRect(0, 180, 240, expected)
    assert delivered[0].toImage() == pixmap(page[180:180+expected], 1.5).toImage()


@pytest.mark.parametrize('session', [600], indirect=True)
def test_unreadable_redrag_waits_for_committed_tail_before_resume(session):
    flow, page, delivered = session
    e, bar = flow.engine, flow._bar
    with pending_redrag(flow, 20, 40):
        assert e.snapshot.size_px == (240, 690)
        with patch.object(e, '_verify', side_effect=OSError('已切窗')) as verify:
            wait(lambda: not e._release.isActive())
            verify.assert_called_once()
        assert e.snapshot.state == EngineState.TAIL_DRAG and not bar._toggle.isEnabled()
    assert e.snapshot.status_text == '原框无法读取，已保留原图'
    assert e.snapshot.size_px == (240, 630) and bar.undo.isVisible()
    bar._toggle.click()
    drain(e)
    e._timer.stop()
    assert e.snapshot.state == EngineState.CAPTURING and e.region.height() == 420
    observe(e, pixmap_bgra(pixmap(page[280:910], 1.5)))
    assert e.snapshot.size_px == (240, 730)
    bar._finish_button.click()
    wait(lambda: delivered)
    assert flow.region_pixels == QRect(0, 180, 240, 630)
    assert delivered[0].toImage() == pixmap(page[180:910], 1.5).toImage()


@pytest.mark.parametrize('mode', ['light', 'dark'])
def test_manual_bottom_handle_tracks_motion_and_drags_without_pause(session, qapp, monkeypatch, mode):
    flow, page, delivered = session
    apply_theme(qapp, mode)
    now = 1.
    monkeypatch.setattr(engine, 'monotonic', lambda: now)
    for offset in (40, 80):
        frame = pixmap_bgra(pixmap(page[offset:offset+612], 1.5))
        observe(flow.engine, frame)
        assert flow._handle.isVisible() and flow.engine.snapshot.can_resize
        assert '到底' not in flow._bar._status.text()
        assert flow._bar._status.text() == '已拼接'
        for _ in range(4):
            now += .15
            observe(flow.engine, frame)
        assert flow._handle.isVisible() and '无需到底' in flow._bar._status.toolTip()
        assert flow.engine.snapshot.can_resize and flow._bar._status.text() == '已拼接'
        assert flow._bar._toggle.text() == '暂停'
    flow._manager.capture_region = lambda r, p: pixmap(page[80:800], 1.5).copy(p)
    drag(flow, 20)
    assert flow._bar.undo.isVisible() and flow._bar._toggle.text() == '继续'
    flow.engine.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:506]).toImage()
    assert delivered[0].devicePixelRatio() == 1.5


def test_drag_before_first_wheel_resumes_with_pointer_on_handle(session, monkeypatch):
    flow, page, delivered = session
    e, bar = flow.engine, flow._bar
    with monkeypatch.context() as patch:
        patch.setattr(engine.platform, 'native_windows', lambda: True)
        patch.setattr(e, '_verify', lambda: None)
        patch.setattr(e.manager, 'cursor_position', lambda: QPoint(80, 304))
        drag(flow, 40)
        wait(lambda: e.snapshot.tail_committed)
    assert bar._toggle.isEnabled() and bar._finish_button.isEnabled()
    assert bar._status.text() == '范围已更新' and bar._size.text() == '240 × 276 px'
    bar._toggle.click()
    drain(e)
    assert e.snapshot.state == EngineState.CAPTURING and e._bounds == QRect(0, 180, 240, 276)
    e.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:456]).toImage()


@pytest.mark.parametrize('mode', ['light', 'dark'])
def test_tail_preview_adjust_undo_finish(session, qapp, mode):
    flow, page, delivered = session
    apply_theme(qapp, mode)
    assert flow._handle.isVisible() and flow.engine.snapshot.can_resize
    flow._toggle()
    assert flow._handle.isVisible()
    drag(flow, 40)
    assert flow._bar._size.text() == '240 × 276 px'
    assert not flow._bar.mode.isEnabled() and flow._bar.undo.isVisible() and flow._bar._toggle.text() == '继续'
    drag(flow, -10)
    assert flow._bar._size.text() == '240 × 261 px'
    flow._bar.undo.click()
    drain(flow.engine)
    assert flow.engine.snapshot.state == EngineState.PAUSED and flow._bar._size.text() == '240 × 216 px'
    assert image_of(flow.engine._worker.sequence.canvas).toImage() == pixmap(page[180:396]).toImage()
    drag(flow, 400)
    flow.engine.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:720]).toImage()
    assert delivered[0].devicePixelRatio() == 1.5


@pytest.mark.parametrize('automatic', [False, True])
def test_resize_resume_matches_each_pixel(session, qapp, automatic, monkeypatch):
    flow, page, delivered = session
    e = flow.engine
    monkeypatch.setattr(engine.QCursor, 'setPos', lambda point: None)
    monkeypatch.setattr(engine.platform, 'focus_scroll_target', lambda *args: 1)
    monkeypatch.setattr(engine.platform, 'find_quiet_cursor_point', lambda *args: e.region.center())
    monkeypatch.setattr(engine.platform, 'send_scroll_step', lambda *args: None)
    if automatic:
        flow._bar.mode.click()
        drain(e)
        assert e.snapshot.automatic
        e._timer.stop()
    observe(e, pixmap_bgra(pixmap(page[60:672], 1.5)))
    flow._manager.capture_region = lambda r, p: pixmap(page[60:780], 1.5).copy(p)
    drag(flow, 60)
    wait(lambda: e.snapshot.tail_committed)
    assert e.snapshot.state == EngineState.PAUSED and e.snapshot.size_px == (240, 366)
    assert flow._bar.undo.isVisible() and flow._bar._toggle.text() == '继续'
    flow._bar._toggle.click()
    drain(e)
    e._timer.stop()
    assert e.snapshot.state == EngineState.CAPTURING and e.snapshot.automatic == automatic
    assert e.region == QRect(0, 120, 160, 204)
    assert e._bounds == QRect(0, 180, 240, 306)
    assert not e.snapshot.tail_committed and not flow._bar.undo.isVisible()
    for offset in (110, 175, 245):
        area = e._grabber.physical_rect
        observe(e, pixmap_bgra(pixmap(page[offset:offset+720], 1.5).copy(area)))
        assert e.snapshot.track == TrackStatus.LOCKED
        assert image_of(e._worker.sequence.canvas).toImage() == pixmap(page[180:486+offset]).toImage()
    e.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:731]).toImage()
    assert flow.region_pixels == QRect(0, 180, 240, 306)


def test_resume_rechecks_expanded_anchor(session, qapp):
    flow, page, delivered = session
    drag(flow, 40)
    flow._manager.capture_region = lambda r, p: pixmap(page[2:722], 1.5).copy(p)
    flow._toggle()
    drain(flow.engine)
    assert flow.engine.snapshot.state == EngineState.PAUSED
    assert flow.engine.snapshot.tail_committed and '原框' in flow.engine.snapshot.status_text
    flow.engine.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:456]).toImage()


def test_tail_rejects_moved_original_and_preserves_previous_extension(session, qapp):
    flow, page, delivered = session
    flow._toggle()
    drag(flow, 20)
    flow._manager.capture_region = lambda r, p: pixmap(page[1:721], 1.5).copy(p)
    drag(flow, 40)
    assert '原框未对齐' in flow._bar._status.text() and '…' not in flow._bar._status.text()
    assert '已保留原图' in flow._bar._status.toolTip()
    flow.engine.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:426]).toImage()


def test_bottom_and_height_limit(session, qapp):
    flow, page, delivered = session
    e = flow.engine
    observe(e, pixmap_bgra(pixmap(page[40:652], 1.5)))
    e.pause('疑似已到底')
    assert '疑似已到底' in flow._bar._status.text() and flow._handle.isVisible()
    flow._manager.capture_region = lambda r, p: pixmap(page[40:760], 1.5).copy(p)
    # 真实条带推进到距上限 5 行，而非伪造长度状态。
    long_page = texture(MAX_STITCH_LENGTH + 100)
    long_page[-321:] = page[220:541]
    with running(pixmap_bgra(pixmap(long_page[:MAX_STITCH_LENGTH-5+90])),
                 region=QRect(0, 0, 240, MAX_STITCH_LENGTH-5)) as (engine, _, output):
        engine.pause()
        engine.update_tail_drag(60, True)
        drain(engine)
        engine.finish()
        wait(lambda: output)
        assert output[0].height() == MAX_STITCH_LENGTH
        assert output[0].copy(0, MAX_STITCH_LENGTH-5, 240, 5) == pixmap(page[436:441]).toImage()


@pytest.mark.parametrize('interrupt', ['dpi', 'cancel', 'finish'])
def test_drag_preview_is_not_committed_if_interrupted(session, qapp, interrupt):
    flow, page, delivered = session
    flow._toggle()
    grip = flow._handle
    start = grip.rect().center()
    QTest.mousePress(grip, Qt.LeftButton, pos=start)
    QTest.mouseMove(grip, start + QPoint(0, 20))
    drain(flow.engine)
    assert flow._bar._size.text() == '240 × 246 px'
    assert not flow.engine.snapshot.tail_committed and flow.engine.snapshot.state == EngineState.TAIL_DRAG
    if interrupt == 'cancel':
        flow.cancel()
    elif interrupt == 'dpi':
        flow._screens_changed()
        assert flow._handle is None and not flow._bar.mode.isEnabled()
    else:
        flow.engine.finish()
    # 模拟中断后才松开鼠标，既不能提交旧预览，也不能污染后续窗口的按键状态。
    QTest.mouseRelease(grip, Qt.LeftButton, pos=start + QPoint(0, 20))
    if interrupt == 'cancel':
        qapp.processEvents()
        assert not delivered and flow._handle is None
        return
    flow.engine.finish()
    wait(lambda: delivered)
    assert len(delivered) == 1 and delivered[0].toImage() == pixmap(page[180:396]).toImage()


def test_no_tail_for_gap_relocated_history_or_dpi_change(session, qapp):
    flow, page, delivered = session
    e = flow.engine
    observe(e, pixmap_bgra(pixmap(page[80:692], 1.5)))
    observe(e, pixmap_bgra(pixmap(page[740:1352], 1.5)))
    e.pause()
    assert flow._handle is None
    e.resume()
    e._timer.stop()
    observe(e, pixmap_bgra(pixmap(page[:612], 1.5)))
    assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.viewport_range[0] == 0
    e.pause()
    assert flow._handle is None
    flow._screens_changed()
    e.finish()
    wait(lambda: delivered)
    assert delivered[0].toImage() == pixmap(page[180:476]).toImage()


@pytest.mark.parametrize('change', ['caret', 'hover', 2, 4, 6, -4, 'gradient', 'canvas'])
def test_tail_seam_transaction(qapp, change):
    page = texture(850, 320)
    if change == 'gradient':
        page[640:760, 90:98] = np.arange(120, dtype=np.uint8)[:, None, None]
    with running(pixmap_bgra(pixmap(page)), region=QRect(0, 0, 320, 720)) as (e, _, output):
        e.pause()
        e.update_tail_drag(20, True)
        drain(e)
        assert e.snapshot.extra_rows == 20
        new = page.copy()
        if change == 'caret':
            new[130:160, 85:88] = 0
        elif change == 'hover':
            new[120:136, 60:120] = 128
        elif change == 'canvas':
            # 模拟重定位后采样锚点与保留的交付像素不一致，抓取与锚点完全相同。
            new[719, -1, 2] ^= 1
            e._worker.sequence.inner[719, -1, 0] ^= 1
        else:
            delta = 4 if change == 'gradient' else change
            new[660:760, 90:98] = page[660+delta:760+delta, 90:98]
        e.manager.capture_region = lambda rect, area: pixmap(new).copy(area)
        e.update_tail_drag(40, False)
        drain(e)
        assert np.array_equal(e._worker.tail, pixmap_bgra(pixmap(page[720:740])))
        e.update_tail_drag(50, True)
        drain(e)
        accepted = change in ('caret', 'hover')
        end = 770 if accepted else 740
        assert e.snapshot.size_px == (320, end)
        assert ('原框' in e.snapshot.status_text) == (not accepted)
        e.finish()
        wait(lambda: output)
        assert output[0] == pixmap(page[:end]).toImage()
