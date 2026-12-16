"""截图识别卡片：按全文或选区汇总，点按只复制合计并留在原处。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QTextCursor, QTextDocumentFragment
from PySide6.QtTest import QTest

from annotate.toolbar import FloatPanel
from number_summary import Summary, summarize_text
from ocr import OCRDocument, OCRResult, OCRState
from styles import apply_theme
from tools.check_ocr_capture_card import flush


@pytest.mark.parametrize(("text", "expected"), [
    ("金额：￥ 1,234.50\n$-2\t−.50  +£ 4  (€ 6)", Summary(5, "1,230.00", "246.00")),
    ("0.1 0.2", Summary(2, "0.3", "0.15")),
    ("12.5% 12 %", Summary(2, "24.5%", "12.25%")),
    ("12.5% 12", Summary(2)),
    ("2026-12-16 A10 0012 3元 1,23 0,123 ¥2% 9", None),
    ("营业时间 09:30 至 18:45", None),
    ("订单金额 1,280.00", None),
    ("请核对金额", None),
])
def test_text_numbers(text, expected):
    assert summarize_text(text) == expected


def column(*lines):
    return OCRDocument([OCRResult(QRect(10, 24 * i, 120, 20), line, .99) for i, line in enumerate(lines)])


def displayed(editor):
    return QTextDocumentFragment.fromHtml(editor._summary.text()).toPlainText()


@pytest.fixture
def panel(qapp, tmp_path):
    with patch("settings.storage.data_directory", return_value=tmp_path), \
            patch("ui.motion.motion_enabled", return_value=False):
        apply_theme(qapp, "light")
        bar = FloatPanel()
        bar.show()
        bar.set_ocr_document(column("1,200.00", "34.50", "10"), True)
        bar.set_ocr_status("已识别 3 处文字", True, OCRState.COMPLETED)
        bar.set_position_near(QRect(20, 20, 400, 120))
        flush(qapp)
        yield bar
        qapp.clipboard().clear()
        bar.close()
        bar.deleteLater()
        flush(qapp)


def test_column_and_selection(qapp, panel):
    editor = panel.ocr_editor
    button = editor._summary
    # 智能分段恰好把这三行拼接，不能当成单个金额或错误的小数。
    assert editor.toPlainText() == "1,200.0034.5010"
    assert button.isVisible() and displayed(editor) == "计数 3 · 求和 1,244.50 · 均值 414.83"
    cursor = editor.textCursor()
    cursor.setPosition(8, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert not button.isVisible() and editor.viewportMargins().bottom() == 0
    cursor.setPosition(13, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert displayed(editor) == "计数 2 · 求和 1,234.50 · 均值 617.25"
    with patch("ocr.card.show_toast") as toast:
        QTest.mouseClick(button, Qt.LeftButton)
        assert qapp.clipboard().text() == "1234.50"
        toast.assert_called_once_with("已复制求和：1,234.50")
    assert panel.isVisible() and editor.textCursor().selectedText() == cursor.selectedText()
    cursor.clearSelection()
    editor.setTextCursor(cursor)
    assert "求和 1,244.50" in button.text()


def test_edits_and_reset(panel):
    editor = panel.ocr_editor
    button = editor._summary
    for text in ("金额 99", "普通文字", ""):
        editor.setPlainText(text)
        assert not button.isVisible() and editor.viewportMargins().bottom() == 0
    editor.insertPlainText("10\n-10")
    assert button.isVisible() and displayed(editor) == "计数 2 · 求和 0 · 均值 0"
    editor.setPlainText("10% 20")
    assert button.text() == "计数 2"
    panel.set_ocr_document(None, False)
    assert not button.isVisible() and editor.viewportMargins().bottom() == 0


def test_card_width(qapp, panel):
    editor = panel.ocr_editor
    editor.setPlainText("123,456,789,012,345.01\n123,456,789,012,345.01")
    button = editor._summary
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
        for width in (900, 360, 900):
            screen_at.return_value.availableGeometry.return_value = QRect(0, 0, width, 800)
            panel.set_position_near(panel._near)
            flush(qapp)
            assert button.isVisible() and editor.rect().contains(editor._footer.geometry())
            assert not editor.viewport().geometry().intersects(editor._footer.geometry())
            assert displayed(editor).replace("\n", " · ") == "计数 2 · 求和 246,913,578,024,690.02 · 均值 123,456,789,012,345.01"
            assert ("<br>" in button.text()) == (width == 360)
            assert not editor._footer.horizontalScrollBar().isVisible()
            for widget in (button, panel._copy_full, panel._translate, panel._collapse, panel._open_workbench):
                assert panel.childAt(widget.mapTo(panel, widget.rect().center())) is widget


def test_scroll_long_total(qapp, panel):
    editor = panel.ocr_editor
    editor.setPlainText("1" + "0" * 90 + "\n1")
    flush(qapp)
    scroll = editor._footer.horizontalScrollBar()
    assert scroll.isVisible() and scroll.maximum() > 0
    scroll.setValue(scroll.maximum())
    label = editor._summary
    assert label.geometry().right() == editor._footer.viewport().rect().right()
    with patch("ocr.card.show_toast"):
        QTest.mouseClick(label, Qt.LeftButton, pos=QPoint(label.width() - 10, label.height() // 4))
    assert qapp.clipboard().text() == "1" + "0" * 89 + "1"
