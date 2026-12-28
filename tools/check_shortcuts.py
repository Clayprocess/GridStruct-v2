"""快捷键实际分发、控件提示和焦点隔离。只用临时配置和合成图像。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QSpinBox, QTextEdit, QToolTip

from capture import DesktopCapture, ScreenFrame, ScreenShotWindow, ScreenshotFlow
from capture.longshot_ui import LongShotBar
from capture.longshot_engine import EngineSnapshot, EngineState
from ocr import OCRDocument
from styles import apply_theme
from table import TableDialog
from tools.check_annotation_end import draw_rect, open_window, sample
from tools.check_recognition_workbench import close, flush, ready_dialog, wait
from ui import install_theme_updates

CTRL, SHIFT, ALT = Qt.ControlModifier, Qt.ShiftModifier, Qt.AltModifier
OUTPUTS = {Qt.Key_T: "table", Qt.Key_P: "pin", Qt.Key_L: "longshot", Qt.Key_O: "ocr"}


def check_text_confirm(app, frame):
    flow = ScreenshotFlow(app)
    for key, modifiers in ((Qt.Key_Return, CTRL), (Qt.Key_Enter, CTRL | Qt.KeypadModifier)):
        with patch("capture.flow.capture_virtual_desktop", return_value=DesktopCapture([frame])):
            flow.start()
        flow._win._set_selection(frame.geometry)
        assert flow._win.confirm()
        window = flow._ann
        finished = []
        window.finished.connect(finished.append)
        window.select_tool("text")
        canvas = window._canvas
        flush(app)
        QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=QPoint(24, 64))
        QTest.keyClicks(canvas, "wasdt,.topl")
        text = canvas.scene().focusItem()
        assert text.textInteractionFlags() & Qt.TextEditable
        app.clipboard().setText("before")
        QTest.keyClick(canvas, key, modifiers)
        assert len(finished) == 1 and flow.idle and not window.isVisible(), (key, modifiers)
        assert text.toPlainText() == "wasdt,.topl" and not text.textInteractionFlags() & Qt.TextEditable
        image = app.clipboard().image().convertToFormat(QImage.Format_RGB32)
        assert image == finished[0].toImage().convertToFormat(QImage.Format_RGB32)
        assert image.size() == frame.pixmap.size() and image != frame.pixmap.toImage().convertToFormat(QImage.Format_RGB32)
        flush(app)
    flow.deleteLater()


def check_capture(app):
    frame = ScreenFrame(app.primaryScreen(), QRect(0, 0, 400, 240), sample(), QPoint())
    overlay = ScreenShotWindow(DesktopCapture([frame]), keep_open=True)
    overlay.show()
    signals = []
    overlay.actionRequested.connect(signals.append)
    for key in OUTPUTS:
        QTest.keyClick(overlay._windows[0], key)
    assert not signals
    overlay._set_selection(QRect(5, 5, 300, 160))
    QTest.keyClick(overlay._windows[0], Qt.Key_W)
    for key in OUTPUTS:
        QTest.keyClick(overlay._windows[0], key, SHIFT)
    assert not signals
    for key in OUTPUTS:
        QTest.keyClick(overlay._windows[0], key)
    assert signals == list(OUTPUTS.values()), signals
    overlay.close()
    flush(app)

    window = open_window(app)
    bar = window._toolbar
    button = bar._buttons["geo"]
    bar.activateWindow()
    button.setFocus()
    flush(app)
    assert button.hasFocus()
    with patch.object(window, "_on_action") as action, patch.object(window, "select_tool") as select:
        for editor_type in (QLineEdit, QTextEdit, QPlainTextEdit):
            edit = editor_type(bar)
            edit.show()
            edit.setFocus()
            assert edit.hasFocus()
            QTest.keyClicks(edit, "owtasd,.plrc12345678")
            QTest.keyClick(edit, Qt.Key_S, CTRL)
            assert edit.hasFocus()
            QTest.keyClick(edit, Qt.Key_Backspace)
            assert (edit.text() if isinstance(edit, QLineEdit) else edit.toPlainText()) == "owtasd,.plrc1234567"
            edit.hide()
        action.assert_not_called()
        select.assert_not_called()
        button.setFocus()
        QTest.keyClick(button, Qt.Key_W)
        action.assert_not_called()
        assert bar._overflow["table"].text() == "工作台\tT"
        for key, name in OUTPUTS.items():
            hint = chr(key)
            assert f"({hint})" in bar._buttons[name].toolTip()
            if name != "ocr":
                assert hint in bar._overflow[name].text()
            QTest.keyClick(button, key)
            action.assert_called_once_with(name)
            action.reset_mock()
        QTest.keyClick(button, Qt.Key_S, CTRL)
        action.assert_called_once_with("save")
        action.reset_mock()
        QTest.keyClick(button, Qt.Key_Return)
        action.assert_called_once_with("confirm")
    assert "(Ctrl+Y)" in bar._buttons["undo"].toolTip()
    draw_rect(app, window)
    canvas = window._canvas
    mark = next(i for i in canvas.scene().items() if getattr(i, "tool_id", "") == "rect")
    canvas.scene().clearSelection()
    canvas.restore_focus()
    flush(app)
    QTest.keyClick(canvas, Qt.Key_A, CTRL)
    assert mark.isSelected()
    QTest.keyClick(canvas, Qt.Key_Backspace)
    assert mark.scene() is None
    QTest.keyClick(canvas, Qt.Key_Z, CTRL)
    assert mark.scene() is canvas.scene()
    mark.setSelected(True)
    QTest.keyClick(canvas, Qt.Key_Delete)
    assert mark.scene() is None
    QTest.keyClick(canvas, Qt.Key_Z, CTRL)
    assert mark.scene() is canvas.scene()
    QTest.keyClick(canvas, Qt.Key_Z, CTRL | SHIFT)
    assert mark.scene() is None
    QTest.keyClick(canvas, Qt.Key_Z, CTRL)
    assert mark.scene() is canvas.scene()
    QTest.keyClick(canvas, Qt.Key_Y, CTRL)
    assert mark.scene() is None
    close(app, window)

    window = open_window(app)
    window.activateWindow()
    window.select_tool("text")
    canvas = window._canvas
    flush(app)
    QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=QPoint(24, 64))
    assert app.focusWidget() is canvas
    QTest.keyClicks(canvas, "wasdt,.")
    text = canvas.scene().focusItem()
    assert text.toPlainText() == "wasdt,." and text.textInteractionFlags() & Qt.TextEditable
    with patch("annotate.window.save_image", return_value=False) as save:
        QTest.keyClick(canvas, Qt.Key_S, CTRL)
        save.assert_not_called()
    assert app.focusWidget() is canvas and canvas.scene().focusItem() is text
    assert text.textInteractionFlags() & Qt.TextEditable
    with patch.object(window, "_on_action") as action:
        QTest.keyClicks(canvas, "topl")
        action.assert_not_called()
    assert text.toPlainText() == "wasdt,.topl" and window.isVisible()
    QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=QPoint(24, 135))
    QTest.keyClicks(canvas, "ok")
    second = canvas.scene().focusItem()
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        QTest.keyClick(canvas, Qt.Key_Escape)
        confirm.assert_called_once()
    assert window.isVisible() and second.toPlainText() == "ok" and not second.textInteractionFlags() & Qt.TextEditable
    window._toolbar.activateWindow()
    spin = next(spin for spin in window._options.findChildren(QSpinBox) if spin.isVisible())
    spin.setFocus()
    flush(app)
    assert spin.hasFocus()
    with patch.object(window, "_on_action") as action:
        QTest.keyClick(spin, Qt.Key_S, CTRL)
        QTest.keyClicks(spin, "topl")
        action.assert_not_called()
    close(app, window)

    check_text_confirm(app, frame)

    window = open_window(app, longshot=False)
    calls = []
    window.longshotRequested.connect(calls.append)
    QTest.keyClick(window._canvas, Qt.Key_L)
    assert not calls
    close(app, window)

    bar = LongShotBar()
    bar.show()
    actions = []
    bar.toggled.connect(lambda: actions.append("toggle"))
    bar.finished.connect(lambda: actions.append("finish"))
    QTest.keyClick(bar.mode, Qt.Key_Return)
    assert not actions
    for index, title in enumerate(("开始", "暂停", "继续")):
        bar.apply_snapshot(EngineSnapshot(EngineState.CAPTURING if index == 1 else EngineState.PAUSED,
                                          can_finish=index > 0))
        assert bar._toggle.toolTip() == f"{title} (Space)"
        QTest.keyClick(bar._finish_button if index else bar.mode, Qt.Key_Space)
    QTest.keyClick(bar._toggle, Qt.Key_Return)
    assert actions == ["toggle"] * 3 + ["finish"] and "Enter" in bar._finish_button.toolTip()
    bar.close()
    flush(app)


def check_reference_hint(app, dialog):
    space = dialog.space
    panel = space.panel
    assert panel is not None and panel.isVisible(), dialog.mode
    # 译表首次获焦会联动定位原表，先处理焦点事件，再把译文卡移回可见区取坐标。
    panel.output.setFocus()
    flush(app)
    space.show_card("reference")
    flush(app)
    # 顶栏折叠保留任务，Esc 关闭译文卡。
    hints = [(space.switches.button("reference"), "收起译文 (Ctrl+3)"),
             (panel.collapse, "关闭译文 (Esc)")]
    if dialog.mode == "table":
        hints.append((panel.copy, "复制译文表格，可直接粘贴到 Excel / WPS"))
    for button, expected in hints:
        QTest.mouseMove(dialog.windowHandle(), QPoint(3, 3))
        QToolTip.hideText()
        wait(app, lambda: not QToolTip.isVisible(), "上一个悬停提示未消失")
        point = button.mapTo(dialog, button.rect().center())
        assert dialog.childAt(point) is button
        QTest.mouseMove(dialog.windowHandle(), point)
        wait(app, QToolTip.isVisible, f"悬停未显示提示：{expected}")
        assert dialog.childAt(point) is button, (dialog.mode, expected, point)
        assert QToolTip.text() == button.toolTip() == expected, (dialog.mode, expected, QToolTip.text())
        assert panel.output.hasFocus()
    QToolTip.hideText()


def check_workbench(app):
    dialog = ready_dialog(app, pages=2)
    assert "Alt+←" in dialog._previous_page.toolTip() and "Alt+→" in dialog._next_page.toolTip()
    assert "Ctrl+Tab" in dialog._mode_bar.button("text").toolTip()
    assert "(M)" in dialog._merge.toolTip() and "(U)" in dialog._split.toolTip()
    assert "(Ctrl+Y)" in dialog._redo_button.toolTip()
    canvas = dialog._canvas
    canvas.setFocus()
    canvas.select_cell(0, 0)
    QTest.keyClick(canvas, Qt.Key_Right, SHIFT)
    assert canvas.can_merge
    QTest.keyClick(canvas, Qt.Key_M)
    assert canvas.can_split
    QTest.keyClick(canvas, Qt.Key_U)
    assert not canvas.can_split
    QTest.keyClick(canvas, Qt.Key_Z, CTRL)
    assert canvas.grid.merge_at(0, 0)
    QTest.keyClick(canvas, Qt.Key_Z, CTRL | SHIFT)
    assert canvas.grid.merge_at(0, 0)
    QTest.keyClick(canvas, Qt.Key_Y, CTRL)
    assert not canvas.grid.merge_at(0, 0)
    for mode in ("table", "text"):
        assert dialog.mode == mode
        pane = dialog if mode == "table" else dialog.text_pane
        editor = dialog._table if mode == "table" else pane._text
        editor.setFocus()
        if mode == "table":
            editor.clearSelection()
        app.clipboard().setText("保留")
        QTest.keyClick(editor, Qt.Key_C, CTRL)
        assert app.clipboard().text() == "保留"
        assert "Ctrl+3" in dialog.space.switches.button("reference").toolTip()
        if mode == "table":
            assert "Ctrl+S" in dialog._export.toolTip()
        with patch("PySide6.QtWidgets.QFileDialog.getSaveFileName", return_value=("", "")) as save:
            QTest.keyClick(editor, Qt.Key_S, CTRL)
            save.assert_called_once()
        for key, mods in ((Qt.Key_Plus, CTRL), (Qt.Key_Equal, CTRL), (Qt.Key_Plus, CTRL | SHIFT)):
            scale = dialog.space.scale
            QTest.keyClick(editor, key, mods)
            assert dialog.space.scale > scale
            QTest.keyClick(editor, Qt.Key_Minus, CTRL)
            assert abs(dialog.space.scale - scale) < .001
        for _ in range(2):
            hidden = dialog.space.hidden
            assert "Ctrl+1" in dialog.space.switches.button("source").toolTip()
            QTest.keyClick(editor, Qt.Key_Backslash, CTRL)
            assert dialog.space.hidden == hidden
            QTest.keyClick(editor, Qt.Key_1, CTRL)
            assert dialog.space.hidden != hidden
        for visible in (False, True):
            QTest.keyClick(dialog, Qt.Key_2, CTRL)
            assert dialog.space.result_interactive == visible
        with patch("table.reference.WorkbenchReference._start") as start:
            QTest.keyClick(editor, Qt.Key_T, CTRL | SHIFT)
            assert dialog.space.panel is None
            QTest.keyClick(editor, Qt.Key_3, CTRL)
            flush(app)
            assert start.called
            check_reference_hint(app, dialog)
            switch = dialog.space.switches.button("reference")
            point = switch.mapTo(dialog, switch.rect().center())
            panel = dialog.space.panel
            for expanded in (False, True):
                assert dialog.childAt(point) is switch
                QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=point)
                flush(app)
                assert dialog.space.panel is panel and panel.isVisible() == switch.isChecked() == expanded
            output = dialog.space.panel.output
            output.setFocus()
            assert output.hasFocus()
            if mode == "table":
                output.setCurrentCell(0, 0)
                output.item(0, 0).setText("译文")
                output.clearSelection()
            else:
                output.setPlainText("译文")
            app.clipboard().setText("保留")
            QTest.keyClick(output, Qt.Key_C, CTRL)
            assert app.clipboard().text() == "保留"
            QTest.keyClick(output, Qt.Key_3, CTRL)
            flush(app)
            assert dialog.space.panel is panel and not panel.isVisible()
            editor.setFocus()
            QTest.keyClick(editor, Qt.Key_3, CTRL)
            flush(app)
            assert dialog.space.panel is not None
            output = dialog.space.panel.output
            output.setFocus()
            QTest.keyClick(output, Qt.Key_Escape)
            flush(app)
            assert dialog.space.panel is None and dialog.isVisible() and dialog.mode == mode
        if mode == "text":
            dialog.space.panes["result"].menu_button.click()
            menu = app.activePopupWidget()
            action, = [a for a in menu.actions() if a.text() == "导出 TXT\tCtrl+S"]
            with TemporaryDirectory() as folder:
                path = Path(folder) / "draft.txt"
                with patch("PySide6.QtWidgets.QFileDialog.getSaveFileName", return_value=(str(path), "")) as save:
                    action.trigger()
                    save.assert_called_once()
                assert path.read_text(encoding="utf-8") == pane._document.text()
            menu.close()
            dialog.activateWindow()
            flush(app)
        for key, mod, index in ((Qt.Key_PageDown, CTRL, 0), (Qt.Key_Right, ALT, 1),
                                (Qt.Key_PageUp, CTRL, 1), (Qt.Key_Left, ALT, 0)):
            editor = dialog._table if mode == "table" else dialog.text_pane._text
            editor.setFocus()
            QTest.keyClick(editor, key, mod)
            flush(app)
            assert dialog._index == index, (mode, key, dialog._index)
        editor = dialog._table if mode == "table" else dialog.text_pane._text
        editor.setFocus()
        QTest.keyClick(editor, Qt.Key_Tab, CTRL)
        flush(app)
        assert dialog.mode != mode and dialog._mode_bar.button(dialog.mode).isChecked()
        assert not dialog._mode_bar.button(mode).isChecked()
    table = dialog._table
    table.setCurrentCell(0, 0)
    table.item(0, 0).setSelected(True)
    dialog._preview_amounts()
    assert dialog._amount_preview and not dialog.space.switches.isEnabled()
    for key, mod in ((Qt.Key_Tab, CTRL), (Qt.Key_3, CTRL), (Qt.Key_Right, ALT)):
        QTest.keyClick(table, key, mod)
    assert dialog.mode == "table" and dialog.space.panel is None and dialog._index == 0
    dialog._cancel_amounts()
    table.editItem(table.currentItem())
    flush(app)
    edit = table.focusWidget()
    assert not dialog.space.switches.button("reference").isEnabled()
    QTest.keyClicks(edit, "mu")
    assert edit.toPlainText() == "mu"
    QTest.keyClick(edit, Qt.Key_3, CTRL)
    assert dialog.space.panel is None and edit.hasFocus()
    QTest.keyClick(edit, Qt.Key_Tab, CTRL)
    flush(app)
    assert dialog.mode == "text" and table.item(0, 0).text() == "mu"
    close(app, dialog)
    dialog = TableDialog([], text_document=OCRDocument([]))
    dialog.show()
    dialog.activateWindow()
    flush(app)
    QTest.keyClick(dialog.text_pane._text, Qt.Key_Tab, CTRL)
    assert dialog.mode == "text" and not dialog._mode_bar.button("table").isEnabled()
    close(app, dialog)


if __name__ == "__main__":
    app = QApplication([])
    install_theme_updates(app)
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                check_capture(app)
                check_workbench(app)
                print("PASS", mode, "截图、标注、长截图与工作台快捷键及提示")
        finally:
            app.aboutToQuit.emit()
