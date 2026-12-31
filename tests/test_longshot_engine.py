"""离屏打断：屏幕与注入都是合成输入，线程与 Qt 事件交付走生产路径。"""

import gc
from threading import Event, get_ident

import cv2
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QPixmap

from capture import longshot_engine as engine, longshot_platform as platform
from capture.longshot_engine import BridgeFrameQueue, EngineState, TrackStatus
from tests.longshot_support import Desktop, as_pixmap, automatic, drain, observe, running, wait, pixels


@pytest.mark.parametrize('action', ['pause', 'cancel', 'set_mode', 'on_layout_changed'])
@pytest.mark.parametrize('blocked', ['classify_and_match', 'apply_match', 'render_preview'])
def test_interrupted_worker_only_commits_on_same_axis_mode_switch(qapp, monkeypatch, action, blocked):
    page = np.random.default_rng(42).integers(0, 256, (1300, 320, 4), np.uint8)
    page[:, :, 3] = 255
    with running(page[:600]) as (e, send, output):
        ui = get_ident()
        started, release = Event(), Event()
        owner = engine if blocked == 'classify_and_match' else engine.StripCanvas
        original = getattr(owner, blocked)

        def slow(*args, **kwargs):
            assert get_ident() != ui
            started.set()
            assert release.wait(3)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, blocked, slow)
        e.submit_frame(page[70:670])
        assert started.wait(2)
        for y in range(80, 400, 20):
            e.submit_frame(page[y:y+600])
        start = perf_counter()
        if action == 'set_mode':
            e.set_mode(True)
        else:
            getattr(e, action)()
        elapsed = 1000*(perf_counter()-start)
        release.set()
        print(f'{action} during {blocked}: {elapsed:.3f} ms')
        assert elapsed < 20
        if action == 'cancel':
            assert not output and e.snapshot.state == EngineState.IDLE
        else:
            e.finish()
            e.finish()
            wait(lambda: output)
            end = 980 if action == 'set_mode' else 600
            assert len(output) == 1 and np.array_equal(pixels(output[0]), page[:end])


def test_mailbox_dies_only_on_gui_thread_after_slow_cancel(qapp, monkeypatch):
    page = np.random.default_rng(41).integers(0, 256, (1200, 320, 4), np.uint8)
    with running(page[:600]) as (e, _, _):
        entered, release = Event(), Event()
        original = engine.ScrollSequence.advance

        def blocked(sequence, frame):
            entered.set()
            assert release.wait(3)
            return original(sequence, frame)

        monkeypatch.setattr(engine.ScrollSequence, 'advance', blocked)
        destroyed_on = []
        mailbox = e._mailbox
        mailbox.destroyed.connect(lambda: destroyed_on.append(get_ident()), Qt.DirectConnection)
        ui = get_ident()
        del mailbox
        e.submit_frame(page[40:640])
        assert entered.wait(2)
        worker = e._worker
        e.cancel()
        release.set()
        worker.join(3)
        assert not worker.is_alive()
        del worker
        gc.collect()
        assert not destroyed_on
        e.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()
        gc.collect()
        assert destroyed_on == [ui]


def test_stopped_timer_callback_cannot_submit_a_frame(qapp):
    page = np.zeros((600, 320, 4), np.uint8)
    with running(page) as (e, _, _):
        e._timer.stop()
        with patch.object(e, 'capture_tick') as capture:
            e._on_timer()
            capture.assert_not_called()


def test_detached_static_match_never_relocks():
    seed = np.zeros((600, 320, 4), np.uint8)
    sequence = engine.ScrollSequence(seed)
    sequence.track = TrackStatus.DETACHED_AMBIGUOUS
    sequence.commit(seed, engine.MatchResult(engine.V.STATIC), reverse=False, detached=True)
    assert sequence.track == TrackStatus.DETACHED_AMBIGUOUS


def test_detached_ambiguous_survives_slow_timer_dispatch(qapp):
    page = np.random.default_rng(301).integers(0, 256, (1800, 300, 4), np.uint8)
    with running(page[:600]) as (e, _, _):
        automatic(e)
        observe(e, page[:600])
        e.receipt(-120)
        sample = page[1000:1600].copy()
        sample[:, :150] = page[200:800, :150]
        observe(e, sample, 3)
        sleep(.03)
        qapp.processEvents()
        drain(e)
        assert e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS
        assert e.snapshot.status_text == '内容重复/跳帧，请手动微滚对齐'


