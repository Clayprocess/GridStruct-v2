"""一期 A 的匿名几何反例。锁定原入口输出与证据，不把旧阅读顺序当成新排版目标。"""

from collections import Counter
from dataclasses import replace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage

from ocr import OCRDocument, OCREngine, OCRResult
from styles import tokens as T
from table import ColumnGroup, TableBlock, analysis, build_page_layout, controller
from table.pages import ImagePage
from table.dialog import TableDialog
from table.model import CORRECTED, CellCorrection, GridSpec, Rect
from table.review import TableReview, split_at_columns, unreplaced_tokens
from table.session import table_state_from_result


def _table_state(result, has_text):
    rect = result.rect
    model_rect = None if rect is None else Rect(rect.x(), rect.y(), rect.x() + rect.width(), rect.y() + rect.height())
    return table_state_from_result(replace(result, rect=model_rect), has_text)


@pytest.fixture(autouse=True)
def existing_evidence(monkeypatch):
    monkeypatch.setattr(OCREngine, "recognize_image", Mock(side_effect=AssertionError("重复 OCR")))
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels, **_kw: None)


def paper(width=830, height=245):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    return image


def item(key, x, y, w, h, text=None, **kwargs):
    return OCRResult(QRect(x, y, w, h), text or key, .99, item_id=key, **kwargs)


def evidence(document):
    return [token for row in document.cells for cell in row for token in cell.tokens]


def assert_coverage(raw, tokens):
    originals = {r.item_id: r.text for r in raw}
    expected = Counter((key, i) for key, text in originals.items()
                       for i, ch in enumerate(text) if not ch.isspace())
    actual = Counter()
    for token in tokens:
        span = token.source
        text = originals[span.item_id]
        assert 0 <= span.start < span.end <= len(text)
        positions = span.indices or range(span.start, span.end)
        assert positions[0] == span.start and positions[-1] + 1 == span.end
        assert "".join(text[i] for i in positions) == token.text
        actual.update((span.item_id, i) for i in range(span.start, span.end) if not text[i].isspace())
    assert actual == expected


@pytest.mark.parametrize("width", [266, 279])
@pytest.mark.parametrize("scale", [1, 2])
def test_letterhead(width, scale):
    # 右上编号与最长地址横向交叠，标题加宽 13px 会堵住原本贯通的切栏线。
    boxes = [
        ("NAME", 15, 30, width, 40), ("BANK", 15, 74, 195, 14), ("BRANCH", 15, 92, 152, 14),
        ("ADDR1", 310, 30, 130, 14), ("ADDR2", 310, 48, 165, 14),
        ("ADDR3", 310, 66, 210, 14), ("ADDR4", 310, 84, 410, 14),
        ("ADDR5", 310, 102, 160, 14), ("URL", 310, 120, 150, 14), ("TEL", 310, 138, 140, 14),
        ("NO", 680, 10, 125, 18),
        ("TO", 15, 185, 95, 14), ("RECIPIENT", 15, 203, 230, 14), ("OFFICE", 15, 221, 160, 14),
    ]
    raw = tuple(item(key, *(v * scale for v in coords)) for key, *coords in boxes)
    legacy = OCRDocument(raw).recognized_text()
    if width == 266:
        assert legacy.index("TO") < legacy.index("ADDR1")
    else:
        assert "NAME ADDR1 ADDR2" in legacy
    tokens, (table,) = analysis.analyze(paper(830 * scale, 245 * scale), raw)
    assert table.source == "fallback"
    assert_coverage(raw, tokens)
    review = _table_state(table, True).review
    assert_coverage(raw, evidence(review.document))
    image = paper(830 * scale, 245 * scale)
    layout = build_page_layout(ImagePage(image, raw), image.size().toTuple(), tokens, [review])
    header = layout.blocks[0]
    assert isinstance(header, ColumnGroup) and len(header.columns) == 3
    name, address, note, *recipient = layout.reading_order()
    assert [b.role for b in (name, address, note)] == ["heading", "address", "aside"]
    assert name.text == "NAME\nBANK\nBRANCH"
    assert address.text.splitlines() == ["ADDR1", "ADDR2", "ADDR3", "ADDR4", "ADDR5", "URL", "TEL"]
    assert note.text == "NO"
    assert [s.item_id for b in recipient for s in b.sources] == ["TO", "RECIPIENT", "OFFICE"]
    assert Counter(s for b in layout.reading_order() for s in b.sources) == Counter(t.source for t in tokens)


