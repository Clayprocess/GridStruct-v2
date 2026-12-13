"""只用合成原生像素检查参考带，避免依赖系统屏幕和字体。"""

import numpy as np
import pytest
from PySide6.QtGui import QImage, QPixmap

from capture.longshot_matching import find_context_shift, find_overlap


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
    from capture.longshot import ImageStitcher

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