def test_detached_ambiguous_static_frames_never_relock(qapp):
    row = np.full((60, 320, 4), 255, np.uint8)
    cv2.line(row, (0, 0), (319, 0), (120, 120, 120, 255))
    cv2.putText(row, 'Order 1200  500.00', (18, 35), cv2.FONT_HERSHEY_SIMPLEX, .7,
                (30, 30, 30, 255), 1)
    page = np.tile(row, (30, 1, 1))
    with running(page[:600]) as (e, _, _):
        automatic(e)
        observe(e, page[:600])
        e.receipt(-120)
        for offset in (77, 47, 17):
            frame = page[offset:offset + 600]
            for _ in range(5):
                observe(e, frame)
                assert e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS
                assert not e.snapshot.automatic and not e._step


def test_empty_capture_and_uninitialized_controls_close_cleanly(qapp):
    from capture.screen import DesktopCapture

    e = engine.LongShotEngine(Desktop(QRect(0, 0, 800, 600)))
    errors = []
    e.errorOccurred.connect(lambda *message: errors.append(message))
    e.start_session(DesktopCapture([]), QRect(1050, 200, 300, 300), QRect(1050, 200, 300, 300),
                    QRect, lambda _: 0, lambda: 0)
    assert errors and e.snapshot.state == EngineState.IDLE
    e.pause()
    e.finish()
    e.cancel()


def test_no_overlap_never_becomes_positive_context_delta():
    from unittest.mock import patch
    motion = engine.MatchResult(engine.V.NO_OVERLAP, 200, body_bounds=(0, 500))
    with patch('tests.longshot_support.context_matches', return_value=[motion]), \
            patch('tests.longshot_support.raw_overlap', return_value=16):
        from tests.longshot_support import context_delta
        assert context_delta(QPixmap(40, 40), QPixmap(40, 40), 10, 20) == 0


@pytest.mark.parametrize('action', ['finish', 'recover', 'resume', 'unreadable', 'automatic'])
def test_user_pause_preserves_pending_bridges(qapp, monkeypatch, action):
    page = np.random.default_rng(67).integers(0, 256, (1600, 320, 4), np.uint8)
    page[:, :, 3] = 255
    entered, release = Event(), Event()
    advance = engine.ScrollSequence.advance

    def slow(sequence, frame):
        entered.set()
        assert release.wait(3)
        return advance(sequence, frame)

    with running(page[:600]) as (e, send, output), patch.object(platform, 'find_quiet_cursor_point') as park:
        if action == 'recover':
            observe(e, page[980:1580])
            assert e.snapshot.track == TrackStatus.DETACHED_GAP
        monkeypatch.setattr(engine.ScrollSequence, 'advance', slow)
        e.submit_frame(page[150:750])
        assert entered.wait(2)
        for y in (300, 450, 600, 750, 900):
            e.submit_frame(page[y:y+600])
        try:
            if action in ('resume', 'unreadable', 'automatic'):
                e._last_wheel = engine.monotonic()
            e.pause_for_user()
            assert not e._timer.isActive() and e.snapshot.state == EngineState.PAUSED
            assert '整理' in e.snapshot.status_text and len(e._worker.queue) == 5
            if action == 'resume':
                e.resume()
                e.submit_frame(page[900:1500])
            elif action == 'unreadable':
                with patch.object(e, '_verify', side_effect=OSError('已切窗')) as verify:
                    wait(lambda: e.snapshot.can_finish)
                    verify.assert_called_once()
            elif action == 'automatic':
                park.return_value = e.region.center()
                e.set_mode(True)
                e.set_mode(True)
            if action != 'automatic':
                e.finish()
        finally:
            release.set()
        if action == 'automatic':
            drain(e)
            park.assert_called_once()
            assert np.array_equal(park.call_args.args[0], page[900:1500])
            assert e.snapshot.automatic and e._timer.isActive() and not send.called
            e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page[:1500])


def test_reenter_automatic_parks_only_after_pending_manual_frames(qapp, monkeypatch):
    page = np.random.default_rng(69).integers(0, 256, (1500, 320, 4), np.uint8)
    page[:, :, 3] = 255
    entered, release = Event(), Event()
    old, current = QPoint(40, 100), QPoint(120, 300)

    def find_point(frame, *args):
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
            return old
        return current if np.array_equal(frame, page[900:]) else None

    monkeypatch.setattr(platform, 'find_quiet_cursor_point', find_point)
    with running(page[:600]) as (e, send, output), patch.object(engine.QCursor, 'setPos') as move:
        e.set_mode(True)
        assert entered.wait(2)
        try:
            e.set_mode(False)
            for y in range(150, 901, 150):
                e.submit_frame(page[y:y+600])
            e.pause_for_user()
            e.set_mode(True)
            assert len(e._worker.queue) == 6
        finally:
            release.set()
        drain(e)
        move.assert_called_once_with(current)
        assert e.snapshot.automatic and e._timer.isActive() and not send.called
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page)


