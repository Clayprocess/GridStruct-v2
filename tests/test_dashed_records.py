"""合成的分笔横线、粘连主字段与跨列附行。"""

from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from ocr import OCRResult
from table import analysis
from table.model import GridSpec, PENDING
from table.review import build_document


def _word(x, y, text, width):
    return OCRResult(QRect(x, y, width, 16), text, .99)


def _page():
    return np.full((1200, 800, 3), 255, np.uint8), []


def _analyze(pixels, raw):
    h, w = pixels.shape[:2]
    image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_BGR888)
    model = Mock()
    model.suggest_grid.side_effect = lambda image, **kw: GridSpec((0, image.shape[0]), (0, image.shape[1]))
    tokens, tables = analysis.analyze(image, raw, structure_recognizer=model, skip_fallback=True)
    assert not analysis.unassigned_sources(tokens, tables)[1]
    return [build_document(t.tokens, t.suggestion.selected.grid) for t in tables]


def _records(pixels, raw, top, count, *, header=True, extra=False, solid=False):
    columns = [(32, 150), (230, 18), (312, 90), (474, 90)]
    if extra:
        columns.append((648, 74))
    expected = []
    y = top
    for i in range(-int(header), count):
        fields = [f"{i//2:016}", "甲", "987.65", f"2044-04-{i+1:02}"]
        if extra:
            fields.append(f"X{i}")
        if i < 0:
            fields = [f"列{j}" for j in range(len(columns))]
        for (x, width), text in zip(columns, fields):
            pixels[y:y+16, x:x+width] = 0
            raw.append(_word(x, y, text, width))
        if i >= 0:
            for j in range(3):
                y += 21
                text = f"附行{i}段{j}结束"
                raw.append(_word(32, y, text, 620-j*28))
                pixels[y:y+16, 32:652-j*28] = 0
        expected.append(fields)
        pixels[y+26, 20:760:1 if solid else 6] = 0
        y += 40
    return expected


@pytest.mark.parametrize("header,solid", [(True, False), (False, False), (False, True)])
def test_repeated_records_keep_fields_and_original_notes(header, solid):
    pixels, raw = _page()
    raw.append(_word(32, 14, "独立页眉", 250))
    expected = _records(pixels, raw, 62, 8, header=header, solid=solid)
    raw.append(_word(32, 972, "后续说明", 670))
    doc, = _analyze(pixels, raw)
    assert (doc.source, doc.grid.row_count, doc.grid.column_count) == ("borderless", 8 + header, 4)
    assert not doc.grid.merges
    if header:
        assert doc.rows[0] == tuple(expected[0])
    for i in range(8):
        row = i + header
        assert [doc.rows[row][j] for j in (0, 2, 3)] == [expected[row][j] for j in (0, 2, 3)]
        assert [t.text for t in doc.cells[row][1].tokens] == ["甲", *(f"附行{i}段{j}结束" for j in range(3))]
        assert doc.rows[row][1].splitlines() == ["甲", *(f"附行{i}段{j}结束" for j in range(3))]
        assert doc.cells[row][1].status == PENDING


def test_no_notes_repeated_rules_do_not_pair_off_records():
    pixels, raw = _page()
    for i in range(7):
        y = 32 + i * 44
        raw.extend(_word(x, y, f"{i}-{x}", 56) for x in (32, 234, 428, 569))
        pixels[y+30, 20:760:6] = 0
    doc, = _analyze(pixels, raw)
    assert doc.rows == tuple(tuple(f"{i}-{x}" for x in (32, 234, 428, 569)) for i in range(7))


@pytest.mark.parametrize("title", [True, False])
def test_same_page_distinct_layouts_and_single_record(title):
    pixels, raw = _page()
    _records(pixels, raw, 36, 4, extra=True)
    if title:
        raw.append(_word(32, 493, "新段标题", 560))
    _records(pixels, raw, 525 if title else 488, 1)
    first, second = _analyze(pixels, raw)
    assert [(d.grid.row_count, d.grid.column_count) for d in (first, second)] == [(5, 5), (2, 4)]
    assert first.rows[-1][-1] == "X3"
    assert second.rows[1][2] == "987.65"


def test_ink_gap_splits_joined_main_word_but_not_notes():
    pixels, raw = _page()
    _records(pixels, raw, 36, 3, header=False)
    for i in reversed(range(3)):
        start = 7*i + 2
        raw[start:start+2] = [_word(312, raw[start].box.y(), "ABCDEF", 252)]
    doc, = _analyze(pixels, raw)
    assert [row[2:] for row in doc.rows] == [("ABC", "DEF")] * 3


def test_repeated_question_and_letter_lines_are_not_records():
    pixels, raw = _page()
    raw.extend(_word(x, 3, "页眉", 48) for x in (32, 240, 480))
    for i in range(9):
        y = 32 + i * 110
        raw += [_word(32, y, str(i), 16), _word(70, y, "单列问题", 560),
                _word(32, y+27, "一段正文", 670), _word(32, y+51, "一段答复", 390)]
        pixels[y+83, 20:760:5] = 0
    assert not _analyze(pixels, raw)


def test_portrait_labels_beside_horizontal_prose_are_not_tables():
    pixels, raw = _page()
    for x in (30, 120, 210):
        pixels[60:460, x] = 0
    for y in (60, 260, 460):
        pixels[y, 30:211] = 0
    raw += [OCRResult(QRect(x, y, 30, 130), "侧向标签", .99) for x in (60, 150) for y in (90, 290)]
    raw += [_word(260, 60+i*30, "横向正文", 460) for i in range(12)]
    assert not _analyze(pixels, raw)
