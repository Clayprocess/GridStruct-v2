"""按合成卷轴的绝对行号验证自动与手动采样，不访问桌面或注入真实滚轮。"""

from threading import Event
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage, QPixmap

from capture.longshot_engine import EngineState, ScrollSequence, TrackStatus
from capture.longshot_platform import pixmap_bgra
from tests.longshot_support import (Replay, as_pixmap, automatic, context_matches, drain, image_of,
                                    measured_shift, observe, running)


def pixmap(data):
    data = np.ascontiguousarray(data)
    return QPixmap.fromImage(QImage(data.data, data.shape[1], len(data), data.strides[0], QImage.Format_RGB888).copy())


def texture(seed=81):
    return np.random.default_rng(seed).integers(8, 248, (3200, 320, 3), dtype=np.uint8)


def bgra(page, y=0):
    return pixmap_bgra(pixmap(page[y:y+600]))


def begin(e, page):
    automatic(e)
    observe(e, bgra(page))
    e.receipt(-120)


def settle(e, page, y):
    observe(e, bgra(page, y), 2)
    e._step.last_move -= .11
    observe(e, bgra(page, y))


def expire(e, page, y):
    e._step.received -= .36
    observe(e, bgra(page, y))


def check(e, page, end):
    assert image_of(e._worker.sequence.canvas).toImage() == pixmap(page[:end]).toImage()


@pytest.fixture
def scroll(qapp):
    page = texture()
    with running(bgra(page)) as (e, send, _):
        yield e, page, send


def test_smooth_auto_uses_intermediate_frames_and_waits_for_inertia(scroll):
    e, page, send = scroll
    begin(e, page)
    for y in (45, 165, 310, 470, 630, 720):
        observe(e, bgra(page, y), 2 if y == 165 else 1)
        assert send.call_count == 1 and e.snapshot.automatic
    check(e, page, 1320)
    settle(e, page, 720)
    assert e.snapshot.track == TrackStatus.LOCKED
    assert send.call_args.args[1] == .5


def test_missed_overlap_backs_up_then_retries_half_step(scroll):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(page, 740), 6)
    assert send.call_count == 1 and e.snapshot.size_px[1] == 600
    expire(e, page, 740)
    assert send.call_args.args[1] == -.5 and not e._step.received
    e.receipt(60)
    observe(e, bgra(page, 370))
    settle(e, page, 370)
    check(e, page, 970)
    assert send.call_args.args[1] == .5 and send.call_count == 3
    e.receipt(-60)
    observe(e, bgra(page, 740), 5)
    check(e, page, 1340)
    assert e.snapshot.track == TrackStatus.LOCKED


@pytest.mark.parametrize('stop', ['cursor', 'target', 'dpi', 'cancel', 'pause'])
def test_interruption_cannot_redirect_compensation(scroll, stop):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(page, 740), 6)
    canvas = e._worker.sequence.canvas
    e._step.received -= .36
    if stop == 'cursor':
        e.manager.cursor_position = lambda: QPoint(-1, -1)
    elif stop == 'dpi':
        e.on_layout_changed()
    elif stop == 'pause':
        e.pause()
    elif stop == 'cancel':
        e.cancel()
    with patch('capture.longshot_platform.verify_scroll_target', side_effect=OSError if stop == 'target' else None):
        if e._worker:
            observe(e, bgra(page, 740))
        e.capture_tick()
    assert e.snapshot.state != EngineState.CAPTURING and send.call_count == 1
    assert image_of(canvas).toImage() == pixmap(page[:600]).toImage()


def test_failed_compensation_is_bounded_and_preserves_the_anchor(scroll):
    e, page, send = scroll
    begin(e, page)
    for y in (1600, 1450, 1300):
        observe(e, bgra(page, y), 6)
        expire(e, page, y)
        e.receipt(60)
    assert e.snapshot.track == TrackStatus.DETACHED_GAP and not e.snapshot.automatic
    assert e.snapshot.state == EngineState.CAPTURING and e._timer.isActive()
    assert [c.args[1] for c in send.call_args_list] == [1, -.5, -.5]
    check(e, page, 600)
    observe(e, bgra(page, 112))
    assert e.snapshot.track == TrackStatus.LOCKED
    check(e, page, 712)