def test_pending_still_frame_cannot_scroll_before_parking(qapp):
    page = np.random.default_rng(68).integers(0, 256, (600, 320, 4), np.uint8)
    with running(page) as (e, send, _):
        e.submit_frame(page)
        e.set_mode(True)
        drain(e)
        assert e.snapshot.automatic and e._timer.isActive() and not send.called
        observe(e, page)
        send.assert_called_once()


def test_pause_collects_scroll_inertia_before_finish(qapp):
    page = np.random.default_rng(75).integers(0, 256, (840, 320, 4), np.uint8)
    page[:, :, 3] = 255
    with running(page[:600]) as (e, _, output):
        e.manager.capture_region = lambda rect, area: as_pixmap(page[240:])
        e._last_wheel = engine.monotonic()
        e.pause_for_user()
        assert e.snapshot.state == EngineState.PAUSED and not e.snapshot.can_finish
        wait(lambda: e.snapshot.can_finish)
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page)


def test_pause_cannot_hold_an_unresolved_final_frame():
    page = np.random.default_rng(76).integers(0, 256, (624, 320, 4), np.uint8)
    page = np.tile(page, (2, 1, 1))
    seq = engine.ScrollSequence(page[:640])
    assert seq.advance(engine.Frame(page[14:654])).verdict == engine.V.AMBIGUOUS
    assert seq.track == TrackStatus.LOCKED
    seq.advance(engine.Frame(page[14:654], final=True))
    assert seq.track == TrackStatus.DETACHED_AMBIGUOUS
    assert seq.canvas.length == 640


@pytest.mark.parametrize("move_away", [True, False])
def test_resize_confirms_after_release_with_or_without_cursor_motion(qapp, monkeypatch, move_away):
    page = np.random.default_rng(82).integers(0, 256, (800, 320, 4), np.uint8)
    page[:, :, 3] = 255
    with running(page, region=QRect(0, 0, 320, 600)) as (e, _, output):
        e.pause_for_user()
        monkeypatch.setattr(platform, 'native_windows', lambda: True)
        monkeypatch.setattr(e, '_verify', lambda: None)
        monkeypatch.setattr(e.manager, 'cursor_position', lambda: QPoint(160, 630))
        e.update_tail_drag(30, True)
        assert e.snapshot.state == EngineState.TAIL_DRAG and not e.snapshot.can_finish
        assert e.snapshot.extra_rows == 30 and not e.snapshot.tail_committed
        assert e._worker.tail is None
        if move_away:
            monkeypatch.setattr(e.manager, 'cursor_position', lambda: QPoint(400, 630))
        wait(lambda: e.snapshot.tail_committed)
        assert e.snapshot.state == EngineState.PAUSED and e.snapshot.can_finish
        assert not e._release.isActive()
        assert e.snapshot.size_px == (320, 630)
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page[:630])


def test_queue_preserves_bridges():
    queue = BridgeFrameQueue()
    for n in (0, 30, 60, 60, 90, 120, 150, 180, 210):
        queue.push(engine.Frame(np.full((24, 32, 4), n, np.uint8)))
    assert [int(queue.pop().pixels[0, 0, 0]) for _ in range(8)] == list(range(0, 211, 30))


def test_gutter_respects_window(qapp):
    page = np.random.default_rng(833).integers(0, 256, (640, 800, 4), np.uint8)
    page[:, 16:100] = page[:, -27:] = 255
    region = QRect(0, 0, 800, 640)
    with patch.object(platform, '_scroll_window', return_value=(None, 7)) as lookup:
        point = platform.find_quiet_cursor_point(page, region, QRect(), 3)
        assert 16 < point.x() < 100 and 80 <= point.y() < 576
        lookup.side_effect = lambda probe: (None, 7)
        platform.find_quiet_cursor_point(page, region, QRect(), 3)
        def child_lookup(probe):
            platform._window_state.leaf = 20 if probe.pixel.x() > 300 else 10
            return None, 7

        with patch.object(platform, '_scroll_window', side_effect=child_lookup):
            safe = platform.find_quiet_cursor_point(page, region, QRect(), 3)
        assert 300 < safe.x() <= region.center().x()
        assert platform.find_quiet_cursor_point(page, region, region, 3) is None
        assert not QRect(QPoint(0, 0), QPoint(300, 640)).contains(safe)


