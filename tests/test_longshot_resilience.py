"""按合成卷轴的绝对行号验证自动与手动采样，不访问桌面或注入真实滚轮。"""

from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage, QPixmap

from capture import DesktopCapture, ScreenFrame
from capture.longshot import ImageStitcher, LongShotFlow
from capture.longshot_matching import context_matches, find_shift


def pixmap(data):
    data = np.ascontiguousarray(data)
    return QPixmap.fromImage(QImage(data.data, data.shape[1], len(data), data.strides[0], QImage.Format_RGB888).copy())


def texture(seed=81):
    return np.random.default_rng(seed).integers(8, 248, (3200, 320, 3), dtype=np.uint8)


@pytest.fixture
def scroll(qapp):
    page = texture()
    first = pixmap(page[:600])
    region = QRect(0, 0, 320, 600)
    shot = DesktopCapture([ScreenFrame(qapp.primaryScreen(), region, first, QPoint())])
    flow = LongShotFlow(qapp, lambda _: None)
    flow._manager = SimpleNamespace(screens=[], cursor_position=region.center, screen_at=lambda _: qapp.primaryScreen())
    with patch("capture.wheelhook.WheelHook.start", return_value=True), \
            patch("capture.longshot._check_scroll_target"), patch("capture.longshot._send_scroll") as send:
        flow.start_region(shot, region, region)
        qapp.processEvents()
        flow._bar.move(900, 0)
        flow._bar.mode.setChecked(True)
        flow._scroll_target = 72
        flow._manager.capture_region = lambda *_: first
        try:
            yield flow, page, send
        finally:
            flow.cancel()
            flow.deleteLater()
            qapp.processEvents()


def observe(flow, page, y, count=1):
    pm = pixmap(page[y:y + 600])
    flow._manager.capture_region = lambda *_: pm
    for _ in range(count):
        flow._sample_frame()


