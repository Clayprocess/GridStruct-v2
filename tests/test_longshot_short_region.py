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
