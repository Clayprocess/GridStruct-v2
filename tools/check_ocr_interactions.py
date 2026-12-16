"""真实 Qt 窗口拖动、原文停留查词、淡入与立即复制。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from check_ocr_capture_card import (
    QApplication, QColor, QPainter, QPixmap, QPoint, Qt, QTest, apply_theme, flush, open_window, sample, T,
)
from PySide6.QtCore import QPointF, QPropertyAnimation
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QLabel, QWidget
from ui import AppButton, TranslationPreview
import translation


def check_fade(app, enabled):
    with patch("ui.motion.motion_enabled", return_value=enabled):
        window, document = open_window(app, sample())
        editor = window._toolbar.ocr_editor
        try:
            effect = editor.viewport().graphicsEffect()
            if enabled:
                assert effect and effect.findChild(QPropertyAnimation).duration() == 150
            else:
                assert effect is None
            editor.selectAll()
            QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier)
            assert app.clipboard().text() == document.text()
            QTest.qWait(220)
            assert editor.viewport().graphicsEffect() is None
        finally:
            window.close()
            flush(app)


def move_mouse(widget, point):
    window = widget.window()
    QTest.mouseMove(window.windowHandle(), widget.mapTo(window, point))


def drag(card, start, delta):
    end = card.mapToGlobal(start + delta)
    move_mouse(card, start)
    QTest.mousePress(card.window().windowHandle(), Qt.LeftButton, pos=card.mapTo(card.window(), start))
    move_mouse(card, start + delta)
    QTest.mouseRelease(card.window().windowHandle(), Qt.LeftButton, pos=card.window().mapFromGlobal(end))
    flush(QApplication.instance())


def check_resize(app, bar):
    card = bar._ocr_feedback
    bar.set_manual_position(QPoint(20, 30))
    bar.set_position_near(bar._near)
    flush(app)
    width, height = card.width(), card.height()
    for x, y, cursor in (
        (0, 1, Qt.SizeHorCursor), (2, 1, Qt.SizeHorCursor),
        (1, 0, Qt.SizeVerCursor), (1, 2, Qt.SizeVerCursor),
        (0, 0, Qt.SizeFDiagCursor), (2, 2, Qt.SizeFDiagCursor),
        (0, 2, Qt.SizeBDiagCursor), (2, 0, Qt.SizeBDiagCursor),
    ):
        move_mouse(card, QPoint(1 + x * ((width - 3) // 2), 1 + y * ((height - 3) // 2)))
        assert card.cursor().shape() == cursor, (x, y, card.cursor().shape())
    drag(card, QPoint(width - 1, height // 2), QPoint(30, 0))
    assert card.width() == width + 30, (card.size(), width)
    drag(card, card.rect().bottomRight(), QPoint(20, 50))
    assert card.width() == width + 50 and card.height() == height + 50, card.size()
    corner = card.mapToGlobal(card.rect().bottomRight())
    drag(card, QPoint(1, 1), QPoint(-10, -10))
    assert card.mapToGlobal(card.rect().bottomRight()) == corner
    assert card.width() == width + 60 and card.height() == height + 60, (width, height, card.size(), bar.geometry())
    drag(card, card.rect().bottomRight(), QPoint(-900, -900))
    assert card.width() >= width and bar.ocr_editor.height() >= bar._ocr_minimum
    assert bar.screen().availableGeometry().contains(bar.geometry())


def check_hover(app, bar):
    editor = bar.ocr_editor
    editor.setPlainText("location, account’s balance 中文 xxzzxyy" + "\nLocation" * 10)
    bar.activateWindow()
    flush(app)
    editor.setFocus()
    view = editor.viewport()
    cursor = editor.textCursor()
    cursor.setPosition(3)
    point = editor.cursorRect(cursor).center()

    def hover():
        move_mouse(view, point + QPoint(2, 0))
        move_mouse(view, point)
        QTest.qWait(410)
        popup = editor.findChild(QWidget, "OCRWordPopup")
        assert popup and popup.isVisible()
        assert "location" in [label.text() for label in popup.findChildren(QLabel)]
        return popup

    move_mouse(view, point)
    QTest.qWait(270)
    popup = editor.findChild(QWidget, "OCRWordPopup")
    assert not popup or not popup.isVisible()
    popup = hover()
    copy = popup.findChild(AppButton)
    move_mouse(copy, copy.rect().center())
    QTest.qWait(380)
    assert popup.isVisible() and popup.windowFlags() & Qt.WindowDoesNotAcceptFocus
    QTest.mouseClick(copy, Qt.LeftButton)
    assert "位置" in app.clipboard().text()
    QTest.mousePress(bar.windowHandle(), Qt.LeftButton, pos=view.mapTo(bar, point))
    assert not popup.isVisible()
    move_mouse(view, point + QPoint(24, 0))
    QTest.mouseRelease(bar.windowHandle(), Qt.LeftButton, pos=view.mapTo(bar, point + QPoint(24, 0)))
    assert editor.textCursor().hasSelection()
    hover()
    move_mouse(view, view.rect().bottomRight() - QPoint(10, 10))
    QTest.qWait(350)
    assert not popup.isVisible()
    hover()
    QTest.keyClick(editor, Qt.Key_Escape)
    assert not popup.isVisible() and bar.isVisible()
    hover()
    editor.verticalScrollBar().setValue(10)
    assert not popup.isVisible()
    editor.verticalScrollBar().setValue(0)
    cursor.setPosition(14)
    move_mouse(view, editor.cursorRect(cursor).center())
    QTest.qWait(410)
    assert popup.isVisible() and "account" in [label.text() for label in popup.findChildren(QLabel)]
    QTest.keyClick(editor, Qt.Key_Right)
    assert not popup.isVisible()
    # 插入点在相邻字符的边界，分数字宽取整可能命中前一个单词。
    for text in (" 中文", "中文", "xxzzxyy"):
        position = editor.toPlainText().index(text)
        cursor.setPosition(position)
        left = editor.cursorRect(cursor).center()
        cursor.setPosition(position + 1)
        middle = (left + editor.cursorRect(cursor).center()) / 2
        hit = editor.document().documentLayout().hitTest(QPointF(middle), Qt.ExactHit)
        assert hit == position, (text, middle, hit)
        move_mouse(view, middle)
        QTest.qWait(410)
        assert not popup.isVisible(), (text, popup.word.text())
    hover()
    bar._collapse.click()
    assert not popup.isVisible()


def check_translation(app, bar, mode):
    editor = bar.ocr_editor
    editor.setPlainText("Please confirm the location, invoice date and account balance.\n"
                        "The payment is due within 30 days of receipt.")
    with patch("translation.is_installed", return_value=True), patch.object(
            translation.TranslationClient, "translate", return_value="请确认地点、发票日期和账户余额。收到后请在 30 天内付款。"):
        bar._translate.click()
        panel = bar.findChild(TranslationPreview)
        for _ in range(150):
            QTest.qWait(20)
            if panel.task is None:
                break
        assert panel.task is None
    assert "地点" in panel.output.toPlainText()
    card = bar._ocr_feedback
    source, target = editor.height(), panel.output.height()
    drag(card, card.rect().bottomRight(), QPoint(110, 140))
    assert editor.height() > source and panel.output.height() > target
    assert bar.screen().availableGeometry().contains(bar.geometry())
    cursor = editor.textCursor()
    cursor.setPosition(22)
    move_mouse(editor.viewport(), editor.cursorRect(cursor).center())
    QTest.qWait(420)
    popup = editor.findChild(QWidget, "OCRWordPopup")
    assert popup.isVisible()
    area = bar.geometry().united(popup.geometry())
    ratio = bar.devicePixelRatioF()
    canvas = QPixmap(area.size() * ratio)
    canvas.setDevicePixelRatio(ratio)
    canvas.fill(QColor(T.GEMINI[mode]["sidebar"]))
    with QPainter(canvas) as painter:
        for widget in (bar, popup):
            painter.drawPixmap(widget.pos() - area.topLeft(), widget.grab())
    folder = Path(__file__).resolve().parents[1] / ".scratch" / "ocr-interactions"
    folder.mkdir(parents=True, exist_ok=True)
    assert canvas.save(str(folder / f"{mode}-{round(ratio * 100)}.png"))
    QTest.keyClick(editor, Qt.Key_Escape)
    assert not popup.isVisible() and panel.isVisible()
    cursor.setPosition(24)
    move_mouse(editor.viewport(), editor.cursorRect(cursor).center())
    QTest.qWait(410)
    assert popup.isVisible()
    bar.close()
    assert not popup.isVisible()


def main():
    app = QApplication([])
    if os.name == "nt" and app.platformName() == "offscreen":
        for filename in ("arial.ttf", "msyh.ttc"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            apply_theme(app, "light")
            check_fade(app, True)
            check_fade(app, False)
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                app.setProperty("theme_mode", mode)
                window, _ = open_window(app, sample(), mode=mode)
                bar = window._toolbar
                check_resize(app, bar)
                check_hover(app, bar)
                bar.expand_ocr()
                check_translation(app, bar, mode)
                window.close()
                flush(app)
        finally:
            app.aboutToQuit.emit()
    print("PASS: resize, hover dictionary, fade and immediate copy")


if __name__ == "__main__":
    main()