def test_mixed_page():
    pixels = np.full((2339, 1654, 3), 255, np.uint8)
    raw = [item(f"line{i}", 180, y, 980, 30) for i, y in enumerate((160, 230, 900, 970, 1700, 1770))]
    for n, y in enumerate((420, 1200)):
        pixels[y:y + 245:81, 180:1141] = 0
        pixels[y:y + 245, 180:1141:320] = 0
        for i in range(9):
            raw.append(item(f"{n}-{i}", 220 + i % 3 * 320, y + 25 + i // 3 * 81,
                            85, 28, f"{n * 9 + i:04d}"))
    image = QImage(pixels.data, 1654, 2339, pixels.strides[0], QImage.Format_BGR888)
    tokens, tables = analysis.analyze(image, raw)
    assert len(tables) == 2
    cells = []
    for n, table in enumerate(tables):
        doc = _table_state(table, True).review.document
        assert table.source == doc.source == "ruled"
        assert doc.rows == tuple(tuple(f"{n * 9 + r * 3 + c:04d}" for c in range(3)) for r in range(3))
        cells.extend(evidence(doc))
    outside, shared = analysis.unassigned_sources(tokens, tables)
    assert not shared
    assert [t.text for t in outside] == [f"line{i}" for i in range(6)]
    assert_coverage(raw, [*outside, *cells])
    reviews = [_table_state(t, True).review for t in tables]
    layout = build_page_layout(ImagePage(image, raw), (1654, 2339), tokens, reviews)
    blocks = list(layout.reading_order())
    assert [block.document for block in blocks if isinstance(block, TableBlock)] == [r.document for r in reviews]
    assert [s.item_id for b in blocks for s in b.sources] == [
        "line0", "line1", *(f"0-{i}" for i in range(9)), "line2", "line3",
        *(f"1-{i}" for i in range(9)), "line4", "line5",
    ]


@pytest.mark.parametrize("empty", [False, True])
def test_fallback_and_reuse(empty):
    image = paper()
    raw = () if empty else tuple(item(str(i), 10, 10 + i * 45, 700, 24, "整页正文") for i in range(4))
    delivered = []
    tokens, (table,) = analysis.analyze(image, raw, on_results=delivered.append)
    assert delivered == [raw]
    assert table.rect == image.rect()
    review = _table_state(table, bool(raw)).review
    expected = (("",),) if empty else (("整页正文",),) * 4
    assert review.document.rows == expected
    assert table.source == review.document.source == "fallback"
    assert_coverage(raw, evidence(review.document))
    reused, manual = analysis.analyze(image, tokens=tokens, regions=[table.rect, table.rect])
    assert reused is tokens
    assert len(manual) == 2
    for result in manual:
        doc = _table_state(result, bool(raw)).review.document
        assert doc.source == result.source == "manual"
        assert doc.rows == review.document.rows
    # 同坐标两个框在原入口分别可校对，交叠证据必须能逐项列出，不能当两份正文消费。
    assert analysis.unassigned_sources(tokens, manual) == ((), tokens)
    assert analysis.unassigned_sources(tokens, ()) == (tokens, ())
    review.replace_source(manual[0].tokens, manual[0].suggestion.selected.grid, (0, 0))
    assert review.document.source == "manual"
    review.undo()
    assert review.document.source == "fallback"


@pytest.mark.parametrize("raw", [(), (item("p", 20, 10, 100, 20),)])
def test_retry_after_structure_failure(raw):
    image, delivered = paper(), []
    with patch.object(OCREngine, "recognize_image", return_value=raw) as recognize:
        with patch.object(analysis.SlanetPlus, "suggest_grid", side_effect=RuntimeError("结构失败")):
            with pytest.raises(RuntimeError, match="结构失败"):
                analysis.analyze(image, on_results=delivered.append)
        assert delivered == [raw]
        tokens, (table,) = analysis.analyze(image, results=delivered[0])
        analysis.analyze(image, tokens=tokens, regions=[table.rect])
        recognize.assert_called_once()
    assert_coverage(raw, tokens)


