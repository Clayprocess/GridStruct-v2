"""扫描几何回归，所有像素和文字均现场合成。"""

from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage

from table import analysis, grid
from table.deskew import detect_skew, straighten
from table.model import CellMerge, GridSpec, Rect, SourceSpan, Token
from table.pages import ImagePage
from table.review import build_document


def _image(pixels):
    height, width = pixels.shape[:2]
    return QImage(pixels.data, width, height, pixels.strides[0], QImage.Format_BGR888).copy()


def _word(text, x, y, width=70):
    return Token(text, .99, Rect(x, y, x + width, y + 20),
                 source=SourceSpan(f"{x}-{y}", 0, len(text)))


@pytest.mark.parametrize("streak", [slice(None), slice(60, 741)])
def test_faint_streak_does_not_connect_frames_or_add_footer(streak):
    pixels = np.full((840, 640, 3), 255, np.uint8)
    pixels[streak, 528] = 224
    words = []
    for y in (60, 320, 580):
        pixels[y:y+161:80, 60:581] = 0
        pixels[y:y+161, 60:581:260] = 0
        words.append(_word("sample", 90, y+20))
    pixels[740:821, 320] = 0
    footer = _word("42", 310, 795, 22)
    model = Mock()
    model.suggest_grid.return_value = None
    tokens, tables = analysis.analyze(_image(pixels), tokens=(*words, footer), structure_recognizer=model)
    assert len(tables) == 3
    for table in tables:
        spec = table.suggestion.selected.grid
        assert (spec.row_count, spec.column_count, table.source) == (2, 2, "ruled")
    assert tables[-1].rect.bottom() < footer.box.top
    assert analysis.unassigned_sources(tokens, tables) == ((footer,), ())


@pytest.mark.parametrize("tone", [0, 231])
def test_supported_light_divider_survives(tone):
    pixels = np.full((240, 480, 3), 255, np.uint8)
    pixels[30:211:90, 30:451] = tone
    pixels[30:211, 30:451:420] = tone
    pixels[30:211, 240] = 231
    rect, = analysis.table_regions(pixels)
    x, y, w, h = rect.getRect()
    result = grid.suggest(pixels[y:y+h, x:x+w], [_word("A", 40, 40)], region_source="ruled")
    assert result.selected.grid.column_count == 2