def test_detached_manual_relocks(qapp):
    page = np.random.default_rng(71).integers(0, 256, (2200, 300, 4), np.uint8)
    with running(page[:600]) as (e, send, output):
        e.submit_frame(page[120:720])
        wait(lambda: e.snapshot.viewport_range[0] == 120)
        e.submit_frame(page[1200:1800])
        wait(lambda: e.snapshot.track == TrackStatus.DETACHED_GAP)
        assert e.snapshot.state == EngineState.CAPTURING and not e.snapshot.automatic
        assert e.snapshot.status_text == '内容重复/跳帧，请手动微滚对齐'
        e.submit_frame(page[10:610])
        wait(lambda: e.snapshot.track == TrackStatus.LOCKED)
        assert e.snapshot.viewport_range == (10, 610) and e.snapshot.size_px == (300, 720)


@pytest.fixture
def manual_scroll(qapp, monkeypatch):
    page = np.random.default_rng(673).integers(0, 256, (2200, 320, 4), np.uint8)
    page[:, :, 3] = 255
    now = 10.
    monkeypatch.setattr(engine, 'monotonic', lambda: now)
    with running(page[:800], region=QRect(0, 0, 320, 600)) as (e, _, output):
        e._timer.start()

        def sample(offset, seconds=.02, blink=False):
            nonlocal now
            now += seconds
            frame = page[offset:offset+600].copy()
            if blink:
                frame[110:140, 85:88, :3] = 255
            observe(e, frame)

        yield e, sample, page, output


def test_manual_resize_does_not_flicker_when_scrolling_stops(manual_scroll):
    e, sample, _, _ = manual_scroll
    assert e.snapshot.can_resize and '到底' not in e.snapshot.status_text
    sample(120)
    assert e.snapshot.can_resize
    updates = []
    e.snapshotChanged.connect(updates.append)
    for i in range(5):
        sample(120, .15, blink=i % 2 == 1)
    assert not updates
    assert e.snapshot.can_resize and '拖底边' in e.snapshot.status_tooltip
    assert e.snapshot.status_text == '已拼接'
    assert e.snapshot.state == EngineState.CAPTURING and e._timer.isActive()
    assert not e.snapshot.automatic and e.snapshot.size_px == (320, 720)


@pytest.mark.parametrize('horizontal', [False, True], ids=['no-space', 'horizontal'])
def test_resize_requires_vertical_tail_space(qapp, horizontal):
    page = np.random.default_rng(674).integers(0, 256, (720, 720, 4), np.uint8)
    region = QRect(0, 0, 600, 600)
    with running(page if horizontal else page[:600], region=region, horizontal=horizontal) as (e, _, _):
        frame = page[:600, 100:700] if horizontal else page[100:700, :600]
        observe(e, frame)
        assert e.snapshot.viewport_range == (100, 700)
        assert not e.snapshot.can_resize and '到底' not in e.snapshot.status_text
        e.pause()
        assert not e.snapshot.can_resize


def test_manual_resize_tracks_aligned_viewport_after_trim_and_recovery(manual_scroll):
    e, sample, _, _ = manual_scroll
    e._wheel(-120)
    sample(200)
    assert e.snapshot.can_resize and e.snapshot.size_px == (320, 800)
    e._wheel(120)
    sample(80)
    assert e.snapshot.can_resize and e.snapshot.size_px == (320, 680)
    sample(180)
    sample(1100)
    assert e.snapshot.track == TrackStatus.DETACHED_GAP and not e.snapshot.can_resize
    assert '到底' not in e.snapshot.status_text and e.snapshot.state == EngineState.CAPTURING
    sample(180)
    assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.can_resize
    sample(230)
    assert e.snapshot.can_resize and e.snapshot.size_px == (320, 830)
    e.pause()
    assert e.snapshot.state == EngineState.PAUSED and e.snapshot.can_resize
    e.resume()
    assert e.snapshot.can_resize and e.snapshot.state == EngineState.CAPTURING


