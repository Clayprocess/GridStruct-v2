"""自动网格的等价性、合并索引和校正边界。"""

from dataclasses import replace
from random import Random
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from table import analysis, grid
from table.model import CORRECTED, CellCorrection, CellMerge, GridSpec, Rect, Token
from table.review import build_document, carry_over, unreplaced_tokens


def reference(target, lower, upper, boxes, horizontal):
    if lower > upper:
        return target
    spans = [(b.top, b.bottom) if horizontal else (b.left, b.right) for b in boxes]
    best_rank = (-float("inf"), -float("inf"))
    for position in range(lower, upper + 1):
        crossings = sum(start < position < end for start, end in spans)
        clearance = min((min(abs(position - a), abs(position - b)) for a, b in spans), default=0)
        rank = (-crossings, clearance - abs(position - target) * .05)
        if rank > best_rank:
            best, best_rank = position, rank
    return best


@pytest.mark.parametrize("horizontal", [False, True])
def test_nearest_clear_matches_original(horizontal):
    rng = Random(123)
    for count in (0, 1, 2, 10, 70):
        boxes = []
        for _ in range(count):
            x, y = rng.randrange(-20, 120), rng.randrange(-20, 120)
            boxes.append(Rect(x, y, x + rng.randrange(1, 40), y + rng.randrange(1, 40)))
        if count > 1:
            boxes.extend([Rect(20, 20, 20, 20), Rect(30, 30, 31, 31)])
        axis = grid._axis_clearance(boxes, 100, horizontal)
        for _ in range(100):
            lo, hi = sorted(rng.sample(range(101), 2))
            target = rng.randrange(-10, 111)
            assert grid._nearest_clear(target, lo, hi, axis) == reference(target, lo, hi, boxes, horizontal)
        assert grid._nearest_clear(3, 5, 4, axis) == 3
        assert grid._nearest_clear(3, 5, 5, axis) == 5


def test_equal_scores_choose_first_pixel():
    axis = grid._axis_clearance([Rect(49, 49, 51, 51)], 100, True)
    assert grid._nearest_clear(50, 48, 52, axis) == 48


@pytest.mark.parametrize("merge", [
    (-1, 0, 1, 2), (0, -1, 2, 1), (1, 0, 0, 1), (0, 1, 2, 0),
    (0, 0, 3, 1), (0, 0, 1, 3), (1, 0, 1, 2), (0, 1, 2, 1),
])
def test_invalid_merges(merge):
    with pytest.raises(ValueError):
        GridSpec((0, 10, 20), (0, 10, 20), (CellMerge(*merge),))


def test_lazy_merges_are_local_to_grid():
    merged = CellMerge(0, 0, 2, 2)
    spec = GridSpec((0, 10, 20), (0, 10, 20, 30), (merged,))
    other = replace(spec)
    seen = {spec}
    assert spec._merge_map is None
    assert spec.anchor(1, 1) == (0, 0) and spec.is_covered(1, 0)
    assert spec.merge_at(0, 0) == merged and not spec.is_covered(0, 0)
    assert spec.merge_at(0, 2) is None and other in seen
    assert other._merge_map is None
    assert spec.without_merges({(0, 0)}).anchor(1, 1) == (1, 1)
    with pytest.raises(ValueError):
        replace(spec, merges=(merged, CellMerge(0, 1, 1, 3)))


def test_corrections_skip_unrelated_lines():
    tokens = tuple(Token("甲乙", .9, Rect(0, y, 20, y + 10)) for y in (0, 10, 20))
    spec = GridSpec((0, 10, 20, 30), (0, 20))
    doc = build_document(tokens, spec)
    with patch("table.review.unreplaced_tokens") as scan:
        assert carry_over(doc, doc) is doc
        scan.assert_not_called()
    part = CellCorrection(Rect(0, 5, 10, 15), "丙", CORRECTED)
    remaining = unreplaced_tokens(tokens, (part,))
    assert remaining[0].text == "乙" and remaining[1:] == tokens[1:]


def test_only_whole_page_shares_masks():
    pixels = np.full((200, 240, 3), 255, np.uint8)
    with patch.object(analysis, "image_to_bgr", return_value=pixels), \
            patch.object(analysis.SlanetPlus, "suggest_grid", return_value=None), \
            patch.object(grid, "rule_masks", wraps=grid.rule_masks) as masks:
        analysis.analyze(None, tokens=())
        masks.assert_called_once()
        masks.reset_mock()
        pixels[30:90, 20:120] = 0
        _, (table,) = analysis.analyze(None, tokens=())
        assert table.rect == QRect(18, 28, 104, 64)
        assert [call.args[0].shape[:2] for call in masks.call_args_list] == [(200, 240), (64, 104)]


def test_broken_rules_preserve_adjacent_digits():
    # 整页 48 像素的检测核会滤掉短竖线，裁区 12 像素的核应当找回它们。
    pixels = np.full((1200, 1200, 3), 255, np.uint8)
    pixels[100:221, 100:401:300] = 0
    pixels[100:221:40, 100:401] = 0
    tokens = []
    for y in range(100, 220, 40):
        pixels[y:y + 39, 200:301:100] = 0
        for x in (114, 314):
            if (x, y) == (314, 140):
                chars = (("1", 290, 298), ("5", 302, 310))
                tokens.append(Token("15", .9, Rect(290, 155, 310, 165), chars))
                for ch, left, _ in chars:
                    cv2.putText(pixels, ch, (left, 165), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 0, 0), 1)
            else:
                tokens.append(Token("123", .9, Rect(x, y + 15, x + 24, y + 25)))
                cv2.putText(pixels, "123", (x, y + 25), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 0, 0), 1)
    image = QImage(pixels.data, 1200, 1200, pixels.strides[0], QImage.Format_BGR888)
    _, (auto,) = analysis.analyze(image, tokens=tuple(tokens))
    assert auto.rect == QRect(98, 98, 306, 126)
    _, (manual,) = analysis.analyze(image, tokens=tuple(tokens), regions=[auto.rect])
    assert auto == manual
    selected = auto.suggestion.selected
    assert selected.grid.vertical_lines == (0, 101, 202, 306)
    assert selected.score == pytest.approx(.7267852151225664)
    assert build_document(auto.tokens, selected.grid).rows[1] == ("123", "1", "5")


def test_multiple_regions_match_independent_crops():
    pixels = np.full((500, 600, 3), 255, np.uint8)
    for y, background in ((10, 250), (310, 220)):
        pixels[y:y + 141, 10:432] = background
        pixels[y:y + 141, 10:432:140] = 0
        pixels[y:y + 141:70, 10:432] = 0
    image = QImage(pixels.data, 600, 500, pixels.strides[0], QImage.Format_BGR888)
    _, tables = analysis.analyze(image, tokens=())
    assert len(tables) == 2
    assert tables == analysis.analyze(image, tokens=(), regions=[t.rect for t in tables])[1]
