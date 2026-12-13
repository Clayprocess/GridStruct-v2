"""在工作台原生表格上检查拖选、缩放、编辑和画布平移中断。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from styles import apply_theme
from tools.check_recognition_workbench import close, flush
from tools.check_table_clipboard import merged_dialog


def drag(viewport, start, end):
    QTest.mousePress(viewport, Qt.LeftButton, pos=start)
    QTest.mouseMove(viewport, end)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=end)


def check(app, mode):
    apply_theme(app, mode)
    rows = [[f"{r},{c}" for c in range(8)] for r in range(40)]
    dialog = merged_dialog(app, rows, ())
    dialog.resize(1600, 600)
    flush(app)
    table, space = dialog._table, dialog.space
    space.reset()
    assert abs(space.cards["source"].left() - (space.width() - space.cards["result"].right() - 1)) <= 2

    def cell(row, column):
        return table.visualItemRect(table.item(row, column)).center()

    viewport = table.viewport()
    anchor = viewport.mapTo(space, cell(2, 2))
    space.set_scale(1.25, anchor)
    assert (viewport.mapTo(space, cell(2, 2)) - anchor).manhattanLength() <= 2
    space.reset()
    drag(viewport, cell(0, 0), cell(2, 2))
    assert len(table.selectedIndexes()) == 9

    for header, expected in ((table.horizontalHeader(), 120), (table.verticalHeader(), 24)):
        def section(i):
            center = header.sectionPosition(i) + header.sectionSize(i) // 2
            return QPoint(center, 10) if header.orientation() == Qt.Horizontal else QPoint(10, center)

        drag(header.viewport(), section(1), section(3))
        assert len(table.selectedIndexes()) == expected, (mode, header.orientation(), len(table.selectedIndexes()))

    table.setCurrentCell(0, 0)
    table.editItem(table.item(0, 0))
    flush(app)
    editor = app.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("a")
    editor.moveCursor(QTextCursor.End)
    QTest.keyClick(editor, Qt.Key_Space)
    QTest.keyClicks(editor, "b")
    assert editor.toPlainText() == "a b"
    QTest.keyClick(editor, Qt.Key_Return)
    assert table.item(0, 0).text() == "a b"
    flush(app)
    space.reset()
    table.setFocus()
    QTest.keyPress(table, Qt.Key_Space)
    assert space.space_down
    start = cell(1, 1)
    drag(viewport, start, start + QPoint(70, 40))
    assert space.offset.toPoint() == QPoint(70, 40)
    QTest.keyRelease(table, Qt.Key_Space)
    assert not space.space_down and space._press is None
    QTest.mousePress(viewport, Qt.MiddleButton, pos=start)
    QTest.mouseMove(viewport, start + QPoint(2, 2))
    app.sendEvent(dialog, QEvent(QEvent.WindowDeactivate))
    assert space._press is None and not space._frame.isActive()
    QTest.mouseRelease(viewport, Qt.MiddleButton, pos=start)
    space.reset()
    flush(app)

    # 表格高于视口，指针保持在画布边缘时，选区仍应随平移扩大。
    start = cell(0, 0)
    edge = QPoint(start.x() + 40, viewport.mapFrom(space, QPoint(0, space.height() - 2)).y())
    QTest.mousePress(viewport, Qt.LeftButton, pos=start)
    QTest.mouseMove(viewport, edge)
    previous = len(table.selectedIndexes())
    for _ in range(6):
        table._drag_scroll()
    assert space.offset.y() < 0
    assert len(table.selectedIndexes()) > previous
    for _ in range(55):
        table._drag_scroll()
    assert viewport.mapTo(space, viewport.rect().bottomLeft()).y() == space.height() - 1
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=viewport.mapFromGlobal(table._pointer))
    assert not table._scroll_timer.isActive()

    dialog._preview_amounts()
    assert dialog._amount_preview
    space.set_scale(2)
    assert space.scale == 1
    dialog._cancel_amounts()
    destroyed = QSignalSpy(space.destroyed)
    close(app, dialog)
    assert destroyed.count() == 1


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            for mode in ("light", "dark"):
                check(app, mode)
    print("PASS: 原生表格居中、缩放锚点、行列拖选、边缘滚动、编辑空格、平移中断和预览锁定")
