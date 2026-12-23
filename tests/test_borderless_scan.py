"""全部为合成的文字框和几何图形。"""

import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from ocr import OCRDocument, OCREngine, OCRResult
from table import analysis, controller
from table.review import build_document


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels, **_kw: None)


def paper():
    return np.full((660, 560, 3), 255, np.uint8)


def run(pixels, raw=None, **kwargs):
    h, w = pixels.shape[:2]
    image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_BGR888)
    return analysis.analyze(image, raw, **kwargs)


def word(x, y, value, width=35):
    return OCRResult(QRect(x, y, width, 14), value, .99)


def rows(y, count, cols):
    return [word(40 + 85*c, y + 24*r, f"R{r}C{c}") for r in range(count) for c in range(cols)]


def values(table):
    return build_document(table.tokens, table.suggestion.selected.grid).rows


def test_wrap_ten_lines():
    raw = [word(160, 10, "合成标题", 220)]
    expected = []
    for i in range(3):
        y = 45 + 180*i
        parts = [f"{i}{j:02d}" for j in range(10)]
        raw.append(word(35, y, str(i), 12))
        raw.extend(word(95, y + 17*j, v) for j, v in enumerate(parts))
        raw.extend(word(170, y + 17*j, "甲乙丙", 42) for j in range(6))
        raw.extend([word(240, y, "2042-"), word(240, y+17, "01-05"),
                    word(310, y, "321."), word(310, y+17, "07")])
        expected.append((str(i), "".join(parts), "甲乙丙"*6, "2042-01-05", "321.07"))
    raw.append(word(35, 590, "跨栏段落", 460))
    tokens, (table,) = run(paper(), raw)
    assert values(table) == tuple(expected)
    assert analysis.unassigned_sources(tokens, [table]) == ((tokens[0], tokens[-1]), ())


def test_three_tables_separated_by_dots():
    pixels = paper()
    pixels[83, 25:520:5] = 0
    pixels[165, 25:520:5] = 0
    raw = rows(20, 3, 4) + rows(102, 3, 6) + rows(184, 3, 3)
    _, tables = run(pixels, raw)
    assert [(len(values(t)), len(values(t)[0])) for t in tables] == [(3, 4), (3, 6), (3, 3)]
    assert all(t.source == "borderless" for t in tables)


@pytest.mark.parametrize("line", [True, False])
def test_separate_sections_and_footnotes(line):
    pixels = paper()
    if line:
        pixels[102, 30:520] = 0
    raw = [word(220, 5, "图标")] + rows(35, 3, 3)
    raw += [word(30, 115, "段落标题", 160)] + rows(160, 2, 5)
    raw += [word(30, 210, "附注"), word(30, 227, "合成说明", 470)]
    tokens, tables = run(pixels, raw)
    assert [len(values(t)[0]) for t in tables] == [3, 5]
    outside, shared = analysis.unassigned_sources(tokens, tables)
    assert not shared
    assert [t.text for t in outside] == ["图标", "段落标题", "附注", "合成说明"]


@pytest.mark.parametrize("ruled", [False, True])
def test_single_line_records(ruled):
    pixels = paper()
    if ruled:
        pixels[15:136:24, 25:366] = 0
        pixels[15:136, 25:366:85] = 0
    _, (table,) = run(pixels, rows(20, 5, 4))
    assert table.source == ("ruled" if ruled else "borderless")
    assert values(table) == tuple(tuple(f"R{r}C{c}" for c in range(4)) for r in range(5))


def narrow_sample():
    pixels = paper()
    raw = []
    for y in (30, 144):
        for x in (35, 110, 165, 220):
            pixels[y:y+12, x:x+30] = 0
            raw.append(word(x, y, "甲"))
        for j in range(1, 6):
            pixels[y+j*17:y+j*17+12, 110:140] = 0
            pixels[y+j*17:y+j*17+12, 165:195] = 0
            raw.append(word(110, y+j*17, "乙"))
    return pixels, raw


@pytest.mark.parametrize("score", [.99, .4])
def test_recover_narrow_column_once(monkeypatch, score):
    pixels, raw = narrow_sample()
    calls = []

    def recognize(self, crops, **_kw):
        calls.append(len(crops))
        return [("甲乙丙", score)] * len(crops)

    monkeypatch.setattr(OCREngine, "recognize_image", lambda *args, **kwargs: raw)
    monkeypatch.setattr(OCREngine, "recognize_lines", recognize)
    delivered = []
    tokens, (table,) = run(pixels, on_results=delivered.append)
    assert [row[2] for row in values(table)] == ["甲乙丙"*6 if score > .9 else "甲"]*2
    assert {t.source.item_id for t in tokens} == {r.item_id for r in delivered[0]}
    _, (reused,) = run(pixels, delivered[0])
    assert values(reused) == values(table)
    assert calls == [6, 6]


