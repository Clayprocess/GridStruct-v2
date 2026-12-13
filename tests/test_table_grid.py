"""自动网格的等价性、合并索引和校正边界。"""

from dataclasses import replace
from random import Random
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QRect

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


def test_auto_regions_share_page_masks():
    pixels = np.full((200, 240, 3), 255, np.uint8)
    for y in (10, 110):
        pixels[y:y + 71, 10:222:70] = 0
        pixels[y:y + 71:35, 10:222] = 0
    with patch.object(analysis, "image_to_bgr", return_value=pixels), \
            patch.object(analysis.SlanetPlus, "suggest_grid", return_value=None), \
            patch.object(grid, "rule_masks", wraps=grid.rule_masks) as masks:
        _, tables = analysis.analyze(None, tokens=())
        assert len(tables) == 2
        masks.assert_called_once()
        masks.reset_mock()
        analysis.analyze(None, tokens=(), regions=[QRect(0, 0, 60, 90)])
        assert masks.call_args.args[0].shape == (90, 60, 3)