def test_manual_burst_retains_bridges_and_reverse(scroll, monkeypatch):
    e, page, _ = scroll
    release = Event()
    advance = ScrollSequence.advance

    def delayed(self, *args):
        assert release.wait(3)
        return advance(self, *args)

    monkeypatch.setattr(ScrollSequence, 'advance', delayed)
    for y in (90, 350, 600, 830, 780, 1020):
        e._wheel(60 if y == 780 else -60)
        e.submit_frame(bgra(page, y))
    release.set()
    drain(e)
    check(e, page, 1620)
    assert e.snapshot.track == TrackStatus.LOCKED


@pytest.mark.parametrize("step", [24, 117, 182])
@pytest.mark.parametrize("x", [35, 242])
def test_fixed_bars_button_and_fading_scrollbar_leave_one_overlay(qapp, step, x):
    page = texture()
    button = texture(50)[:40, :40]
    stitcher = Replay()
    for i in range(4):
        y = i * step
        view = page[y:y + 600].copy()
        view[:48] = page[:48]
        view[-32:] = page[-32:]
        view[478:518, x:x + 40] = button
        view[:, -12:] = page[i, 0]
        assert stitcher.feed(pixmap(view))
        expected = page[:y + 600].copy()
        expected[-32:] = page[-32:]
        expected[y + 478:y + 518, x:x + 40] = button
        assert stitcher.result.copy(0, 0, 308, y + 600).toImage() == pixmap(expected[:, :308]).toImage()


@pytest.mark.parametrize("drift", [-1, 1])
def test_subpixel_text_hover_blink_lazy_loading_and_compression(qapp, drift):
    rng = np.random.default_rng(678)
    paper = np.full((840, 640, 3), 242, dtype=np.uint8)
    for i, y in enumerate(range(20, len(paper), 28)):
        cv2.putText(paper, f"Invoice {i * 3851:08d}   {i * 127.62:11.2f}    {i * 1927:06d}",
                    (25, y), cv2.FONT_HERSHEY_SIMPLEX, .62, (20, 20, 20), 1, cv2.LINE_AA)
    before = paper[:600]
    after = paper[140:740].copy()
    after[:, :, 0] = np.roll(after[:, :, 0], drift, axis=1)
    after[:, :, 2] = np.roll(after[:, :, 2], -drift, axis=1)
    after[65:92] = after[65:92] * .91
    after[110:134, 142] = 14
    after[210:311, 25:220] = texture()[:101, :195]
    after = (after + rng.integers(-4, 5, after.shape)).astype(np.uint8)
    a, b = pixmap(before), pixmap(after)
    assert measured_shift(a, b) == (460, 0, 0)
    assert [m.delta for m in context_matches(a, b, 0, 600)] == [140]


def test_sparse_page_moves_even_when_average_change_is_tiny(qapp):
    page = np.full((840, 320, 3), 244, dtype=np.uint8)
    for i, y in enumerate((52, 186, 345, 456, 584, 720)):
        cv2.putText(page, f"{i * 1997:05d}", (32, y), cv2.FONT_HERSHEY_SIMPLEX, .45, (32, 32, 32), 1)
    with running(bgra(page)) as (e, send, _):
        begin(e, page)
        observe(e, bgra(page, 110))
        settle(e, page, 110)
        check(e, page, 710)
        e.receipt(-120)
        observe(e, bgra(page, 110), 3)
        expire(e, page, 110)
        assert e.snapshot.state == EngineState.PAUSED and '疑似已到底' in e.snapshot.status_text