def test_manual_bottom_drag_discards_pending_frames_and_keeps_tail_fifo(manual_scroll, monkeypatch):
    e, sample, page, output = manual_scroll
    sample(120)
    assert e.snapshot.can_resize
    entered, release = Event(), Event()
    advance = engine.ScrollSequence.advance

    def delayed(sequence, frame):
        entered.set()
        assert release.wait(3)
        return advance(sequence, frame)

    monkeypatch.setattr(engine.ScrollSequence, 'advance', delayed)
    e.manager.capture_region = lambda rect, area: as_pixmap(page[120:920]).copy(area)
    e.submit_frame(page[180:780])
    assert entered.wait(2)
    e.submit_frame(page[220:820])
    try:
        e.update_tail_drag(20, False)
        assert e.snapshot.state == EngineState.TAIL_DRAG and not e._timer.isActive()
        e.update_tail_drag(45, True)
    finally:
        release.set()
    drain(e)
    assert e.snapshot.state == EngineState.PAUSED and e.snapshot.tail_committed
    assert e.snapshot.size_px == (320, 765) and e.snapshot.viewport_range == (120, 765)
    assert np.array_equal(e._worker.tail, page[720:765])
    e.undo_tail()
    drain(e)
    assert not e.snapshot.tail_committed and e.snapshot.size_px == (320, 720)
    e.update_tail_drag(70, True)
    e.finish()
    wait(lambda: output)
    assert len(output) == 1 and np.array_equal(pixels(output[0]), page[:790])
    assert e.snapshot.state == EngineState.IDLE


def test_hover_settle_lazy_load_and_half_step_retest(qapp):
    page = np.random.default_rng(188).integers(0, 256, (1400, 320, 4), np.uint8)
    page[:, :, 3] = 255
    with running(page[:600]) as (e, send, output):
        automatic(e)
        hover = page[:600].copy()
        hover[75:125, 25:260] = 255
        observe(e, hover)
        assert send.call_count == 1 and send.call_args.args[1] == 1
        e.receipt(-120)
        observe(e, page[340:940])
        e._step.last_move -= .11
        for i in (1, 2):
            hovering = page[340:940].copy()
            hovering[90:120, 35:35+i*50] = 255
            observe(e, hovering)
            assert send.call_count == i
        assert send.call_args.args[1] == .5
        e.receipt(-60)
        loading = page[340:940].copy()
        loading[500:530, 130:160] = 255
        e._step.received -= .38
        observe(e, loading)
        assert e._step.grace == .75 and send.call_count == 2 and e.snapshot.automatic
        e._step.received -= .40
        observe(e, loading)
        assert send.call_count == 3 and send.call_args.args[1] == 1
        assert e.snapshot.state == EngineState.CAPTURING
        e.receipt(-120)
        e._step.received -= .36
        observe(e, page[340:940])
        assert e.snapshot.state == EngineState.PAUSED and '到底' in e.snapshot.status_text
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page[:940])


def test_conflict_and_unacknowledged_gap_do_not_inject(qapp):
    page = np.random.default_rng(301).integers(0, 256, (1800, 300, 4), np.uint8)
    for acknowledged in (False, True):
        with running(page[:600]) as (e, send, _):
            automatic(e)
            observe(e, page[:600])
            sample = page[1000:1600].copy()
            if acknowledged:
                e.receipt(-120)
                sample[:, :150] = page[200:800, :150]
            observe(e, sample, 3)
            assert send.call_count == 1
            if acknowledged:
                assert not e.snapshot.automatic and e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS
            else:
                e._step.sent -= 1.1
                e.capture_tick()
                assert not e.snapshot.automatic and e.snapshot.track == TrackStatus.DETACHED_GAP


def test_finish_once_and_cancel_during_merge(qapp, monkeypatch):
    page = np.zeros((600, 300, 4), np.uint8)
    entered, release, completed = Event(), Event(), Event()
    merge = engine.StripCanvas.materialize
    calls = []

    def slow(canvas, **kwargs):
        calls.append(get_ident())
        entered.set()
        assert release.wait(3)
        result = merge(canvas, **kwargs)
        completed.set()
        return result

    monkeypatch.setattr(engine.StripCanvas, 'materialize', slow)
    with running(page) as (e, send, output):
        e.finish()
        e.finish()
        assert entered.wait(2) and e.snapshot.state == EngineState.FINISHING
        e.cancel()
        release.set()
        assert completed.wait(2)
        qapp.processEvents()
        assert not output and len(calls) == 1 and calls[0] != get_ident()


