"""截图识别卡片：按全文或选区汇总，点按只复制合计并留在原处。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from annotate.toolbar import FloatPanel
from number_summary import Summary, summarize_text
from ocr import OCRDocument, OCRResult, OCRState
from styles import apply_theme, tokens as T
from tools.check_ocr_capture_card import flush


@pytest.mark.parametrize(("text", "expected"), [
    ("金额：￥ 1,234.50\n$-2\t−.50  +£ 4  (€ 6)", Summary(5, "1,230.00", "246.00")),
    ("阶段 3 (2027) 分组 5 (1900) (2099)", Summary(2, "8", "4")),
    ("(1,234.56) ($500) (500.00)", Summary(3, "-2,234.56", "-744.85")),
    ("(2,027) ($2027) (2027.00)", Summary(3, "-6,081.00", "-2,027.00")),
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
    bar = editor._footer
    return " ".join(w.text() for w in (bar.count, bar.total, bar.average) if w.isVisible())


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
    button = editor._footer.total
    # 智能分段恰好把这三行拼接，不能当成单个金额或错误的小数。
    assert editor.toPlainText() == "1,200.0034.5010"
    assert button.isVisible() and displayed(editor) == "计数 3 · 求和 1,244.50 · 均值 414.83"
    cursor = editor.textCursor()
    cursor.setPosition(8, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert not button.isVisible() and editor.status.isVisible()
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
    button = editor._footer.total
    for text in ("金额 99", "普通文字", ""):
        editor.setPlainText(text)
        assert editor._footer.isHidden() and editor.status.isVisible()
    editor.insertPlainText("10\n-10")
    assert button.isVisible() and displayed(editor) == "计数 2 · 求和 0 · 均值 0"
    editor.setPlainText("10% 20")
    assert displayed(editor) == "计数 2"
    panel.set_ocr_document(None, False)
    assert not button.isVisible() and editor.viewportMargins().bottom() == 0


def test_plain_card_status(qapp, panel):
    panel.set_ocr_document(column("请核对金额", "附件已收齐"), True)
    panel.set_ocr_status("已识别 2 处文字", True, OCRState.COMPLETED)
    panel.set_position_near(panel._near)
    flush(qapp)
    editor = panel.ocr_editor
    assert not panel._ocr_notes.isVisible() and not panel._ocr_status.isVisible()
    assert editor.status.text() == "已识别 2 处文字" and editor.status.isVisible()
    assert editor.status.x() == 0 and editor.status.geometry().bottom() == editor.rect().bottom()
    assert editor.status.y() > editor.viewport().geometry().bottom()
    assert editor._footer.isHidden()


@pytest.mark.parametrize("layout", ["paragraph", "single"])
def test_joined_amount_edit_and_undo(qapp, panel, layout):
    doc = column("10", "20", "30")
    panel.set_ocr_document(doc, True)
    doc.set_layout(layout)
    editor = panel.ocr_editor
    assert editor.toPlainText() == "102030"
    assert displayed(editor) == "计数 3 · 求和 60 · 均值 20"

    def select(start, end):
        cursor = editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        editor.setTextCursor(cursor)

    select(0, 1)
    QTest.keyClicks(editor, "2")
    assert displayed(editor) == "计数 3 · 求和 70 · 均值 23.33"
    with patch("ocr.card.show_toast"):
        QTest.mouseClick(editor._footer.total, Qt.LeftButton)
        assert qapp.clipboard().text() == "70"

    # 两侧都失去原图定位后，边界仍须跟着增删移动。跨界替换才会合并。
    select(2, 4)
    QTest.keyClicks(editor, "123")
    assert displayed(editor) == "计数 3 · 求和 173 · 均值 57.67"
    select(1, 4)
    QTest.keyClicks(editor, "8")
    assert displayed(editor) == "计数 2 · 求和 313 · 均值 156.5"
    editor.undo()
    assert displayed(editor) == "计数 3 · 求和 173 · 均值 57.67"
    editor.undo()
    assert displayed(editor) == "计数 3 · 求和 70 · 均值 23.33"
    editor.undo()
    assert displayed(editor) == "计数 3 · 求和 60 · 均值 20"
    editor.redo()
    assert displayed(editor) == "计数 3 · 求和 70 · 均值 23.33"


@pytest.mark.parametrize("layout", ["paragraph", "single"])
def test_paste_over_joined_amount(qapp, panel, layout):
    doc = column("10", "20", "30")
    panel.set_ocr_document(doc, True)
    doc.set_layout(layout)
    editor = panel.ocr_editor
    cursor = editor.textCursor()
    cursor.setPosition(2)
    cursor.setPosition(4, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert cursor.selectedText() == "20"

    # 粘贴内容与原值有相同后缀，但选区左端仍是第二笔金额的起点。
    qapp.clipboard().setText("120")
    QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier)
    assert editor.toPlainText() == "1012030"
    expected = "计数 3 · 求和 160 · 均值 53.33"
    assert displayed(editor) == expected
    editor.undo()
    assert editor.toPlainText() == "102030"
    assert displayed(editor) == "计数 3 · 求和 60 · 均值 20"
    editor.redo()
    assert displayed(editor) == expected
    with patch("ocr.card.show_toast") as toast:
        QTest.mouseClick(editor._footer.total, Qt.LeftButton)
        assert qapp.clipboard().text() == "160"
        toast.assert_called_once_with("已复制求和：160")


def test_card_width(qapp, panel):
    editor = panel.ocr_editor
    editor.setPlainText("123,456,789,012,345.01\n123,456,789,012,345.01")
    footer = editor._footer
    button = footer.total
    widgets = (editor.status, footer.count, button, footer.average)
    for widget in widgets:
        assert widget.font().pixelSize() == T.OCR_NOTE_SIZE < editor.font().pixelSize()
    # Windows 离屏字体可能更宽，按实测文字和按钮尺寸给宽卡留出一整行。
    wide = max(900, sum(widget.sizeHint().width() for widget in widgets) + 120)
    panel.set_manual_position(QPoint(10, 20))
    panel._ocr_size = QSize(wide - 40, panel._ocr_feedback.height())
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
        for width in (wide, 360, wide):
            screen_at.return_value.availableGeometry.return_value = QRect(0, 0, width, 800)
            panel.set_position_near(panel._near)
            flush(qapp)
            assert button.isVisible() and editor.rect().contains(editor._footer.geometry())
            assert not editor.viewport().geometry().intersects(editor._footer.geometry())
            assert editor.status.geometry().right() < footer.x()
            assert button.text() == "求和 246,913,578,024,690.02"
            assert footer.average.text().endswith("均值 123,456,789,012,345.01")
            assert (footer.average.y() >= button.height()) == (width == 360)
            assert footer.horizontalScrollBar().isVisible() == (footer.widget().width() > footer.viewport().width())
            for widget in (button, panel._copy_full, panel._translate, panel._collapse, panel._open_workbench):
                visible = widget.visibleRegion().boundingRect()
                assert not visible.isEmpty()
                assert panel.childAt(widget.mapTo(panel, visible.center())) is widget


def test_scroll_long_total(qapp, panel):
    editor = panel.ocr_editor
    editor.setPlainText("1" + "0" * 90 + "\n1")
    flush(qapp)
    scroll = editor._footer.horizontalScrollBar()
    assert scroll.isVisible() and scroll.maximum() > 0
    scroll.setValue(scroll.maximum())
    label = editor._footer.total
    assert editor._footer.viewport().rect().contains(label.mapTo(editor._footer.viewport(), label.rect().topRight()))
    with patch("ocr.card.show_toast"):
        QTest.mouseClick(label, Qt.LeftButton, pos=QPoint(label.width() - 10, label.height() // 4))
    assert qapp.clipboard().text() == "1" + "0" * 89 + "1"