@pytest.mark.parametrize("period", [1, 8, 32, 91, 220])
def test_repeated_or_foreign_body_never_grows(qapp, period):
    page = np.tile(texture()[:period], (850 // period + 1, 1, 1))
    a, b = page[:600].copy(), page[53:653].copy()
    b[:36], b[-27:] = a[:36], a[-27:]
    b[:, -12:] = a[0, 0]
    b[89:120, 20:99] = a[0, 1]
    stitcher = Replay()
    assert stitcher.feed(pixmap(a))
    assert not stitcher.feed(pixmap(b))
    assert not stitcher.feed(pixmap(texture(501)[:600]))
    assert stitcher.result.toImage() == pixmap(a).toImage()


@pytest.mark.parametrize("period,step", [(350, 266), (400, 266), (500, 266), (550, 266), (550, 8)])
def test_forward_match_cannot_hide_reverse_alias(qapp, period, step):
    page = np.tile(texture()[:period], (3, 1, 1))
    s = Replay()
    a = pixmap(page[:600])
    assert s.feed(a)
    assert not s.feed(pixmap(page[step:step + 600]))
    assert s.result.toImage() == a.toImage()


def test_blank_margin_floating_action_and_static_side_panel(qapp):
    page = texture()
    page[:, 210:] = 240
    s = Replay()
    for y in (0, 137, 274):
        view = page[y:y + 600].copy()
        view[:, :84] = page[:600, :84]
        cv2.circle(view, (265, 531), 22, (50, 80, 150), -1)
        if y:
            assert [m.delta for m in context_matches(as_pixmap(s.sequence.inner), pixmap(view), 0, 600)] == [137]
        assert s.feed(pixmap(view))
        expected = page[:y + 600].copy()
        cv2.circle(expected, (265, 531 + y), 22, (50, 80, 150), -1)
        assert s.result.copy(84, 0, 236, y + 600).toImage() == pixmap(expected[:, 84:]).toImage()


def test_fading_scrollbar_alone_never_triggers_a_backtrack(scroll):
    e, page, send = scroll
    begin(e, page)
    page[:600, -12:] = 150
    observe(e, bgra(page), 5)
    expire(e, page, 0)
    assert send.call_count == 1 and e.snapshot.state == EngineState.PAUSED
    assert e.snapshot.size_px[1] == 600 and e.snapshot.track == TrackStatus.LOCKED


def test_single_bad_frame_does_not_replace_anchor_or_inject(scroll):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(texture(17), 170), 3)
    observe(e, bgra(page, 181), 5)
    assert send.call_count == 1 and e.snapshot.track == TrackStatus.LOCKED
    check(e, page, 781)


def test_animation_returns_to_intermediate_anchor_without_false_bottom(scroll):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(page, 190))
    observe(e, bgra(texture(18), 190))
    settle(e, page, 190)
    assert e.snapshot.state == EngineState.CAPTURING and e.snapshot.automatic
    check(e, page, 790)
    assert send.call_count == 2 and send.call_args.args[1] > 0


def test_late_motion_before_compensation_is_rechecked(scroll):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(page, 740), 5)
    e._step.received -= .36
    e.manager.capture_region = lambda *_: pixmap(page[273:873])
    e.capture_tick()
    drain(e)
    assert send.call_count == 1 and e.snapshot.track == TrackStatus.LOCKED
    check(e, page, 873)


def test_auto_worker_keeps_history_when_compensation_overshoots(scroll):
    e, page, send = scroll
    begin(e, page)
    observe(e, bgra(page, 195))
    settle(e, page, 195)
    e.receipt(-120)
    observe(e, bgra(page, 916), 5)
    expire(e, page, 916)
    assert send.call_args.args[1] == -.5
    e.receipt(60)
    observe(e, bgra(page, 135))
    settle(e, page, 135)
    assert e.snapshot.viewport_range[0] == 135 and e.snapshot.size_px[1] == 795
    assert send.call_args.args[1] == .5
    e.receipt(-60)
    observe(e, bgra(page, 314))
    check(e, page, 914)
    assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.automatic


def test_single_rule_cannot_align_unrelated_text(qapp):
    page = np.full((1100, 320, 3), 255, np.uint8)
    for y, label, baseline, scale in ((315, "old", 390, .6), (770, "NEW", 720, .45)):
        cv2.line(page, (0, y), (319, y), (0, 0, 0))
        cv2.putText(page, label, (40, baseline), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0))
    a, b = pixmap(page[:600]), pixmap(page[500:])
    s = Replay()
    assert s.feed(a)
    assert not s.feed(b)
    assert s.result.toImage() == a.toImage()
    assert measured_shift(a, b) == (0, 0, 0)


def test_footer_counter_does_not_cover_orders(qapp):
    page = np.full((790, 320, 3), 255, np.uint8)
    for i, y in enumerate(range(20, len(page), 30)):
        cv2.putText(page, f"Order {i * 5317:08d}", (15, y),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 0), 1, cv2.LINE_AA)
    s = Replay()
    for i, offset in enumerate((0, 95, 190)):
        view = page[offset:offset + 600].copy()
        view[-36:] = 235
        view[-5:, 100:180] -= 15 * i
        assert s.feed(pixmap(view))
        expected = page[:offset + 600].copy()
        expected[-36:] = view[-36:]
        assert s.result.toImage() == pixmap(expected).toImage()
        if i:
            assert s.sequence.stats.footer == 36