def test_late_receipt_direction_and_permission_failure(qapp):
    page = np.zeros((600, 300, 4), np.uint8)
    with running(page) as (e, send, _):
        automatic(e)
        observe(e, page)
        old = send.call_args.args[2]
        e.pause()
        automatic(e)
        observe(e, page)
        tag = send.call_args.args[2]
        assert tag != old
        e.receipt(-120, old)
        assert not e._step.received
        e.receipt(120, tag)
        assert send.call_args.args[1] == -1
        e.receipt(-120, send.call_args.args[2])
        assert e._step.received
        e.pause()
        automatic(e)
        send.side_effect = OSError('UIPI')
        observe(e, page)
        assert not e.snapshot.automatic and e.snapshot.state == EngineState.CAPTURING
        assert not e._step and e._timer.isActive()


def test_layout_epoch_and_fallback_reject_mid_grab_change(qapp, monkeypatch):
    from capture import ScreenManager
    from tests.longshot_support import Desktop, as_pixmap

    manager = ScreenManager.instance()
    epoch = manager.layout_epoch
    manager.refresh()
    assert manager.layout_epoch == epoch
    screen = qapp.primaryScreen()
    physical = manager._records[screen][1].translated(1, 0)
    with monkeypatch.context() as patcher:
        patcher.setattr('capture.screen._monitor_rectangles', lambda: {screen.name(): physical})
        manager.refresh()
        manager.refresh()
        assert manager.layout_epoch == epoch+1
    manager.refresh()
    assert manager.layout_epoch == epoch+2
    rect = QRect(0, 0, 90, 90)
    desktop = Desktop(rect)
    grabber = platform.RegionGrabber(desktop, rect)

    def changed(*args):
        desktop.layout_epoch += 1
        return as_pixmap(np.zeros((90, 90, 4), np.uint8))

    desktop.capture_region = changed
    with pytest.raises(platform.LayoutChangedError):
        grabber.grab_bgra()
    with pytest.raises(platform.LayoutChangedError):
        grabber.grab_bgra()
    assert desktop.layout_epoch == 1


def test_dib_copy_reuses_idle_storage_without_overwriting_pending_frames(qapp, monkeypatch):
    page = np.random.default_rng(190).integers(0, 256, (640, 320, 4), np.uint8)
    dib = page[:600].copy()
    entered, release = Event(), Event()
    advance = engine.ScrollSequence.advance
    seen = []

    def blocked(sequence, frame):
        seen.append(frame.pixels)
        if len(seen) == 2:
            entered.set()
            assert release.wait(3)
        assert np.array_equal(frame.pixels, page[len(seen):len(seen)+600])
        return advance(sequence, frame)

    with running(dib) as (e, _, _):
        monkeypatch.setattr(engine.ScrollSequence, 'advance', blocked)
        monkeypatch.setattr(e._grabber, 'grab_bgra', lambda: dib.view())
        try:
            for y in range(1, 5):
                dib[:] = page[y:y+600]
                e.capture_tick()
                if y == 1:
                    drain(e)
                if y == 2:
                    assert entered.wait(2)
        finally:
            release.set()
        drain(e)
        assert len(seen) == 4
        assert seen[0] is seen[1]
        assert e.snapshot.size_px == (320, 604)


def test_ui_dispatch_latency(qapp, monkeypatch):
    ui = get_ident()
    advance = engine.ScrollSequence.advance

    def checked_advance(sequence, frame):
        assert get_ident() != ui
        return advance(sequence, frame)

    monkeypatch.setattr(engine.ScrollSequence, 'advance', checked_advance)
    page = np.random.default_rng(190).integers(0, 256, (1200, 1920, 4), np.uint8)
    # 每轮保留完整的尾延迟分布，用独立会话的中位数隔离短时调度干扰。
    p95s = [_dispatch_p95(page) for _ in range(3)]
    assert np.median(p95s) < 2, p95s


def _dispatch_p95(page):
    samples = []
    with running(page[:1080]) as (e, _, _):
        # 只模拟系统提供的 DIB 内存，不计真实 BitBlt 和 HWND 探测；包含帧所有权复制。
        dib = object.__new__(platform._DIB)
        dib.area, dib.dc, dib.desktop = e.region, 1, 2
        dib.gdi = SimpleNamespace(BitBlt=lambda *args: True, GdiFlush=lambda: True)
        with patch.object(e._grabber, 'grab_bgra', dib.grab):
            for y in range(1, 81):
                dib.pixels = page[y:y+1080]
                start = perf_counter()
                e.capture_tick()
                samples.append(1000*(perf_counter()-start))
                drain(e)
        assert e.snapshot.size_px == (1920, 1160)
        assert not np.shares_memory(e._worker.sequence.anchor, page)
        assert np.all(e._worker.sequence.anchor[:, :, 3] == 255)
    median, p95 = np.percentile(samples, (50, 95))
    print(f'1080p UI tick incl. DIB copy n={len(samples)} p50={median:.3f} p95={p95:.3f} ms')
    return p95