def test_smooth_auto_uses_intermediate_frames_and_waits_for_inertia(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    for y in (45, 165, 310, 470, 630, 720):
        observe(flow, page, y)
        if y == 165:
            observe(flow, page, y)
        flow._auto_tick()
        assert send.call_count == 1 and flow._sample_timer.isActive()
    observe(flow, page, 720, 4)
    assert flow._stitcher.result.toImage() == pixmap(page[:1320]).toImage()
    assert not flow._sample_timer.isActive() and not flow._recovering
    flow._auto_tick()
    assert send.call_args.args[1] == .5


def test_missed_overlap_backs_up_then_retries_half_step(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    observe(flow, page, 740, 6)
    assert send.call_count == 1 and flow._stitcher.height == 600
    flow._sample_deadline = -1
    observe(flow, page, 740)
    assert send.call_args.args[1] == -.5 and flow._auto_pending
    flow._on_injected_wheel(60)
    observe(flow, page, 370, 5)
    assert flow._stitcher.result.toImage() == pixmap(page[:970]).toImage()
    flow._auto_tick()
    assert send.call_args.args[1] == .5 and send.call_count == 3
    flow._on_injected_wheel(-60)
    observe(flow, page, 740, 5)
    assert flow._stitcher.result.toImage() == pixmap(page[:1340]).toImage()
    assert not flow._recovering


@pytest.mark.parametrize("stop", ["cursor", "target", "dpi", "cancel", "pause"])
def test_interruption_cannot_redirect_compensation(scroll, stop):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    observe(flow, page, 740, 6)
    flow._sample_deadline = -1
    if stop == "cursor":
        flow._manager.cursor_position = lambda: QPoint(-1, -1)
    elif stop == "dpi":
        flow._screens_changed()
    elif stop == "pause":
        flow._toggle_capture()
    elif stop == "cancel":
        flow.cancel()
    with patch("capture.longshot._check_scroll_target", side_effect=OSError if stop == "target" else None):
        observe(flow, page, 740)
        flow._auto_tick()
    assert not flow._running and send.call_count == 1
    assert flow._stitcher.result.toImage() == pixmap(page[:600]).toImage()


def test_failed_compensation_is_bounded_and_preserves_the_anchor(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    for y in (1600, 1450, 1300):
        observe(flow, page, y, 6)
        flow._sample_deadline = -1
        observe(flow, page, y)
        if flow._auto_pending:
            flow._on_injected_wheel(60)
    assert flow._recovering and not flow._auto_timer.isActive()
    assert [c.args[1] for c in send.call_args_list] == [1, -.5, -.5]
    assert flow._stitcher.result.toImage() == pixmap(page[:600]).toImage()


def test_manual_burst_retains_bridges_and_reverse(scroll, monkeypatch):
    flow, page, _ = scroll
    flow._bar.mode.setChecked(False)
    release = Event()
    feed = ImageStitcher.feed

    def delayed(self, *args, **kwargs):
        assert release.wait(3)
        return feed(self, *args, **kwargs)

    monkeypatch.setattr(ImageStitcher, "feed", delayed)
    for y in (90, 350, 600, 830, 780, 1020):
        flow._on_wheel(60 if y == 780 else -60)
        flow._sample_frame(pixmap(page[y:y + 600]), background=True)
    release.set()
    flow._drain_matches()
    assert flow._stitcher.result.toImage() == pixmap(page[:1620]).toImage()
    assert not flow._recovering


@pytest.mark.parametrize("step", [24, 117, 182])
@pytest.mark.parametrize("x", [35, 242])
def test_fixed_bars_button_and_fading_scrollbar_leave_one_overlay(qapp, step, x):
    page = texture()
    button = texture(50)[:40, :40]
    stitcher = ImageStitcher()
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
    assert find_shift(a, b) == (460, 0, 0)
    assert [m.delta for m in context_matches(a, b, 0, 600)] == [140]


def test_sparse_page_moves_even_when_average_change_is_tiny(scroll):
    flow, _, _ = scroll
    page = np.full((840, 320, 3), 244, dtype=np.uint8)
    for i, y in enumerate((52, 186, 345, 456, 584, 720)):
        cv2.putText(page, f"{i * 1997:05d}", (32, y), cv2.FONT_HERSHEY_SIMPLEX, .45, (32, 32, 32), 1)
    flow._last_frame = pixmap(page[:600])
    flow._seed(False)
    flow._begin_sampling(False)
    observe(flow, page, 110, 6)
    assert flow._stitcher.result.toImage() == pixmap(page[:710]).toImage()
    flow._begin_sampling(False)
    observe(flow, page, 110, 3)
    flow._sample_deadline = -1
    observe(flow, page, 110)
    assert not flow._running and "疑似已到底" in flow._bar._status.text()


@pytest.mark.parametrize("period", [1, 8, 32, 91, 220])
def test_repeated_or_foreign_body_never_grows(qapp, period):
    page = np.tile(texture()[:period], (850 // period + 1, 1, 1))
    a, b = page[:600].copy(), page[53:653].copy()
    b[:36], b[-27:] = a[:36], a[-27:]
    b[:, -12:] = a[0, 0]
    b[89:120, 20:99] = a[0, 1]
    stitcher = ImageStitcher()
    assert stitcher.feed(pixmap(a))
    assert not stitcher.feed(pixmap(b))
    assert not stitcher.feed(pixmap(texture(501)[:600]))
    assert stitcher.result.toImage() == pixmap(a).toImage()


@pytest.mark.parametrize("period,step", [(350, 266), (400, 266), (500, 266), (550, 266), (550, 8)])
def test_forward_match_cannot_hide_reverse_alias(qapp, period, step):
    page = np.tile(texture()[:period], (3, 1, 1))
    s = ImageStitcher()
    a = pixmap(page[:600])
    assert s.feed(a)
    assert not s.feed(pixmap(page[step:step + 600]))
    assert s.result.toImage() == a.toImage()


def test_blank_margin_floating_action_and_static_side_panel(qapp):
    page = texture()
    page[:, 210:] = 240
    s = ImageStitcher()
    for y in (0, 137, 274):
        view = page[y:y + 600].copy()
        view[:, :84] = page[:600, :84]
        cv2.circle(view, (265, 531), 22, (50, 80, 150), -1)
        if y:
            assert [m.delta for m in context_matches(s._last_input, pixmap(view), 0, 600)] == [137]
        assert s.feed(pixmap(view))
        expected = page[:y + 600].copy()
        cv2.circle(expected, (265, 531 + y), 22, (50, 80, 150), -1)
        assert s.result.copy(84, 0, 236, y + 600).toImage() == pixmap(expected[:, 84:]).toImage()


def test_fading_scrollbar_alone_never_triggers_a_backtrack(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    page[:600, -12:] = 150
    observe(flow, page, 0, 5)
    flow._sample_deadline = -1
    observe(flow, page, 0)
    assert send.call_count == 1 and not flow._recovering and not flow._running
    assert flow._stitcher.height == 600


def test_single_bad_frame_does_not_replace_anchor_or_inject(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    observe(flow, texture(17), 170, 3)
    observe(flow, page, 181, 5)
    assert send.call_count == 1 and not flow._recovering
    assert flow._stitcher.result.toImage() == pixmap(page[:781]).toImage()


def test_animation_returns_to_intermediate_anchor_without_false_bottom(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    observe(flow, page, 190)
    observe(flow, texture(18), 190)
    observe(flow, page, 190, 5)
    assert flow._running and not flow._sample_timer.isActive() and flow._auto_timer.isActive()
    assert flow._stitcher.result.toImage() == pixmap(page[:790]).toImage()
    flow._auto_tick()
    assert send.call_count == 2 and send.call_args.args[1] > 0


def test_late_motion_before_compensation_is_rechecked(scroll):
    flow, page, send = scroll
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    observe(flow, page, 740, 5)
    flow._sample_deadline = -1
    flow._manager.capture_region = lambda *_: pixmap(page[273:873])
    flow._sample_frame(pixmap(page[740:1340]))
    assert send.call_count == 1 and not flow._recovering
    assert flow._stitcher.result.toImage() == pixmap(page[:873]).toImage()


def test_auto_worker_keeps_history_when_compensation_overshoots(scroll):
    flow, page, send = scroll

    def drive(y):
        flow._manager.capture_region = lambda *_: pixmap(page[y:y + 600])
        flow._sample_tick()
        if flow._job:
            flow._collect_match()
        for _ in range(4):
            flow._sample_tick()

    flow._auto_tick()
    flow._on_injected_wheel(-120)
    drive(195)
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    drive(916)
    flow._sample_deadline = -1
    flow._sample_tick()
    assert send.call_args.args[1] == -.5
    flow._on_injected_wheel(60)
    drive(135)
    assert flow._stitcher.viewport_start == 135 and flow._stitcher.height == 795
    flow._auto_tick()
    assert send.call_args.args[1] == .5
    flow._on_injected_wheel(-60)
    drive(314)
    assert flow._stitcher.result.toImage() == pixmap(page[:914]).toImage()
    assert not flow._recovering and flow._auto_timer.isActive()


def test_single_rule_cannot_align_unrelated_text(qapp):
    page = np.full((1100, 320, 3), 255, np.uint8)
    for y, label, baseline, scale in ((315, "old", 390, .6), (770, "NEW", 720, .45)):
        cv2.line(page, (0, y), (319, y), (0, 0, 0))
        cv2.putText(page, label, (40, baseline), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0))
    a, b = pixmap(page[:600]), pixmap(page[500:])
    s = ImageStitcher()
    assert s.feed(a)
    assert not s.feed(b)
    assert s.result.toImage() == a.toImage()
    assert find_shift(a, b) == (0, 0, 0)


def test_footer_counter_does_not_cover_orders(qapp):
    page = np.full((790, 320, 3), 255, np.uint8)
    for i, y in enumerate(range(20, len(page), 30)):
        cv2.putText(page, f"Order {i * 5317:08d}", (15, y),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 0), 1, cv2.LINE_AA)
    s = ImageStitcher()
    for i, offset in enumerate((0, 95, 190)):
        view = page[offset:offset + 600].copy()
        view[-36:] = 235
        view[-5:, 100:180] -= 15 * i
        assert s.feed(pixmap(view))
        expected = page[:offset + 600].copy()
        expected[-36:] = view[-36:]
        assert s.result.toImage() == pixmap(expected).toImage()
        if i:
            assert s._footer == 36


@pytest.mark.parametrize("automatic", [False, True], ids=["direct", "auto"])
def test_full_width_footer_above_sparse_orders(scroll, automatic):
    flow, _, send = scroll
    page = np.full((1000, 320, 3), 255, np.uint8)
    ink = (0, 0, 0)
    for i in range(35):
        cv2.putText(page, f"Order {i * 19725:09d}", (44, 28 * i + 20),
                    cv2.FONT_HERSHEY_SIMPLEX, .56, ink, 1, cv2.LINE_AA)
    page[435:] = 255
    for y in (587, 682):
        cv2.putText(page, "ORDER 7824", (44, y), cv2.FONT_HERSHEY_SIMPLEX, .5, ink, 1, cv2.LINE_AA)

    stitcher = ImageStitcher()
    for i, offset in enumerate((0, 95, 190)):
        view = page[offset:offset + 600].copy()
        view[-36:] = 235
        cv2.putText(view, "Footer", (135, 579), cv2.FONT_HERSHEY_SIMPLEX, .5, ink, 1, cv2.LINE_8)
        view[-5:, 100:180] -= 15 * i
        if not automatic:
            assert stitcher.feed(pixmap(view))
        elif not i:
            flow._last_frame = pixmap(view)
            flow._seed(False)
            flow._manager.capture_region = lambda *_: flow._last_frame
        else:
            flow._auto_tick()
            assert flow._auto_pending
            flow._on_injected_wheel(round(-120 * send.call_args.args[1]))
            observe(flow, view, 0, 5)
            assert not flow._recovering and not flow._sample_timer.isActive()

    if automatic:
        assert send.call_count == 2 and all(call.args[1] > 0 for call in send.call_args_list)
        stitcher = flow._stitcher
    # 两行订单恰好都曾被旧底栏遮住，核对整张成图可同时排除漏字和底栏副本。
    expected = page[:790].copy()
    expected[-36:] = view[-36:]
    assert stitcher._footer == 36
    assert stitcher.result.toImage() == pixmap(expected).toImage()


@pytest.mark.parametrize("step", [1, 5, 10])
def test_small_scroll_keeps_one_complete_floating_circle(qapp, step):
    page = texture()
    page[:, 210:] = 255
    s = ImageStitcher()
    for offset in range(0, 6 * step, step):
        expected = page[:offset + 600].copy()
        cv2.circle(expected, (265, 574 + offset), 22, (50, 80, 150), -1)
        assert s.feed(pixmap(expected[offset:]))
        assert s.result.toImage() == pixmap(expected).toImage(), offset


@pytest.mark.parametrize("scrollbar", [False, True])
def test_repeated_table_stops_without_compensation(scroll, scrollbar):
    flow, _, send = scroll
    row = np.full((60, 320, 3), 255, np.uint8)
    cv2.line(row, (0, 0), (319, 0), (120, 120, 120))
    cv2.putText(row, "Order 1200  500.00", (18, 35), cv2.FONT_HERSHEY_SIMPLEX, .7, (30, 30, 30))
    page = np.tile(row, (12, 1, 1))
    flow._last_frame = pixmap(page[:600])
    original = flow._last_frame.toImage()
    flow._seed(False)
    flow._manager.capture_region = lambda *_: pixmap(page[:600])
    flow._auto_tick()
    flow._on_injected_wheel(-120)
    if scrollbar:
        page[:, -10:] = 123  # 破坏精确匹配，验证容差投票也能传递歧义。
    for offset in (77, 47, 17):
        observe(flow, page, offset, 5)
        assert flow._recovering and not flow._auto_pending
        flow._sample_deadline = -1
        observe(flow, page, offset)
    assert [c.args[1] for c in send.call_args_list] == [1]
    assert flow._recovering and flow._ambiguity and not flow._auto_timer.isActive()
    assert "内容重复" in flow._bar._status.text()
    assert flow._stitcher.result.toImage() == original
