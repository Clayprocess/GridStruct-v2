"""只用合成原生像素检查参考带，避免依赖系统屏幕和字体。"""

import cv2
import numpy as np
import pytest
from PySide6.QtGui import QImage, QPixmap

from capture.longshot import ImageStitcher, LongShotFlow
from capture.longshot_matching import context_matches, find_context_shift, find_overlap


def pixmap(array):
    rows, width, _ = array.shape
    return QPixmap.fromImage(QImage(array.data, width, rows, array.strides[0], QImage.Format_RGB888).copy())


def texture(rows):
    return np.random.default_rng(33).integers(0, 256, (rows, 64, 3), dtype=np.uint8)


@pytest.mark.parametrize("top,bottom", [(0, 216), (216, 0), (70, 216), (216, 216)])
def test_one_or_two_sided_band(qapp, top, bottom):
    size = top + 216 + bottom
    page = texture(size + 324)
    previous = pixmap(page[:size])
    for shift in (173, 215, 216, 217, 324):
        current = pixmap(page[shift:shift + size])
        assert find_context_shift(previous, current, top, 216) == (shift if shift <= 216 else 0)


def test_stationary_desktop_outside_scroll_area(qapp):
    page = texture(864)
    before, after = page[:648].copy(), page[216:].copy()
    after[:100] = before[:100]
    after[-100:] = before[-100:]
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 216


def test_repeated_rows_need_unique_position(qapp):
    page = np.tile(texture(108), (8, 1, 1))
    # 框内恰好只剩一个错误候选，完整参考带却能证明候选不唯一。
    assert find_overlap(pixmap(page[216:432]), pixmap(page[416:632])) == 124
    assert find_context_shift(pixmap(page[:648]), pixmap(page[200:848]), 216, 216) == 0
    page[:216] = texture(216)
    page[432:] = texture(len(page) - 432)
    # 同一随机种子让两侧额外复制了 16 行，仍有跨框竞争位置。
    a, b = pixmap(page[:648]), pixmap(page[200:848])
    assert {m.delta for m in context_matches(a, b, 216, 216)} == {200, 632}
    assert find_context_shift(a, b, 216, 216) == 0
    # 只打破框外复制，框内的重复行仍需靠上下文定位。
    page[432:] = np.roll(page[432:], 1, axis=1)
    assert find_context_shift(pixmap(page[:648]), pixmap(page[200:848]), 216, 216) == 200


def test_unrelated_reference_cannot_override_selected_pixels(qapp):
    page = texture(848)
    after = page[200:].copy()
    after[220] = page[100]
    assert find_context_shift(pixmap(page[:648]), pixmap(after), 216, 216) is None


@pytest.mark.parametrize("top,bottom", [(100, 100), (95, 104), (0, 216), (216, 0)])
def test_gap_cannot_use_repeated_block_as_a_shorter_shift(qapp, top, bottom):
    page = texture(972)
    page[492:604] = page[368:480]
    before, after = page[:648], page[324:].copy()
    after[:top] = before[:top]
    after[648 - bottom:] = before[648 - bottom:]
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 0


@pytest.mark.parametrize("top,bottom,apparent", [
    (168, 168, 200), (158, 175, 195), (184, 146, 216), (216, 138, 206), (135, 216, 198),
])
def test_clipped_band_can_show_identical_frames_for_a_gap_and_a_short_step(qapp, top, bottom, apparent):
    page = texture(972)
    end = 648 - bottom
    # 真实跳过 324 行，重复块恰好覆盖假位移的全部交叠。168/168 时即 [492:604] = [368:480]。
    length = end - top - apparent
    page[top + 324:top + 324 + length] = page[top + apparent:end]
    other = page.copy()
    other[end:end + apparent] = page[top + 324 + length:end + 324]
    before, after = page[:648], page[324:].copy()
    after[:top], after[end:] = before[:top], before[end:]
    assert np.array_equal(before[top:end], other[top:end])
    assert np.array_equal(after[top:end], other[top + apparent:end + apparent])
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 0


@pytest.mark.parametrize("top,bottom,length", [
    (108, 108, 43), (109, 117, 61), (151, 151, 32), (168, 168, 43), (216, 123, 48),
    (216, 216, 43),
])
def test_clipped_context_cannot_fall_back_to_a_local_repeat(qapp, top, bottom, length):
    page = texture(972)
    page[540:540 + length] = page[432 - length:432]
    before, after = page[:648], page[324:].copy()
    after[:top], after[648 - bottom:] = before[:top], before[648 - bottom:]
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == length
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 0


