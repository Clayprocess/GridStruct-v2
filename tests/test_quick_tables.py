"""表格工作台实际入口，固定文字框将路由判断和 OCR 波动隔离。"""

from dataclasses import replace
import os
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import pytest
from PySide6.QtGui import QColor, QFontDatabase, QPainter

from styles import tokens as T
from table.analysis import analyze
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


@pytest.mark.parametrize("kind", ["red", "blue", "tilt+8", "tilt-8", "highlight", "metadata", "booktabs"])
def test_font_sources_preserve_cells(qapp, kind):
    from PySide6.QtCore import QRect

    from ocr import OCRResult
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
