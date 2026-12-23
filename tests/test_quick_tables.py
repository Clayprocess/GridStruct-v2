"""表格工作台实际入口，固定文字框将路由判断和 OCR 波动隔离。"""

from dataclasses import replace
import os
from pathlib import Path
import sys
from threading import Event
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter, QTransform

from ocr import OCRResult
from styles import tokens as T
from table import capture_layout, grid
from table.analysis import analyze
from table.model import GridSpec
from table.review import build_document
from tools.benchmark_font_tables import render


@pytest.fixture(scope="module", autouse=True)
def font(qapp):
    if sys.platform != "win32":
        yield
        return
    # Windows 离屏插件不自动枚举系统字体。
    fid = QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / "msyh.ttc"))
    yield
    QFontDatabase.removeApplicationFont(fid)


@pytest.mark.parametrize("kind", ["ruled", "plain"])
def test_regular_table_needs_no_structure_session(qapp, kind):
    image, results, rows = render(kind)
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_not_called()
    with patch("table.analysis.SlanetPlus", side_effect=AssertionError("规整表不应加载模型")):
        analyze(image, results)
    assert build_document(table.tokens, table.suggestion.selected.grid).rows == rows


@pytest.mark.parametrize("kind", ["merged", "booktabs", "broken", "header", "uncertain"])
def test_ambiguous_tables_require_structure(qapp, kind):
    image, results, _ = render({"broken": "ruled", "header": "plain",
                                "uncertain": "plain"}.get(kind, kind))
    if kind == "broken":
        # 断口只占整列的 5%，总覆盖率仍高于旧的 93%。
        with QPainter(image) as painter:
            painter.fillRect(227, 133, 6, 14, QColor(T.PAPER_BACKGROUND))
    elif kind == "header":
        results.pop(1)
    elif kind == "uncertain":
        results[4] = replace(results[4], score=.4)
    model = Mock()
    model.suggest_grid.return_value = None
    analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_called_once()


@pytest.mark.parametrize("kind", ["plain", "booktabs"])
def test_capture_missing_cell_matches_workbench(qapp, kind):
    image, results, rows = render(kind)
    with QPainter(image) as painter:
        painter.fillRect(results.pop(7).box.adjusted(-2, -2, 2, 2), QColor(T.PAPER_BACKGROUND))
    # 模型给出不同的列线且分数更高。只有三线表允许它反超对齐列。
    model = Mock()
    model.suggest_grid.return_value = GridSpec((0, 44, 98, 152, 206, 250), (0, 150, 350, 470))
    _, (table,) = analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_called_once()
    selected = table.suggestion.selected
    candidates = {c.strategy: c for c in (selected, *table.suggestion.alternatives)}
    assert candidates[grid.STRUCTURE].score > candidates[grid.BORDERLESS].score
    assert selected.strategy == (grid.BORDERLESS if kind == "plain" else grid.STRUCTURE)
    reference = build_document(table.tokens, selected.grid)

    model.reset_mock()
    with patch("table.analysis.SlanetPlus", return_value=model):
        (block,) = capture_layout(image, results, Event()).tables
    assert model.suggest_grid.call_count == (0 if kind == "plain" else 1)
    assert block.document.grid == reference.grid
    assert block.document.rows == reference.rows == (*rows[:2], ("2036", "", "357.80"), *rows[3:])


@pytest.mark.parametrize("kind", ["red", "blue", "tilt+8", "tilt-8", "highlight", "metadata", "booktabs"])
def test_font_sources_preserve_cells(qapp, kind):
    from table.continuation import AmountMeta, PageContext, extract_amount_meta
    from table.deskew import detect_skew, straighten
    from table.model import Rect
    from table.stamps import remove_stamps

    image, results, rows = render(kind)
    if kind in ("red", "blue"):
        cleaned = remove_stamps(image)
        assert image != cleaned
        image = cleaned
    elif kind.startswith("tilt"):
        angle = detect_skew(image)
        assert abs(angle + float(kind[4:])) < .5
        image = straighten(image, angle)
        dx, dy = (image.width() - 660) // 2, (image.height() - 370) // 2
        results = [replace(r, box=r.box.translated(dx, dy)) for r in results]
    elif kind == "metadata":
        results.append(OCRResult(QRect(30, 12, 310, 28), "币种：人民币单位：万元", .99))
    model = Mock()
    model.suggest_grid.return_value = None
    tokens, (table,) = analyze(image, results, structure_recognizer=model)
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert doc.rows == rows
    if kind == "metadata":
        rect = table.rect
        context = PageContext(doc, tokens, Rect(rect.left(), rect.top(), rect.right(), rect.bottom()),
                              image.height())
        assert extract_amount_meta(context) == AmountMeta("CNY", "万元")


def test_short_divider_in_only_one_row_needs_structure(qapp):
    image, results, _ = render("ruled")
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.drawLine(180, 65, 180, 119)
    model = Mock()
    model.suggest_grid.return_value = None
    analyze(image, results, structure_recognizer=model)
    assert model.suggest_grid.call_count == 1


@pytest.mark.parametrize("pdf_text", [False, True])
def test_long_table_local_header_divider_preserves_merges(qapp, pdf_text):
    from table.model import CellMerge

    image = QImage(621, 669, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    results = []
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for y in range(10, 659, 54):
            painter.drawLine(10, y, 610, y)
        for x in range(10, 611, 200):
            painter.drawLine(x, 10, x, 658)
        for r in range(12):
            first = ((60, "12"), (160, "34")) if r == 0 else ((110, "12"),)
            for x, value in (*first, (310, "56"), (510, "78")):
                box = QRect(x - 12, 27 + 54 * r, 24, 20)
                painter.drawText(box, Qt.AlignCenter, value)
                results.append(OCRResult(box, value, .99, pdf_text=pdf_text))

    # 同样的文字框，只有画出首行的分隔线才要求模型补出下方 11 个合并格。
    merges = tuple(CellMerge(r, 0, r + 1, 2) for r in range(1, 12))
    model = Mock()
    model.suggest_grid.return_value = GridSpec(
        (0, *(2 + 54 * r for r in range(1, 12)), 654), (0, 102, 202, 402, 606), merges)
    analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_not_called()
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.drawLine(110, 10, 110, 64)
    _, (table,) = analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_called_once()
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert doc.grid.column_count == 4 and doc.grid.merges == merges
    assert doc.rows[0] == ("12", "34", "56", "78")
    assert doc.rows[1:] == (("12", "", "56", "78"),) * 11

    model.reset_mock()
    with patch("table.analysis.SlanetPlus", return_value=model):
        (block,) = capture_layout(image, results, Event()).tables
    model.suggest_grid.assert_called_once()
    assert block.document.grid == doc.grid
    assert block.document.rows == doc.rows


@pytest.mark.parametrize("angle", [0, 90])
def test_divider_shorter_than_morphology_kernel(qapp, angle):
    # 30 个行带使单行线段短于整图 4% 的形态学核，转置后同样不能丢局部横线。
    image = QImage(621, 1641, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for y in range(10, 1631, 54):
            painter.drawLine(10, y, 610, y)
        for x in range(10, 611, 200):
            painter.drawLine(x, 10, x, 1630)
    model = Mock()
    model.suggest_grid.return_value = None
    results = [OCRResult(QRect(25, 25, 20, 18), "12", .99)]
    transform = QTransform().rotate(angle)
    analyze(image.transformed(transform), results, structure_recognizer=model)
    model.suggest_grid.assert_not_called()
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.drawLine(110, 550, 110, 604)
    analyze(image.transformed(transform), results, structure_recognizer=model)
    model.suggest_grid.assert_called_once()