@pytest.mark.parametrize("bars,step", [(216, 86), (168, 162), (168, 173), (108, 216), (100, 200)])
def test_fixed_bars_keep_confirmable_steps(qapp, bars, step):
    page = texture(864)
    before, after = page[:648], page[step:step + 648].copy()
    after[:bars], after[-bars:] = before[:bars], before[-bars:]
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == step


@pytest.mark.parametrize("side", ["upper", "lower"])
@pytest.mark.parametrize("opposite", [168, 216])
def test_one_sided_alias_is_insufficient_for_a_large_step(qapp, side, opposite):
    page = texture(972)
    # 重复块覆盖框内和一侧正文，但另一侧仍在滚动且不支持该位移。
    if side == "upper":
        page[492:583] = page[341:432]
        top, bottom = 168, opposite
    else:
        page[540:631] = page[389:480]
        top, bottom = opposite, 168
    before, after = page[:648], page[324:].copy()
    after[:top], after[-bottom:] = before[:top], before[-bottom:]
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == 43
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 0


@pytest.mark.parametrize("lines", [0, 1])
@pytest.mark.parametrize("fixed,expected", [(100, 173), (168, 0)])
def test_blank_or_single_rule_needs_enough_surrounding_content(qapp, lines, fixed, expected):
    page = texture(864)
    page[389:432] = page[0, 0]
    page[400:400 + lines] = page[1]
    before, after = page[:648], page[173:821].copy()
    after[:fixed], after[-fixed:] = before[:fixed], before[-fixed:]
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == 0
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == expected


@pytest.mark.parametrize("step", [100, 173])
def test_matching_fixed_patterns_do_not_block_unique_inner_overlap(qapp, step):
    page = texture(1000)
    before, after = page[:648].copy(), page[step:step + 648].copy()
    before[:60] = before[-60:] = after[:60] = after[-60:] = page[900:960]
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == 216 - step
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == step


@pytest.mark.parametrize("fixed_top", [True, False])
@pytest.mark.parametrize("animated", [False, True])
def test_one_moving_side_disambiguates_repeated_content(qapp, fixed_top, animated):
    page = texture(848)
    page[216:632] = np.tile(page[216:324], (4, 1, 1))[:416]
    before, after = page[:648], page[200:].copy()
    fixed = slice(0, 216) if fixed_top else slice(432, 648)
    after[fixed] = before[fixed]
    if animated:
        # 固定栏中的时钟变化，不能让另一侧仍在滚动的参考带失效。
        after[fixed][60:68, :10] = page[800:808, :10]
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == 124
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 200


def test_detached_matching_patterns_cannot_veto_inner_overlap(qapp):
    page = texture(1000)
    before, after = page[:648].copy(), page[173:821].copy()
    before[-60:] = after[:60] = page[900:960]
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) is None
    assert find_overlap(pixmap(before[216:432]), pixmap(after[216:432])) == 43


def test_conflicting_single_sides_refuse_append(qapp):
    before, after = texture(648), texture(1300)[652:].copy()
    before[540:556] = before[416:432]
    after[:232] = before[200:432]
    after[216:324] = before[540:648]
    # 上侧连同选区可对上 200，下侧连同选区却指向 324，不能按较小位移追加。
    assert find_context_shift(pixmap(before), pixmap(after), 216, 216) == 0


def test_gap_after_relocating_inside_history_cannot_use_false_tail(qapp):
    page = texture(972)
    page[540:583] = page[489:532]
    stitcher = ImageStitcher()
    first = pixmap(page[216:432])
    assert stitcher.feed(first)
    assert stitcher.feed(pixmap(page[316:532]))
    assert stitcher.relocate(first)
    next_frame = pixmap(page[540:756])
    assert find_overlap(stitcher.result, next_frame) == 43
    shift = find_context_shift(pixmap(page[:648]), pixmap(page[324:]), 216, 216)
    assert shift == 0
    assert not stitcher.feed(next_frame, shift=shift)
    assert stitcher.result.toImage() == pixmap(page[216:532]).toImage()


