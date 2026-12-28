"""合成大页只统计布局和窗口提交，不依赖机器耗时。"""

from collections import Counter
from time import perf_counter
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent, QPixmap, QTextCursor, QTextDocument, QTextTable
from PySide6.QtTest import QTest
from shiboken6 import isValid

from annotate import AnnotationWindow
from capture import ScreenManager
from ocr import OCRDocument, OCRResult
from styles import tokens as T
from table import PageLayout, TableBlock
from table.capture import CaptureLayout
from table.model import GridSpec, Rect, TableCell, TableDocument
from tools.check_ocr_capture_card import flush
from ui import TranslationPreview


def document(image, rich):
    if not rich:
        return OCRDocument([OCRResult(QRect(10, 10, 400, 20), "sample text " * 2000, .99)], image)
    rows, columns = 220, 8
    grid = GridSpec(tuple(range(rows + 1)), tuple(range(columns + 1)))
    cells = tuple(tuple(TableCell(f"R{r}C{c}") for c in range(columns)) for r in range(rows))
    block = TableBlock(Rect(0, 0, columns, rows), "table", (), TableDocument(grid, cells))
    page = PageLayout("page", (), (columns, rows), (block,), (), ())
    records = (OCRResult(QRect(10, 10, 80, 18), "R0C0", .99),)
    return OCRDocument(records, image, capture=CaptureLayout(records, page, ""))


@pytest.fixture
def window(qapp, light_theme, tmp_path, monkeypatch):
    monkeypatch.setattr("settings.storage.data_directory", lambda: tmp_path)
    monkeypatch.setattr("ocr.controller._get_service", Mock())
    screens = ScreenManager.instance().screens
    pixmap = QPixmap(480, 240)
    pixmap.fill(T.PAPER_BACKGROUND)
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen:
        screen.return_value.availableGeometry.return_value = QRect(-1000, -100, 1000, 480)
        screen.return_value.refreshRate.return_value = 60
        win = AnnotationWindow(pixmap, QPoint(-840, -80), toolbar_pos=QPoint(-850, 140))
        win.show()
        flush(qapp)
        yield win
        win.close()
        flush(qapp)
        # 拖动浮条后关闭窗口，录屏仍要用原来的 QScreen 查物理坐标。
        assert all(map(isValid, screens)) and screens == tuple(qapp.screens())


def count_calls(monkeypatch, bar):
    counts = Counter()
    for obj, name in [(bar, method) for method in ("set_position_near", "setGeometry", "resize", "move")] + [
            (QTextDocument, "clone"), (QTextTable, "setFormat")]:
        original = getattr(obj, name)

        def counted(*args, method=original, key=name, **kwargs):
            counts[key] += 1
            return method(*args, **kwargs)

        monkeypatch.setattr(obj, name, counted)
    return counts


@pytest.mark.parametrize("rich", [False, True])
def test_one_result_one_commit(window, rich, qapp, monkeypatch):
    window.select_tool("rect")
    bar = window._toolbar
    image = window._render()
    doc = document(image, rich)
    counts = count_calls(monkeypatch, bar)
    start = perf_counter()
    assert window._ocr.adopt_document(doc, image)
    elapsed = perf_counter() - start
    flush(qapp)
    print("result", rich, round(elapsed * 1000), counts)
    assert counts["set_position_near"] == counts["setGeometry"] == 1
    assert not counts["resize"] and not counts["move"] and not counts["clone"]
    assert counts["setFormat"] <= int(rich)
    assert QRect(-1000, -100, 1000, 480).contains(bar.geometry())
    assert bar.main_position() == QPoint(-850, 140)
    editor = bar.ocr_editor
    assert editor.verticalScrollBar().maximum() > 0
    counts.clear()
    with patch.object(editor, "_measure_body", wraps=editor._measure_body) as measure:
        bar.set_position_near(bar._near)
        measure.assert_not_called()
        assert not counts["setGeometry"] and not counts["setFormat"]
        # 两屏工作区逻辑宽度相同，移到 150% 的屏幕也必须让文字高度缓存失效。
        with patch.object(editor, "devicePixelRatioF", return_value=1.5), \
                patch("annotate.toolbar.QGuiApplication.screenAt") as screen:
            bounds = QRect(0, 0, 1000, 480)
            screen.return_value.availableGeometry.return_value = bounds
            bar.set_manual_position(QPoint(150, 240))
            bar.set_position_near(bar._near)
            measure.assert_called_once()
            assert bounds.contains(bar.geometry()) and not counts["setFormat"]
    if rich:
        counts.clear()
        with patch.object(editor, "_fit_tables") as fit:
            editor.verticalScrollBar().setValue(100)
            flush(qapp)
            fit.assert_not_called()
            assert not counts and editor._tables[0][1].isVisible()