def test_split_shift_and_correction():
    image = paper()
    image.setDevicePixelRatio(2)
    chars = tuple((ch, 22 + i * 20, 38 + i * 20) for i, ch in enumerate("甲甲甲甲"))
    raw = (item("repeat", 10, 5, 40, 10, " 甲甲  甲甲 ", chars=chars),
           item("blank", 5, 5, 50, 10, "  "))
    tokens, (table,) = analysis.analyze(image, raw, regions=[QRect(20, 10, 80, 20)])
    assert tokens[0].box == Rect(20, 10, 100, 30)
    token, = table.tokens
    assert token.source == tokens[0].source
    left, right = split_at_columns(token, GridSpec((0, 20), (0, 40, 80)))
    assert [(p.source.start, p.source.end) for p in (left, right)] == [(1, 3), (5, 7)]
    parts = split_at_columns(right, GridSpec((0, 20), (0, 60, 80)))
    assert_coverage(raw, [left, *parts])
    correction = CellCorrection(Rect(40, 0, 60, 20), "", CORRECTED)
    rest, = unreplaced_tokens((right,), (correction,))
    assert rest.source == parts[1].source
    assert_coverage(raw, [left, parts[0], rest])


def test_review_revision_after_interruption():
    image = paper(100, 40)
    raw = (item("p", 0, 0, 1, 1, "甲乙丙丁", polygon=((10, 5), (90, 5), (90, 25), (10, 25))),)
    tokens, (auto,) = analysis.analyze(image, raw)
    assert tokens[0].box == Rect(10, 5, 90, 25)
    review = TableReview(auto.tokens, auto.suggestion.selected.grid)
    before = review.document
    review.set_grid(GridSpec((0, 40), (0, 50, 100)), final=False)
    review.edit(0, 0, "已改")
    edited = review.document
    assert edited.rows == (("已改", "丙丁"),)
    assert edited.source == "fallback"
    assert_coverage(raw, evidence(edited))
    _, (manual,) = analysis.analyze(image, tokens=tokens, regions=[QRect(5, 0, 95, 40)])
    review.replace_source(manual.tokens, manual.suggestion.selected.grid, (5, 0))
    assert review.document.source == "manual"
    review.undo()
    assert review.document is edited
    review.undo()
    assert review.document.rows == (("甲乙", "丙丁"),)
    review.undo()
    assert review.document is before
    review.redo()
    assert review.document.source == "fallback"
    assert_coverage(raw, evidence(review.document))


def test_wide_glyph_across_cut():
    # 甲字右沿过线，原分格把其后的空格划去右侧，乙仍在左侧。再次拆分不能把乙指向空格。
    chars = (("甲", 0, 60), ("乙", 40, 48), ("丙", 70, 80))
    raw = (item("wide", 0, 0, 100, 20, "甲 乙丙", chars=chars),)
    token, = analysis.tokens_from_results(raw, paper())
    left, right = split_at_columns(token, GridSpec((0, 20), (0, 50, 100)))
    assert (left.text, right.text) == ("甲乙", "丙")
    assert left.source.indices == (0, 2)
    assert_coverage(raw, [left, right])
    parts = split_at_columns(left, GridSpec((0, 20), (0, 36, 100)))
    assert_coverage(raw, [*parts, right])


def test_late_callbacks_after_page_replacement(qapp, monkeypatch):
    monkeypatch.setattr(controller, "_service", Mock())
    dialog = TableDialog(paper())
    controller._connect_workbench(dialog)
    controller._submit_next(dialog)
    try:
        old = controller._active[dialog]
        stale = (item("old", 20, 10, 100, 20),)
        controller._Service._recognized(None, old, stale)
        dialog.transform_page(90)
        new = controller._active[dialog]
        assert old.cancelled and new.image.size() == old.image.size().transposed()
        assert new.tokens is new.results is None
        current = (item("new", 20, 10, 100, 20),)
        controller._Service._recognized(None, new, current)
        controller._Service._recognized(None, old, stale)
        controller._Service._finished(None, old, analysis.analyze(old.image, stale), "")
        assert dialog.pages[0].results == current and dialog.page_request(0) == (None, None)
        assert controller._active[dialog] is new
        controller._Service._finished(None, new, analysis.analyze(new.image, current), "")
        assert_coverage(current, evidence(dialog._review.document))
    finally:
        dialog.close()