@pytest.mark.parametrize('auto', [False, True])
@pytest.mark.parametrize('offset', [6, 14, 22])
def test_bridge_transient_header_without_leaving_lock(qapp, auto, offset):
    page = np.random.default_rng(10).integers(0, 256, (960, 320, 4), np.uint8)
    page[:, :, 3] = 255
    page[624:664] = page[:40]
    rival = engine.classify_and_match(page[:640], page[offset:offset+640])
    assert (rival.verdict, rival.period) == (engine.V.AMBIGUOUS, 624)
    with running(page[:640]) as (e, send, output):
        if auto:
            automatic(e)
            observe(e, page[:640])
            e.receipt(-120, send.call_args.args[2])
        observe(e, page[offset:offset+640])
        assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.automatic == auto
        assert e.snapshot.viewport_range == (0, 640)
        if auto:
            assert [call.args[1] for call in send.call_args_list] == [1, .5]
            e.receipt(-60, send.call_args.args[2])
        for y in (36, 80, 140):
            observe(e, page[y:y+640])
            assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.automatic == auto
            assert e.snapshot.viewport_range == (y, y+640)
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page[:780])


@pytest.mark.parametrize('timeout', [False, True])
def test_bridge_budget_keeps_original_anchor(timeout):
    page = np.random.default_rng(10).integers(0, 256, (624, 320, 4), np.uint8)
    page[:, :, 3] = 255
    page = np.tile(page, (2, 1, 1))
    seq = engine.ScrollSequence(page[:640])
    for n in range(2 if timeout else 6):
        y = (n+1)*10
        motion = seq.advance(engine.Frame(page[y:y+640], timestamp=1+n*(.51 if timeout else .02)))
        assert motion.verdict == engine.V.AMBIGUOUS
        assert np.array_equal(seq.inner, page[:640]) and seq.canvas.length == 640
        if not n:
            assert seq.track == TrackStatus.LOCKED
    assert seq.track == TrackStatus.DETACHED_AMBIGUOUS


@pytest.mark.parametrize('source', ['wheel', 'drag', 'unknown', 'reverse', 'resume', 'two_steps'])
def test_manual_periodic_gap_requires_clean_wheel_interval(qapp, source):
    base = 216 if source == 'two_steps' else 324
    page = np.random.default_rng(12).integers(0, 256, (base+1288, 320, 4), np.uint8)
    page[:, :, 3] = 255
    page[base:] = np.tile(page[base:base+624], (3, 1, 1))[:1288]
    with running(page[:640]) as (e, send, _):
        for y in range(108, base+1, 108):
            e._wheel(-120)
            observe(e, page[y:y+640])
            assert e.snapshot.viewport_range == (y, y+640)
        if source == 'resume':
            e.pause()
            e.resume()
        if source != 'unknown':
            e._wheel(720 if source == 'reverse' else -720)
        buttons = Qt.LeftButton if source == 'drag' else Qt.NoButton
        with patch.object(engine.QGuiApplication, 'mouseButtons', return_value=buttons):
            observe(e, page[base+648:])
        assert e.snapshot.track == (TrackStatus.DETACHED_GAP if source == 'wheel' else TrackStatus.LOCKED)
        assert e.snapshot.viewport_range == (base, base+640)
        send.assert_not_called()


@pytest.mark.parametrize('footer', [0, 1, 32, 64, 96])
def test_tail_bands_read_delivered_strips_and_footer(footer):
    page = np.random.default_rng(66).integers(0, 256, (600, 100, 4), np.uint8)
    canvas = engine.StripCanvas()
    canvas.seed(page[:200])
    for y in range(1, 101):
        motion = engine.MatchResult(engine.V.EXACT, 1, footer=footer)
        view = page[y:y+200].copy()
        if footer:
            view[-footer:] = page[-footer:]
        assert canvas.apply_match(view, motion)
    with patch.object(canvas, 'materialize', side_effect=AssertionError('不能物化全图')):
        bands = canvas.tail_bands()
    assert set(bands) == {200, 200-footer}
    for end, band in bands.items():
        assert np.array_equal(band, view[end-64:end])
        assert not band.flags.writeable