@pytest.mark.parametrize("automatic", [False, True], ids=["direct", "auto"])
def test_full_width_footer_above_sparse_orders(qapp, automatic):
    page = np.full((1000, 320, 3), 255, np.uint8)
    ink = (0, 0, 0)
    for i in range(35):
        cv2.putText(page, f"Order {i * 19725:09d}", (44, 28 * i + 20),
                    cv2.FONT_HERSHEY_SIMPLEX, .56, ink, 1, cv2.LINE_AA)
    page[435:] = 255
    for y in (587, 682):
        cv2.putText(page, "ORDER 7824", (44, y), cv2.FONT_HERSHEY_SIMPLEX, .5, ink, 1, cv2.LINE_AA)

    views = []
    for i, offset in enumerate((0, 95, 190)):
        view = page[offset:offset + 600].copy()
        view[-36:] = 235
        cv2.putText(view, 'Footer', (135, 579), cv2.FONT_HERSHEY_SIMPLEX, .5, ink, 1, cv2.LINE_8)
        view[-5:, 100:180] -= 15 * i
        views.append(view)
    if automatic:
        with running(bgra(views[0])) as (e, send, _):
            begin(e, views[0])
            observe(e, bgra(views[1]))
            settle(e, views[1], 0)
            assert e.snapshot.track == TrackStatus.LOCKED and not e._step.received
            e.receipt(round(-120*send.call_args.args[1]))
            observe(e, bgra(views[2]), 5)
            assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.automatic
            assert send.call_count == 2 and all(call.args[1] > 0 for call in send.call_args_list)
            sequence = e._worker.sequence
    else:
        replay = Replay()
        for view in views:
            assert replay.feed(pixmap(view))
        sequence = replay.sequence
    # 两行订单恰好都曾被旧底栏遮住，核对整张成图可同时排除漏字和底栏副本。
    expected = page[:790].copy()
    expected[-36:] = views[-1][-36:]
    assert sequence.stats.footer == 36
    assert image_of(sequence.canvas).toImage() == pixmap(expected).toImage()


@pytest.mark.parametrize("step", [1, 5, 10])
def test_small_scroll_keeps_one_complete_floating_circle(qapp, step):
    page = texture()
    page[:, 210:] = 255
    s = Replay()
    for offset in range(0, 6 * step, step):
        expected = page[:offset + 600].copy()
        cv2.circle(expected, (265, 574 + offset), 22, (50, 80, 150), -1)
        assert s.feed(pixmap(expected[offset:]))
        assert s.result.toImage() == pixmap(expected).toImage(), offset


@pytest.mark.parametrize("scrollbar", [False, True])
def test_repeated_table_stops_without_compensation(qapp, scrollbar):
    row = np.full((60, 320, 3), 255, np.uint8)
    cv2.line(row, (0, 0), (319, 0), (120, 120, 120))
    cv2.putText(row, "Order 1200  500.00", (18, 35), cv2.FONT_HERSHEY_SIMPLEX, .7, (30, 30, 30))
    page = np.tile(row, (12, 1, 1))
    original = pixmap(page[:600]).toImage()
    with running(bgra(page)) as (e, send, _):
        begin(e, page)
        if scrollbar:
            page[:, -10:] = 123
        for offset in (77, 47, 17):
            observe(e, bgra(page, offset), 5)
            assert e.snapshot.track == TrackStatus.DETACHED_AMBIGUOUS and not e._step
        assert [c.args[1] for c in send.call_args_list] == [1]
        assert not e.snapshot.automatic and e._timer.isActive()
        assert '内容重复' in e.snapshot.status_text
        assert image_of(e._worker.sequence.canvas).toImage() == original
        observe(e, pixmap_bgra(QPixmap.fromImage(original)))
        assert e.snapshot.track == TrackStatus.LOCKED