def test_new_result_with_translation(window, qapp, monkeypatch):
    monkeypatch.setattr("translation.is_installed", lambda: False)
    bar = window._toolbar
    image = window._render()
    assert window._ocr.adopt_document(document(image, False), image)
    bar._translate.click()
    flush(qapp)
    counts = count_calls(monkeypatch, bar)
    assert window._ocr.adopt_document(document(image, True), image)
    flush(qapp)
    assert counts["set_position_near"] == counts["setGeometry"] == 1


def test_translation_drag_limits_and_horizontal_height(window, qapp, monkeypatch):
    monkeypatch.setattr("translation.is_installed", lambda: False)
    bar = window._toolbar
    image = window._render()
    assert window._ocr.adopt_document(document(image, False), image)
    bar._translate.click()
    flush(qapp)
    card = bar._ocr_feedback
    preview = card.findChild(TranslationPreview)
    assert preview.status.isVisible() and "尚未安装" in preview.status.text()

    bounds, size = bar.geometry(), card.size()
    bar.resize_ocr(QPoint(2000, 2000), (1, 1), bounds, size)
    flush(qapp)
    corner = bar.geometry().bottomRight()
    with patch.object(bar, "set_position_near", wraps=bar.set_position_near) as position:
        for i in range(100):
            bar.resize_ocr(QPoint(2000 + i, 2000 + i), (1, 1), bounds, size)

    heights = [bar.height()]
    for _ in range(6):
        start = QPoint(card.width() - 2, card.height() // 2)
        end = start - QPoint(8, 0)
        width = card.width()
        QTest.mousePress(card, Qt.LeftButton, pos=start)
        QTest.mouseMove(card, end)
        QTest.mouseRelease(card, Qt.LeftButton, pos=end)
        flush(qapp)
        assert card.width() == width - 8
        heights.append(bar.height())
    assert (corner, position.call_count, heights) == (QPoint(-1, 379), 0, [480] * 7)


def test_drag_limits_and_release(window, qapp, monkeypatch):
    bar = window._toolbar
    image = window._render()
    assert window._ocr.adopt_document(document(image, False), image)
    flush(qapp)
    editor, card = bar.ocr_editor, bar._ocr_feedback
    editor.insertPlainText("draft")
    editor.moveCursor(QTextCursor.PreviousWord, QTextCursor.KeepAnchor)
    editor.verticalScrollBar().setValue(20)
    draft = bar.ocr_document.draft
    bounds, size = bar.geometry(), card.size()
    bar.resize_ocr(QPoint(2000, 2000), (1, 1), bounds, size)
    flush(qapp)
    counts = count_calls(monkeypatch, bar)
    for i in range(100):
        bar.resize_ocr(QPoint(2000 + i, 2000 + i), (1, 1), bounds, size)
    print("drag", counts)
    assert not counts
    assert bar.geometry().bottomRight() == QPoint(-1, 379)
    assert editor.textCursor().selectedText() == "draft" and draft == bar.ocr_document.draft
    assert editor.verticalScrollBar().value() == 20
    start = card.rect().bottomRight() - QPoint(1, 1)
    width = card.width()
    QTest.mousePress(card, Qt.LeftButton, pos=start)
    # 同帧派发，不让 QTest 的平台鼠标延迟触发下一帧定时器。
    for i in range(1, 21):
        pos = start - QPoint(i, 0)
        qapp.sendEvent(card, QMouseEvent(QEvent.MouseMove, QPointF(pos), QPointF(card.mapToGlobal(pos)),
                                        Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    assert not counts["set_position_near"]
    QTest.mouseRelease(card, Qt.LeftButton, pos=start - QPoint(35, 0))
    assert card.width() == width - 35 and counts["set_position_near"] == 1
    assert card.drag is None
    bounds, size = bar.geometry(), card.size()
    bar.resize_ocr(QPoint(2000, 2000), (-1, -1), bounds, size)
    counts.clear()
    for i in range(100):
        bar.resize_ocr(QPoint(2000 + i, 2000 + i), (-1, -1), bounds, size)
    assert not counts and bar.geometry().bottomRight() == bounds.bottomRight()