def test_held_identical_frames_do_not_stack_probe_wheels(qapp):
    page = np.random.default_rng(50).integers(0, 256, (624, 320, 4), np.uint8)
    page = np.tile(page, (2, 1, 1))
    with running(page[:640]) as (e, send, _):
        automatic(e)
        observe(e, page[:640])
        e.receipt(-120, send.call_args.args[2])
        observe(e, page[14:654])
        assert e.snapshot.automatic and send.call_args.args[1] == .5
        e.receipt(-60, send.call_args.args[2])
        observe(e, page[14:654], 5)
        assert [call.args[1] for call in send.call_args_list] == [1, .5]
        assert e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS
        assert not e.snapshot.automatic and e.snapshot.viewport_range == (0, 640)


@pytest.mark.parametrize('dirty', ['untagged', 'inertia', 'clean'])
def test_only_settled_tagged_steps_calibrate_automatic_scroll(qapp, dirty):
    page = np.random.default_rng(20).integers(0, 256, (2300, 320, 4), np.uint8)
    with running(page[:640]) as (e, send, _):
        automatic(e)
        observe(e, page[:640])
        y = 0
        for i, distance in enumerate((160, 190, 220)):
            assert send.call_args.args[1] == 1
            e.receipt(-120, None if dirty == 'untagged' and i == 1 else send.call_args.args[2])
            if dirty == 'inertia' and i == 1:
                observe(e, page[y+90:y+730], 2)
            y += distance
            observe(e, page[y:y+640])
            e._step.last_move -= .11
            observe(e, page[y:y+640], 2)
        e.receipt(-120, send.call_args.args[2])
        if dirty == 'clean':
            assert e._step.expected_delta == 190
            assert e._step.expected_tolerance == pytest.approx(133.434)
        else:
            assert e._step.expected_delta is e._step.expected_tolerance is None


@pytest.mark.parametrize('action', ['pause', 'manual', 'timeout', 'tail_undo'])
def test_hold_budget_restarts_across_operations(qapp, action, monkeypatch):
    now = 1.
    monkeypatch.setattr(engine, 'monotonic', lambda: now)
    page = np.random.default_rng(50).integers(0, 256, (624, 320, 4), np.uint8)
    page = np.tile(page, (2, 1, 1))
    with running(page[:800], region=QRect(0, 0, 320, 640)) as (e, send, _):
        if action in ('manual', 'timeout'):
            automatic(e)
            observe(e, page[:640])
            e.receipt(-120, send.call_args.args[2])
        observe(e, page[14:654], 5)
        assert e.snapshot.track == TrackStatus.LOCKED
        now += 2
        if action == 'manual':
            e.set_mode(False)
        elif action == 'timeout':
            e.capture_tick()
        else:
            e.pause()
            if action == 'tail_undo':
                e.update_tail_drag(20, True)
                drain(e)
                assert e.snapshot.tail_committed
                e.undo_tail()
                drain(e)
                assert not e.snapshot.tail_committed
            e.resume()
        assert not e.snapshot.automatic
        for _ in range(5):
            now += .02
            observe(e, page[14:654])
            assert e.snapshot.track == TrackStatus.LOCKED
        observe(e, page[14:654])
        assert e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS
        assert e.snapshot.viewport_range == (0, 640)


def test_unmeasured_gap_cannot_relock_on_forward_copy():
    page = np.random.default_rng(212).integers(0, 256, (2040, 320, 4), np.uint8)
    page[:, :, 3] = 255
    page[1400:1960] = page[80:640]
    seq = engine.ScrollSequence(page[:640])
    assert seq.advance(engine.Frame(page[800:1440])).verdict == engine.V.NO_OVERLAP
    assert engine.classify_and_match(page[:640], page[1400:]).delta == 80
    assert engine.classify_and_match(page[800:1440], page[1400:]).delta == 600
    assert seq.advance(engine.Frame(page[1400:])).verdict == engine.V.NO_OVERLAP
    assert seq.track == TrackStatus.DETACHED_GAP
    assert np.array_equal(pixels(seq.canvas.materialize()), page[:640])
    assert seq.advance(engine.Frame(page[400:1040])).delta == 400
    assert seq.track == TrackStatus.LOCKED
    assert np.array_equal(pixels(seq.canvas.materialize()), page[:1040])