@pytest.mark.parametrize("extra,period", [(8, 35), (3, 48), (16, 71), (12, 108)])
def test_relocated_shift_counts_only_rows_beyond_history(qapp, extra, period):
    page = texture(864)
    page[432:432 + period + extra] = np.tile(page[432 - period:432], (2, 1, 1))[:period + extra]
    first, current = pixmap(page[216:432]), pixmap(page[432:648])
    stitcher = ImageStitcher()
    assert stitcher.feed(first)
    assert stitcher.feed(pixmap(page[216 + extra:432 + extra]))
    assert stitcher.relocate(first)
    assert find_overlap(stitcher.result, current) == period + extra
    shift = find_context_shift(pixmap(page[:648]), pixmap(page[216:]), 216, 216)
    assert shift == 216
    assert stitcher.feed(current, shift=shift)
    assert stitcher.viewport_start == 216
    assert stitcher.result.toImage() == pixmap(page[216:648]).toImage()


def test_relocated_shift_must_agree_with_every_already_saved_row(qapp):
    page = texture(864)
    stitcher = ImageStitcher()
    first = pixmap(page[216:432])
    assert stitcher.feed(first)
    assert stitcher.feed(pixmap(page[296:512]))
    assert stitcher.relocate(first)
    assert stitcher.feed(pixmap(page[256:472]), shift=40)
    assert stitcher.viewport_start == 40
    saved = pixmap(page[216:512])
    assert stitcher.result.toImage() == saved.toImage()
    # 前 40 行与历史冲突，但尾部有另一段完全相同的 43 行。
    page[472:515] = page[469:512].copy()
    assert not stitcher.feed(pixmap(page[472:688]), shift=216)
    assert stitcher.viewport_start == 40
    assert stitcher.result.toImage() == saved.toImage()


def replay(app, page, steps, *, top=0, bottom=0, sticky=0, foot=0, noise=(), horizontal=False):
    """按实际采样位置驱动滚轮。每步核对绝对视口、可交付前缀和是否进入恢复。"""
    from types import SimpleNamespace
    from unittest.mock import patch
    from PySide6.QtCore import QPoint, QRect
    from capture import DesktopCapture, ScreenFrame

    def oriented(rows):
        return pixmap(np.ascontiguousarray(np.rot90(rows)) if horizontal else rows)

    def sample(y):
        rows = page[y:y + 648].copy()
        rows[:top] = rows[648 - bottom:] = page[0, 0]
        rows[216:216 + sticky] = page[:sticky]
        if foot:
            rows[432 - foot:432] = page[-foot:]
        if y == steps[-1][0][-1] and noise:
            rows[list(noise), 40, 0] ^= 1
        return oriented(rows)

    width = page.shape[1]
    region = QRect(216, 0, 216, width) if horizontal else QRect(0, 216, width, 216)
    initial = sample(0)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), initial.rect(), initial, QPoint())])
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    flow._manager = SimpleNamespace(screens=[], cursor_position=region.center,
                                    screen_at=lambda p: app.primaryScreen())
    with patch("capture.wheelhook.WheelHook.start", return_value=True):
        flow.start_region(shot, region, region)
    app.processEvents()
    if horizontal:
        flow._bar.direction.click()
    flow._bar.move(1000, 0)
    previews = []
    render = flow._bar.set_preview

    def preview(result, frame, axis, position):
        previews.append((position, result.toImage()))
        render(result, frame, axis, position)

    flow._bar.set_preview = preview
    current = 0
    try:
        for positions, viewport, height, recovering in steps:
            previews.clear()
            reference = flow._reference
            saved = flow._stitcher.height
            delta = 60 if positions[0] < current else -60
            if horizontal:
                flow._on_horizontal_wheel(-delta)
            else:
                flow._on_wheel(delta)
            for current in positions:
                pm = sample(current)
                flow._manager.capture_region = lambda *args: pm
                flow._sample_frame()
            flow._sample_deadline = -1
            flow._sample_frame()
            s = flow._stitcher
            assert (s.viewport_start, s.height, flow._recovering) == (viewport, height, recovering), positions
            expected = page[216:216 + height].copy()
            if recovering:
                assert flow._reference is reference
                assert not flow._auto_timer.isActive()
            expected[:sticky] = page[:sticky]
            if foot:
                expected[-foot:] = page[-foot:]
            for row in noise:
                if current == steps[-1][0][-1] and row >= 216 and viewport + row - 216 >= saved:
                    expected[viewport + row - 216, 40, 0] ^= 1
            assert s.result.toImage() == oriented(expected).toImage(), positions
            if recovering:
                assert not previews
            else:
                assert previews[-1] == (viewport, oriented(expected).toImage())
                for y, image in previews[:-1]:
                    length = image.width() if horizontal else image.height()
                    assert y in positions and image == oriented(page[216:216 + length]).toImage()
        flow._finish()
        app.processEvents()
        assert len(delivered) == 1 and delivered[0].toImage() == oriented(expected).toImage()
        assert flow._reference is flow._candidate is flow._witness is flow._attempted_frame is None
        assert flow._ambiguity is None and not flow._bands
    finally:
        flow.cancel()
        flow.deleteLater()