def test_calibrated_half_notch_recaptures_periodic_gap(qapp):
    from tests.longshot_support import pixels, wait

    # 前三步都由多段平滑滚动完成，每档 1296 行，第四步半档瞬跳 648 行。
    base = 1296 + 648 + 648
    page = np.random.default_rng(10).integers(0, 256, (base+1288, 320, 4), np.uint8)
    page[:, :, 3] = 255
    tile = page[base:]
    tile[624:640] = tile[:16]
    tile[648:1264] = tile[24:640]
    tile[1264:1288] = tile[16:40]
    # 两端相隔 624 行的副本完全一致。只有补采才看得到中间独有的 8 行。
    assert np.array_equal(tile[24:640], tile[648:1264])
    with running(page[:640]) as (e, send, output):
        automatic(e)
        observe(e, page[:640])
        y = 0
        for notch in (1, .5, .5):
            assert send.call_args.args[1] == notch
            e.receipt(round(-120*notch), send.call_args.args[2])
            for _ in range(int(12*notch)):
                y += 108
                observe(e, page[y:y+640])
                assert e.snapshot.viewport_range == (y, y+640)
            e._step.last_move -= .11
            observe(e, page[y:y+640], 2)
        assert send.call_args.args[1] == .5
        e.receipt(-60, send.call_args.args[2])
        observe(e, tile[648:])
        assert e.snapshot.track == TrackStatus.DETACHED_GAP and e.snapshot.automatic
        assert e.snapshot.viewport_range == (base, base+640)
        e._step.received -= .36
        observe(e, tile[648:])
        assert send.call_args.args[1] == -.5
        e.receipt(60, send.call_args.args[2])
        observe(e, tile[22:662])
        assert e.snapshot.track == TrackStatus.LOCKED
        e._step.last_move -= .11
        observe(e, tile[22:662], 2)
        assert send.call_args.args[1] == .5
        e.receipt(-60, send.call_args.args[2])
        for pos in (628, 648):
            observe(e, tile[pos:pos+640])
            assert e.snapshot.viewport_range == (base+pos, base+pos+640)
        e.finish()
        wait(lambda: output)
        assert np.array_equal(pixels(output[0]), page)


@pytest.mark.parametrize('mode', ['auto', 'manual', 'resume', 'wheel'])
def test_periodic_gap_resample_cannot_drop_a_screen(qapp, mode):
    from capture.longshot_match import MatchVerdict, classify_and_match
    from tests.longshot_support import pixels, wait

    # 比半档回退用例多一行。+649 对锚点看似精确的 +25，对缺口帧却只移动了 1 行。
    base = 2592
    page = np.random.default_rng(10).integers(0, 256, (base+1289, 320, 4), np.uint8)
    page[:, :, 3] = 255
    tile = page[base:]
    tile[624:640] = tile[:16]
    tile[648:1264] = tile[24:640]
    tile[1264:1288] = tile[16:40]
    alias = classify_and_match(tile[:640], tile[649:], expected_delta=648)
    assert (alias.verdict, alias.delta) == (MatchVerdict.EXACT, 25)
    with running(page[:640]) as (e, send, output):
        auto = mode == 'auto'
        if auto:
            automatic(e)
            observe(e, page[:640])
        y = 0
        for notch in (1, .5, .5):
            if auto:
                assert send.call_args.args[1] == notch
                e.receipt(round(-120*notch), send.call_args.args[2])
            for _ in range(int(12*notch)):
                if not auto:
                    e._wheel(-120)
                y += 108
                observe(e, page[y:y+640])
                assert e.snapshot.viewport_range == (y, y+640)
            if auto:
                e._step.last_move -= .11
                observe(e, page[y:y+640], 2)
        if auto:
            e.receipt(-60, send.call_args.args[2])
        else:
            e._wheel(-720)
        observe(e, tile[648:1288])
        assert e.snapshot.track == TrackStatus.DETACHED_GAP
        if mode == 'resume':
            e.pause()
            e.resume()
        if auto:
            e._step.received -= .36
        observe(e, tile[649:])
        assert e.snapshot.size_px == (320, base+640)
        assert e.snapshot.track == TrackStatus.DETACHED_GAP
        if auto:
            assert send.call_args.args[1] == -.5
            e.receipt(60, send.call_args.args[2])
            # 注轮回执到达后仍可能先收到旧画面，不能靠回执本身证明已经回退。
            observe(e, tile[649:])
            assert e.snapshot.track == TrackStatus.DETACHED_GAP
        else:
            send.assert_not_called()
            observe(e, tile[649:], 3)
            assert e.snapshot.track == TrackStatus.DETACHED_GAP
            if mode == 'wheel':
                e._wheel(120)
            else:
                # 无滚轮事件时，先由历史完整覆盖的唯一视口恢复。
                observe(e, tile[:640])
                assert e.snapshot.track == TrackStatus.LOCKED
        observe(e, tile[22:662])
        assert e.snapshot.viewport_range == (base+22, base+662)
        if auto:
            e._step.last_move -= .11
            observe(e, tile[22:662], 2)
            assert send.call_args.args[1] == .5
            e.receipt(-60, send.call_args.args[2])
        for pos in (628, 649):
            observe(e, tile[pos:pos+640])
            assert e.snapshot.track == TrackStatus.LOCKED
            assert e.snapshot.viewport_range == (base+pos, base+pos+640)
        e.finish()
        wait(lambda: output)
        assert output[0].height() == 3881
        assert np.array_equal(pixels(output[0]), page)