def test_critical_tilt_uses_one_render_transform():
    pixels = np.full((1600, 1200, 3), 255, np.uint8)
    for top in (150, 650, 1150):
        for y in range(top, top + 301, 100):
            cv2.line(pixels, (100, y), (1100, y), (0, 0, 0), 2)
        for x in range(100, 1101, 200):
            cv2.line(pixels, (x, top), (x, top+300), (0, 0, 0), 2)
        cv2.putText(pixels, "1234", (330, top+60), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    upright = _image(pixels)
    assert ImagePage(upright).render() is upright
    tilted = straighten(upright, .45)
    assert not analysis.table_regions(analysis.image_to_bgr(tilted))
    page = ImagePage(tilted)
    result = page.render()
    assert -.5 < page.correction <= -.3
    assert result == page.render() == straighten(tilted, page.correction)
    frames = analysis.table_regions(analysis.image_to_bgr(result))
    assert len(frames) == 3
    # 取原图左上交点映回画布，避开中心点不能区分旋转方向的问题。
    source = np.array([[100.5, 150.5]]) - [600, 800]
    rotated = source @ cv2.getRotationMatrix2D((0, 0), .45, 1)[:, :2].T
    point = QPointF(*(rotated[0] + [tilted.width()/2, tilted.height()/2]))
    mapped = page.source_to_render.map(point)
    assert result.pixelColor(mapped.toPoint()).value() < 80
    assert frames[0].contains(mapped.toPoint())


def test_critical_tilt_already_closed_keeps_original_pixels():
    pixels = np.full((720, 600, 3), 255, np.uint8)
    for y in range(60, 661, 100):
        cv2.line(pixels, (50, y), (550, y), (0, 0, 0), 2)
    for x in (50, 300, 550):
        cv2.line(pixels, (x, 60), (x, 660), (0, 0, 0), 2)
    tilted = straighten(_image(pixels), .4)
    assert -.5 < detect_skew(tilted) <= -.4
    page = ImagePage(tilted)
    assert page.render() is tilted and page.source_to_render.isIdentity()


def test_continuous_sloping_columns_need_no_single_full_pixel_column():
    pixels = np.full((1100, 620, 3), 255, np.uint8)
    for i in range(11):
        y = 50 + i * 100
        cv2.line(pixels, (40+i, y), (560+i, y), (0, 0, 0), 2)
    for x in (40, 300, 560):
        cv2.line(pixels, (x, 50), (x+10, 1050), (0, 0, 0), 2)
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analysis.analyze(_image(pixels), tokens=(_word("test", 90, 75),),
                                   structure_recognizer=model)
    spec = table.suggestion.selected.grid
    assert (table.source, spec.row_count, spec.column_count) == ("ruled", 10, 2)


def test_word_edge_keeps_last_digit_and_real_column_gap_still_splits():
    spec = GridSpec((0, 48), (0, 100, 200), region_source="ruled")
    word = _word("1234.56", 34, 12, 72)
    doc = build_document([word], spec)
    assert doc.rows == (("1234.56", ""),)
    assert doc.cell(0, 0).tokens[0].source == word.source
    joined = Token("1234", .99, Rect(65, 12, 110, 32),
                   (("1", 65, 75), ("2", 75, 85), ("3", 85, 95), ("4", 105, 110)))
    assert build_document([joined], spec).rows == (("123", "4"),)


def test_displaced_axes_use_gap_or_closed_rules():
    pixels = np.full((180, 300, 3), 255, np.uint8)
    words = [_word("1234.56", 44, 15), _word("2345.67", 44, 85)]
    proposal = GridSpec((0, 145, 180), (0, 105, 300))
    pixels[2:179:176, 2:299] = 0
    pixels[2:179, 2:299:296] = 0
    result = grid.suggest(pixels, words, proposal, region_source="ruled")
    candidate, = [c for c in (result.selected, *result.alternatives) if c.strategy == grid.STRUCTURE]
    assert 35 <= candidate.grid.horizontal_lines[1] <= 85
    assert candidate.grid.vertical_lines[1] >= 114
    pixels[60, 2:299] = 0
    pixels[2:179, 140] = 0
    result = grid.suggest(pixels, words, proposal, region_source="ruled")
    assert result.selected.grid.horizontal_lines == (0, 60, 180)
    assert result.selected.grid.vertical_lines == (0, 140, 300)
    assert build_document(words, result.selected.grid).rows == (("1234.56", ""), ("2345.67", ""))


def test_nested_regions_deduplicate_only_shared_sources():
    pixels = np.full((560, 660, 3), 255, np.uint8)
    pixels[[20, 120, 520], 20:641] = 0
    pixels[20:521, 20:641:620] = 0
    pixels[200:461:130, 80:581] = 0
    pixels[200:461, 80:581:250] = 0
    assert len(analysis.table_regions(pixels)) == 2
    outside = _word("same", 150, 50)
    assert len(analysis.document_regions(pixels, [outside])) == 2
    inner = _word("same", 150, 235)
    rect, = analysis.document_regions(pixels, [outside, inner])
    assert rect.contains(150, 50) and rect.contains(150, 235)


@pytest.mark.parametrize("start", [320, 450])
def test_keep_partial_total_row(start):
    pixels = np.full((840, 640, 3), 255, np.uint8)
    pixels[60:221:80, 60:581] = 0
    pixels[60:221, 60:581:130] = 0
    pixels[220:301, start:581:130] = 0
    pixels[300, start:581] = 0
    totals = tuple(_word(str(120 + i), x + 20, 250) for i, x in enumerate(range(60, 580, 130))
                   if x >= start)
    model = Mock()
    model.suggest_grid.return_value = None
    tokens, (table,) = analysis.analyze(_image(pixels), tokens=totals, structure_recognizer=model)
    assert table.rect.bottom() >= 300
    assert analysis.unassigned_sources(tokens, (table,)) == ((), ())


def _divided_rows(breaks):
    pixels = np.full((211, 301, 3), 255, np.uint8)
    pixels[5:206:40, 5:296] = 0
    pixels[5:206, 5:296:145] = 0
    for y in breaks:
        pixels[y, 150] = 255
    chars = tuple((str(i), x, x + 8) for i, x in enumerate(range(80, 141, 10), 1)) + (("8", 152, 158),)
    words = [Token("12345678", .99, Rect(75, y, 158, y + 20), chars) for y in range(15, 206, 40)]
    return pixels, words


@pytest.mark.parametrize("breaks", [(), (80,), (80, 160)])
def test_solid_divider_in_narrow_glyph_gap(breaks):
    pixels, words = _divided_rows(breaks)
    chars = words[0].chars
    spec = grid.suggest(pixels, words, region_source="ruled").selected.grid
    assert spec.vertical_lines == (0, 150, 301)
    assert build_document(words, spec).rows == (("1234567", "8"),) * 5
    proposed = grid.suggest(pixels, words, spec, region_source="ruled")
    assert build_document(words, proposed.selected.grid).rows == (("1234567", "8"),) * 5
    # 不得将断口上下的线段合成一整条，误切没有连续实线覆盖的词框。
    if breaks:
        across_break = Token("12345678", .99, Rect(75, 68, 158, 88), chars)
        assert build_document([across_break], spec).rows[1] == ("12345678", "")
    restored = spec.with_merge(CellMerge(0, 0, 1, 2)).without_merges({(0, 0)})
    assert restored.region_source == "ruled"
    assert build_document(words, restored).rows == (("1234567", "8"),) * 5
    crossed = Token("12345678", .99, words[0].box, chars[:-1] + (("8", 149, 158),))
    assert build_document([crossed], spec).rows[0] == ("12345678", "")
    # 同一缝隙若只有模型轴，不能据此把词尾移到下一格。
    inferred = GridSpec(spec.horizontal_lines, spec.vertical_lines, region_source="ruled")
    assert build_document(words, inferred).rows == (("12345678", ""),) * 5


@pytest.mark.parametrize("compact", [False, True])
def test_one_interrupted_word_does_not_move_other_rows(compact):
    pixels, words = _divided_rows((70, 160))
    if compact:
        words[1] = _word("1234.56", 75, 55, 83)
    proposal = GridSpec((0, 45, 85, 125, 165, 211), (0, 150, 301))
    spec = grid.suggest(pixels, words, proposal, region_source="ruled").selected.grid
    assert spec.vertical_lines == (0, 150, 301)
    split = ("1234567", "8")
    assert build_document(words, spec).rows == (split, (words[1].text, ""), split, split, split)


@pytest.mark.parametrize("bottom", [False, True])
def test_short_merged_edge_row_beats_false_full_divider(bottom):
    pixels = np.full((385, 1600, 3), 255, np.uint8)
    xs = (4, 320, 640, 960, 1280, 1595)
    ys = (4, 22, 67, 112, 157, 202, 247, 292, 337, 380)
    if bottom:
        ys = tuple(384 - y for y in reversed(ys))
    for y in ys:
        cv2.line(pixels, (xs[0], y), (xs[-1], y), (0, 0, 0), 2)
    for x in xs:
        top = ys[1] if x == xs[1] and not bottom else ys[0]
        end = ys[-2] if x == xs[1] and bottom else ys[-1]
        cv2.line(pixels, (x, top), (x, end), (0, 0, 0), 2)
    row = 8 if bottom else 0
    label = Token("HEAD", .99, Rect(296, ys[row] + 2, 344, ys[row] + 16))
    words = [label, *(_word("data", x + 40, ys[r] + 10)
                      for r in range(9) if r != row for x in xs[:-1])]
    proposal = GridSpec((0, *ys[1:-1], 385), (0, *xs[1:-1], 1600), (CellMerge(row, 0, row+1, 2),))
    spec = grid.suggest(pixels, words, proposal, region_source="ruled").selected.grid
    assert spec.merges == proposal.merges
    assert build_document(words, spec).rows[row][:2] == ("HEAD", "")
    assert grid.suggest(pixels, words, region_source="ruled").selected.strategy != grid.RULES

    # 同样的窄表头，竖线只有中段小缺口时仍可按整列覆盖复原。
    cv2.line(pixels, (xs[1], ys[0]), (xs[1], ys[-1]), (0, 0, 0), 2)
    pixels[180:184, xs[1]-1:xs[1]+2] = 255
    result = grid.suggest(pixels, words[1:], region_source="ruled")
    assert result.selected.strategy == grid.RULES
    assert result.selected.grid.column_count == 5