def sparse_table():
    page = np.full((1000, 1516), 255, np.uint8)
    page[::54] = 239
    page[:, ::180] = 239
    rng = np.random.default_rng(918)
    for y in range(31, len(page), 54):
        for x in range(30, 1440, 180):
            cv2.putText(page, str(rng.integers(100, 9900)), (x, y), cv2.FONT_HERSHEY_SIMPLEX, .46, 60, 1, cv2.LINE_AA)
    return cv2.cvtColor(page, cv2.COLOR_GRAY2RGB)


@pytest.mark.parametrize("horizontal", [False, True])
def test_sparse_table_keeps_every_row_during_smooth_scroll(qapp, horizontal):
    # 换向后重新滚动，最后两步合起来恰好是一行，格线重合但各行数字不同。
    replay(qapp, sparse_table(), [((3, 8, 16, 30, 55, 75, 87, 99, 100), 100, 316, False),
                                  ((75, 25, 0), 0, 216, False), ((100,), 100, 316, False),
                                  ((110, 154), 154, 370, False)], horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("strokes", [(), (450,), (410,), (350, 370, 390, 410)])
@pytest.mark.parametrize("noise", [(), (220,)])
def test_sparse_table_repeated_body_stops_before_gap(qapp, horizontal, strokes, noise):
    page = sparse_table()
    if strokes:
        page[330:480] = 255
        if len(strokes) == 1:
            y, = strokes
            page[y:y + 2, 8:32] = texture(2)[:, 8:32]
            page[y + 10:y + 15] = 240
        else:
            # 多处相同笔画没有底纹，连同留白也只有三种行，不能靠行键提名。
            for y in strokes:
                page[y:y + 2, 80:144] = texture(2)
    page[492:804] = np.tile(page[330:492], (2, 1, 1))[:312]
    # 露出的 312 行在 162 与 324 两处完全相同，不能把跳滚误接成又前进 81 行。
    assert np.array_equal(page[330:642], page[492:804])
    replay(qapp, page, [((81,), 81, 297, False), ((324,), 81, 297, True)],
           top=168, bottom=168, horizontal=horizontal, noise=noise)


@pytest.mark.parametrize("jump", [431, 432, 433, 600])
def test_outer_overlap_vetoes_inner_alias(qapp, jump):
    page = texture(1300)
    page[216 + jump:259 + jump] = page[389:432]
    replay(qapp, page, [((jump,), 0, 216, True), ((216,), 216, 432, False), ((432,), 432, 648, False)])


def assert_indistinguishable_jump(qapp, page, previous, near, far, top, bottom, horizontal=False):
    # 在远处复制正文，同时证明已看过的每一行均未改变。仅凭这些帧不能接受近处接缝。
    alternate = page.copy()
    alternate[top + far:648 - bottom + far] = page[top + near:648 - bottom + near]
    assert np.array_equal(page[:648 - bottom + previous[-1]], alternate[:648 - bottom + previous[-1]])
    assert np.array_equal(page[top + near:648 - bottom + near], alternate[top + far:648 - bottom + far])
    for data, y in ((page, near), (alternate, far)):
        steps = confirmed(*previous) + [((y,), previous[-1], previous[-1] + 216, True)]
        replay(qapp, data, steps, top=top, bottom=bottom, horizontal=horizontal)


@pytest.mark.parametrize("bottom", [150, 151, 160])
def test_short_competitor_and_intermediate_positions(qapp, bottom):
    page = texture(1200)
    page[318:653] = np.tile(page[318:474], (3, 1, 1))[:335]
    replay(qapp, page, [((324,), 0, 216, True)], top=150, bottom=bottom)
    assert_indistinguishable_jump(qapp, page, [108], 216, 372, 150, bottom)
    replay(qapp, page, confirmed(80, 166, 240, 324), top=150, bottom=bottom)


@pytest.mark.parametrize("fixed", [168, 215])
def test_indistinguishable_frames_wait_for_a_real_bridge(qapp, fixed):
    page = texture(1200)
    copy = page.copy()
    copy[492:804] = page[341:653]
    assert np.array_equal(copy[324 + fixed:972 - fixed], page[173 + fixed:821 - fixed])
    for data, y in ((page, 173), (copy, 324)):
        replay(qapp, data, [((y,), 0, 216, True)], top=fixed, bottom=fixed)
        if fixed == 168 and y == 324:
            assert_indistinguishable_jump(qapp, data, [81, 162], 243, 394, fixed, fixed)
            steps = (80, 164, 240, y)
        else:
            steps = (81, 162, y) if y == 173 else (81, 162, 243, y)
        replay(qapp, data, [(steps, y, 216 + y, False)], top=fixed, bottom=fixed)


@pytest.mark.parametrize("fixed", [0, 60])
def test_single_pixel_noise_and_sticky_header(qapp, fixed):
    page = texture(1000)
    replay(qapp, page, [((120,), 120, 336, False)], top=fixed, bottom=fixed, noise=(180,))
    replay(qapp, page, [((96,), 96, 312, False)], top=fixed, bottom=fixed, sticky=20, noise=(180,))


def test_history_copy_cannot_override_a_gap_twice(qapp):
    page = texture(1200)
    page[548:772] = page[216:440]
    steps = [((8,), 8, 224, False), ((332,), 8, 224, True), ((0,), 0, 224, False)]
    replay(qapp, page, steps + [((333,), 0, 224, True)])
    replay(qapp, page, steps + [((216,), 216, 432, False)])


def test_relocated_noise_cannot_reintroduce_false_tail(qapp):
    page = texture(1400)
    page[432:475] = np.tile(page[397:432], (2, 1, 1))[:43]
    replay(qapp, page, [((8,), 8, 224, False), ((600,), 8, 224, True), ((0,), 0, 224, False),
                        ((216,), 216, 432, False)], noise=(180, 280))


def test_repeated_viewport_scrolls_with_context(qapp):
    page = texture(1000)
    page[389:605] = np.tile(page[216:389], (2, 1, 1))[:216]
    replay(qapp, page, [((173,), 173, 389, False)])


@pytest.mark.parametrize("bottom", [135, 136])
def test_blank_selection_has_continuous_context(qapp, bottom):
    page = texture(1000)
    page[389:432] = page[0, 0]
    replay(qapp, page, [((173,), 173, 389, False)], top=124, bottom=bottom)


@pytest.mark.parametrize("blank", [3, 11])
def test_trailing_blank_cannot_shorten_single_side(qapp, blank):
    page = texture(1000)
    page[648 - blank:648] = page[864 - blank:864] = page[12, 0]
    replay(qapp, page, [((216,), 216, 432, False)], top=216)


@pytest.mark.parametrize("extra", [1, 8, 43])
def test_history_crossing_is_measured_from_recovered_viewport(qapp, extra):
    page = texture(1600)
    replay(qapp, page, [((extra,), extra, 216 + extra, False), ((600,), extra, 216 + extra, True),
                        ((0,), 0, 216 + extra, False), ((216,), 216, 432, False)])


def test_copied_current_selection_cannot_prove_zero_motion(qapp):
    page = texture(2100)
    page[1606:1822] = page[336:552]
    first = ((120,), 120, 336, False)
    far = ((1390,), 120, 336, True)
    replay(qapp, page, [first, far, ((120,), 120, 336, False)])
    replay(qapp, page, [first, ((700,), 120, 336, True), far])


def test_history_search_requires_consistent_surroundings(qapp):
    page = texture(2300)
    page[1606:1822] = page[270:486]
    # 两份参考都和远处重复块不相交。若真回到 54，原视口 120 的相邻正文也应能对上。
    replay(qapp, page, [((120,), 120, 336, False), ((700,), 120, 336, True),
                        ((1390,), 120, 336, True), ((54,), 54, 336, False)])
    # 历史超过采样带时，确实能回到两个参考都看不到的已保存区段。
    replay(qapp, texture(2400), [((200, 400, 600, 800), 800, 1016, False),
                                 ((1600,), 800, 1016, True), ((54,), 54, 1016, False)])


def test_two_gaps_do_not_trim_saved_tail(qapp):
    replay(qapp, texture(1900), [((120, 240, 360), 360, 576, False), ((900,), 360, 576, True),
                                 ((40,), 40, 576, False), ((180,), 180, 576, False),
                                 ((80,), 80, 576, False), ((220, 420), 420, 636, False),
                                 ((1030,), 420, 636, True), ((50,), 50, 636, False),
                                 ((210, 410, 600), 600, 816, False)])


@pytest.mark.parametrize("apparent", [162, 173, 200])
def test_two_weak_steps_without_end_to_end_evidence_cannot_close_gap(qapp, apparent):
    page = texture(1300)
    # 假中间帧从 324 开始，随后再前进 162。两段局部交叠和真慢滚可以逐字节相同。
    copy = page.copy()
    copy[492:966] = page[168 + apparent:642 + apparent]
    for data, mid, end in ((copy, 324, 486), (page, apparent, apparent + 162)):
        assert np.array_equal(data[168 + mid:480 + end], copy[492:966])
        replay(qapp, data, [((mid, end), 0, 216, True)], top=168, bottom=168)
        steps = (81, 162, 243, 324)
        if data is copy and apparent == 162:
            assert_indistinguishable_jump(qapp, data, [81], 162, 324, 168, 168)
            steps = (80, 160, 316, 324)
        if data is copy and apparent == 173:
            assert_indistinguishable_jump(qapp, data, [81, 162], 243, 394, 168, 168)
            steps = (80, 164, 240, 324)
        replay(qapp, data, [(steps, 324, 540, False)], top=168, bottom=168)


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("pattern", ["r4", "weak", "thick"])
def test_identical_three_observations_need_smaller_steps(qapp, horizontal, pattern):
    a = texture(1500)
    b = a.copy()
    if pattern == "r4":
        b[492:642] = b[330:480]
        b[654:793] = b[341:480]
        a[330:804] = b[492:966]
    else:
        if pattern == "weak":
            a[492:631] = a[341:480]
        else:
            a[492:604] = a[368:480]
        b[492:966] = a[330:804]
    for x, y in ((0, 0), (162, 324), (324, 486)):
        assert np.array_equal(a[168 + x:480 + x], b[168 + y:480 + y])
    for data, mid, end in ((a, 162, 324), (b, 324, 486)):
        # 正序和先跳再回退看到的三帧都相同，任一步都不能把弱重叠当作授权。
        stop = [((end,), 0, 216, True), ((mid,), 0, 216, True), ((end,), 0, 216, True)]
        if data is b:
            assert_indistinguishable_jump(qapp, data, [81], 162, 324, 168, 168, horizontal)
            # 固定栏较窄时有更多不重复的参考行，原选区按 54 行小步也能完成。
            replay(qapp, data, confirmed(*range(54, end + 1, 54)), top=50, bottom=50, horizontal=horizontal)
            slow = confirmed(80, 161, 317, 473, end)
        else:
            slow = confirmed(*range(81, end + 1, 81))
        for steps in ([((mid,), 0, 216, True)], [((mid, end), 0, 216, True)], stop, stop + slow, slow):
            replay(qapp, data, steps, top=168, bottom=168, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("overlap,index", [(23, 0), (24, 13), (25, 1), (39, 18), (47, 23)])
def test_noisy_rival_cannot_disappear_at_anchor(qapp, horizontal, overlap, index):
    page = texture(1200)
    page[318:710] = np.tile(page[318:474], (3, 1, 1))[:392]
    for prefix in ([], [((60,), 60, 276, False), ((0,), 0, 216, False)]):
        replay(qapp, page, prefix + [((324,), 0, 216, True)], top=150, bottom=174 - overlap,
               noise=(150 + index,), horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_previous_viewport_can_contradict_a_single_ordinary_match(qapp, horizontal):
    page = texture(1200)
    page[300:648] = np.tile(page[300:474], (2, 1, 1))
    # 从 0 只看得到 +150，保留的 60 却只支持 +264。两者指向不同位置。
    start = [((60,), 60, 276, False), ((0,), 0, 216, False)]
    rejected = [((324,), 0, 216, True)]
    for rest in (rejected, rejected + [((325,), 0, 216, True)], [((324, 325), 0, 216, True)],
                 rejected + [((0,), 0, 216, False), ((325,), 0, 216, True)],
                 rejected + [((81,), 81, 297, False)]):
        replay(qapp, page, start + rest, top=150, bottom=174, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_noise_in_an_overlap_does_not_rewrite_history(qapp, horizontal):
    replay(qapp, texture(1200), [((120,), 120, 336, False)], noise=(230,), horizontal=horizontal)
    replay(qapp, texture(1200), [((8,), 8, 224, False), ((500,), 8, 224, True),
                                ((0,), 0, 224, False), ((108,), 108, 324, False), ((216,), 216, 432, False)],
           noise=(180, 280), horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_short_backward_repeat_cannot_relocate(qapp, horizontal):
    page = texture(2400)
    page[2080:2088] = page[720:728]
    steps = [((y,), y, 216 + y, False) for y in (180, 360, 540, 720)]
    replay(qapp, page, steps + [((1440,), 720, 936, True)], horizontal=horizontal)
    stitcher = ImageStitcher(horizontal)
    for y in (0, 180, 360, 540, 720, 1440):
        rows = page[y + 216:y + 432]
        pm = pixmap(np.ascontiguousarray(np.rot90(rows)) if horizontal else rows)
        assert stitcher.feed(pm, position=(80 if y == 1440 else y, 0, 0)) == (y != 1440)
    assert stitcher.viewport_start == 720


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("header,footer", [(20, 0), (0, 18), (20, 18)])
def test_covered_context_and_sticky_content(qapp, horizontal, header, footer):
    steps = [((y,), y, y + 216, False) for y in (96, 192, 96, 192)]
    for noise in ((), (180,)):
        replay(qapp, texture(1000), steps, top=216, bottom=216, sticky=header,
               foot=footer, noise=noise, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("top,bottom", [(216, 0), (0, 216)])
def test_static_list_edges_are_checked_at_the_proposed_shift(qapp, horizontal, top, bottom):
    page = texture(1300)
    # 编号列表换页时，两端的缩进、字形和空行恰好相同。
    for y in range(216, 1081, 216):
        page[y:y + 8] = page[0:8]
        page[y - 4:y] = page[10:14]
    replay(qapp, page, [((216,), 216, 432, False), ((432,), 432, 648, False)],
           top=top, bottom=bottom, horizontal=horizontal)


def confirmed(*positions):
    return [((y,), y, y + 216, False) for y in positions]


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("extra", [1, 2, 4, 8, 17])
def test_absent_nomination_still_has_comparable_pixels(qapp, horizontal, extra):
    a = texture(1400)
    b = a.copy()
    b[514:682] = b[290:458]
    a[458:682] = a[682:906]
    # 只有 60 处的已定位样本不同。裁回 0 后，该样本仍能排除 B 的假位置。
    assert np.count_nonzero(np.any(a[250:518] != b[250:518], axis=(1, 2))) == 60
    for y in (0, extra):
        assert np.array_equal(a[290 + y:558 + y], b[514 + y:782 + y])
    for middle in (False, True):
        start = confirmed(60, 0)
        good = confirmed(100) if middle else []
        replay(qapp, a, start + good + confirmed(100 + extra), top=190, bottom=190, horizontal=horizontal)
        stop = [((324,), 0, 216, True)] if middle else []
        stop.append(((324 + extra,), 0, 216, True))
        replay(qapp, b, start + stop, top=190, bottom=190, horizontal=horizontal)
        replay(qapp, b, start + stop + confirmed(81, 162, 243, 324, 324 + extra),
               top=190, bottom=190, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("top,bottom", [(60, 90), (60, 0), (0, 90), (168, 168), (0, 0)])
def test_recovery_checks_only_visible_history_including_margins(qapp, horizontal, top, bottom):
    page = texture(2500)
    page[1816:2032] = page[516:732]
    # 1600 的选区是历史 300 的完整复制，两边仍能看到不同的正文。
    steps = confirmed(*range(100, 701, 100)) + [((1500,), 700, 916, True), ((1600,), 700, 916, True)]
    steps += [((y,), y, 916, False) for y in (300, 400, 500, 600, 700)]
    replay(qapp, page, steps + confirmed(800), top=top, bottom=bottom, horizontal=horizontal)


def ambiguous_pages():
    b = texture(1600)
    b[280:692] = np.tile(b[280:474], (3, 1, 1))[:412]
    a = b.copy()
    a[498:900] = a[692:1094]
    return a, b


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("increments", [(21,), (20, 21), (1, 3, 11, 20, 21, 22, 25, 30, 40)])
def test_leaving_a_competitor_does_not_resolve_it(qapp, horizontal, increments):
    a, b = ambiguous_pages()
    for step in (0, *increments):
        assert np.array_equal(a[280 + step:628 + step], b[474 + step:822 + step])
    for page, origin in ((a, 130), (b, 324)):
        sequence = (origin, *(origin + step for step in increments))
        waiting = [((y,), 0, 216, True) for y in sequence]
        for steps in (waiting, [(sequence, 0, 216, True)]):
            replay(qapp, page, steps, top=150, bottom=150, horizontal=horizontal)
        # 退回 72 看到的正文可排除其中一个起点，再按小步把缺少的内容真正采进选区。
        slow = (72, 144, 151) if page is a else (72, 144, 216, 288, 345)
        replay(qapp, page, waiting + confirmed(*slow), top=150, bottom=150, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_short_competitor_without_known_second_position(qapp, horizontal):
    page = texture(1200)
    page[300:652] = np.tile(page[300:474], (3, 1, 1))[:352]
    replay(qapp, page, [((324,), 0, 216, True), ((325,), 0, 216, True)],
           top=150, bottom=170, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_competition_survives_a_previous_known_position(qapp, horizontal):
    a, b = ambiguous_pages()
    copy = b.copy()
    copy[560:1037] = b[366:843]
    # 独立从 72 继续，144 首次出现竞争。216 也可能是 410，后续画面依然相同。
    for y, z in zip((0, 72, 144, 216, 288, 345), (0, 72, 144, 410, 482, 539)):
        assert np.array_equal(b[150 + y:498 + y], copy[150 + z:498 + z])
    for page, end in ((b, (216, 288, 345)), (copy, (410, 482, 539))):
        waiting = [((y,), 72, 288, True) for y in (144, *end)]
        replay(qapp, page, confirmed(72) + waiting, top=150, bottom=150, horizontal=horizontal)
    # 另一次采集把固定栏移出参考带，270 处能同时看到重复段的两端，消除周期歧义。
    replay(qapp, b, confirmed(72, 144, 216, 270, 315, 345), horizontal=horizontal)
    replay(qapp, copy, confirmed(72, 144, 216, 270, 315, 410, 482, 539), horizontal=horizontal)
    replay(qapp, a, confirmed(72, 144, 151), top=150, bottom=150, horizontal=horizontal)
    replay(qapp, b, confirmed(72, 240, 288, 345), top=150, bottom=150, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_direct_jump_with_only_an_edge_of_the_competing_copy(qapp, horizontal):
    for page, offset in zip(ambiguous_pages(), (151, 345)):
        for noise in ((), (150,), (152,)):
            replay(qapp, page, [((offset,), 0, 216, True)], top=150, bottom=150, noise=noise, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_only_farther_reference_sees_a_competing_copy(qapp, horizontal):
    page = texture(1200)
    page[300:652] = np.tile(page[300:474], (3, 1, 1))[:352]
    for step in ([(324,), (325,)], [(324, 325)], [(325,)]):
        replay(qapp, page, confirmed(4, 0) + [(ys, 0, 216, True) for ys in step],
               top=150, bottom=174, horizontal=horizontal)


@pytest.mark.parametrize("horizontal", [False, True])
def test_large_steps_inside_preserved_history_can_resume(qapp, horizontal):
    steps = confirmed(*range(100, 701, 100)) + [((1500,), 700, 916, True)]
    steps += [((y,), y, 916, False) for y in (300, 600, 700)]
    replay(qapp, texture(2400), steps + confirmed(800), top=60, bottom=90, horizontal=horizontal)