@pytest.mark.parametrize("draft", [None, "before", "during"])
def test_quick_capture_to_workbench(qapp, monkeypatch, draft):
    from unittest.mock import Mock

    pixels, raw = narrow_sample()
    image = QImage(pixels.data, 560, 660, pixels.strides[0], QImage.Format_BGR888).copy()
    document = OCRDocument(raw, image)
    if draft == "before":
        document.set_draft("人工草稿")
    monkeypatch.setattr(OCREngine, "recognize_image", Mock(side_effect=AssertionError("重复整页 OCR")))
    recognize = Mock(side_effect=lambda crops, **kw: [("甲乙丙", .99)] * len(crops))
    monkeypatch.setattr(OCREngine, "recognize_lines", recognize)
    queue = []
    service = Mock()
    service.requested.emit.side_effect = queue.append
    monkeypatch.setattr(controller, "_service", service)
    worker = controller._Worker()
    worker.recognized.connect(lambda *args: controller._Service._recognized(None, *args))
    worker.finished.connect(lambda *args: controller._Service._finished(None, *args))
    dialog = controller.open_table(image, text_document=document)
    try:
        if draft == "during":
            dialog.text_pane._text.setPlainText("人工草稿")
        worker.run(queue.pop())
        if queue:
            worker.run(queue.pop())
        assert not queue and dialog._state.analyzed and not dialog._state.error
        assert not OCREngine.recognize_image.called
        assert recognize.call_count == (0 if draft == "before" else 2)
        pane = dialog.text_pane
        if draft:
            assert pane._document is document and document.draft == "人工草稿"
            assert dialog.pages[0].results == document.raw_results
        else:
            pane._activate(0)
            assert dialog._review.document.rows[0][2] == "甲乙丙" * 6
            dialog.set_mode("text")
        ids = {r.item_id for r in dialog.pages[0].results}
        assert ids == {t.source.item_id for t in dialog._state.tokens}
        assert ids == {r.item_id for r in dialog.text_pane._document.raw_results}
        assert not queue and document.raw_results == tuple(raw)
    finally:
        dialog.close()


def test_aligned_starts_without_serial_and_sparse_single_line():
    raw = []
    for y in (40, 110):
        raw.extend(word(x, y, "整行", 42) for x in (20, 100, 180, 260, 340))
        raw.extend(word(x, y+17, "续写", 42) for x in (20, 100, 180))
        raw.append(word(100, y+34, "末尾", 42))
    raw.extend(word(x, 180, "独立", 42) for x in (20, 100, 340))
    _, (table,) = run(paper(), raw)
    assert values(table) == (
        ("整行续写", "整行续写末尾", "整行续写", "整行", "整行"),
        ("整行续写", "整行续写末尾", "整行续写", "整行", "整行"),
        ("独立", "独立", "", "", "独立"),
    )


def test_mark_over_first_row(monkeypatch):
    pixels = paper()
    raw = [OCRResult(QRect(25, 24, 107, 26), "干扰文字", .65),
           word(180, 30, "甲"), word(260, 30, "乙")]
    for y in (30, 70, 110):
        for x in (25, 98, 180, 260):
            pixels[y:y+12, x:x+30] = 0
            if y > 30:
                raw.append(word(x, y, "丙"))
    pixels[30:33, 35:105] = 0
    monkeypatch.setattr(OCREngine, "recognize_image", lambda *args, **kwargs: raw)
    monkeypatch.setattr(OCREngine, "recognize_lines", lambda self, crops, **_kw: [("1", .99), ("007", .99)])
    _, (table,) = run(pixels)
    assert values(table)[0] == ("1", "007", "甲", "乙")


@pytest.mark.parametrize("pitch", [18, 24])
def test_uniform_rows_with_blank_middle_cell(pitch):
    raw = [word(40 + 85*c, 20 + pitch*r, f"R{r}C{c}")
           for r in range(5) for c in range(3) if (r, c) != (2, 1)]
    _, (table,) = run(paper(), raw)
    assert values(table) == tuple(
        tuple("" if (r, c) == (2, 1) else f"R{r}C{c}" for c in range(3)) for r in range(5)
    )


def test_sparse_header_in_unruled_table(qapp, request):
    import os
    from pathlib import Path
    import sys

    from PySide6.QtGui import QFontDatabase
    from tools.check_table import synthetic

    # 与 check_table 的真实 OCR 验收一致，Windows 离屏插件不会自动枚举字体。
    if sys.platform == "win32":
        for name in ("arial.ttf", "msyh.ttc"):
            font = QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / name))
            request.addfinalizer(lambda font=font: QFontDatabase.removeApplicationFont(font))

    tokens, (table,) = analysis.analyze(synthetic(False, True))
    grid = table.suggestion.selected.grid
    assert (grid.row_count, grid.column_count) == (5, 4)
    assert analysis.unassigned_sources(tokens, [table]) == ((), ())
    assert sum(bool(text) for text in values(table)[0]) == 2


def test_tight_two_column_continuation():
    raw = rows(20, 5, 3)
    raw.extend([word(40, 80, "甲"), word(210, 80, "乙")])
    _, (table,) = run(paper(), raw)
    assert len(values(table)) == 5
    assert values(table)[2] == ("R2C0甲", "R2C1", "R2C2乙")


@pytest.mark.parametrize("bar", [False, True])
def test_two_box_letterhead_outside_table(bar):
    pixels = paper()
    if bar:
        pixels[38, 30:410] = 0
    raw = [word(40 if bar else 110, 20, "抬头"), word(210, 20, "图标")]
    raw += rows(44, 5, 4)
    tokens, (table,) = run(pixels, raw)
    assert len(values(table)) == 5
    assert analysis.unassigned_sources(tokens, [table]) == (tokens[:2], ())
