"""文档入口、同窗首次载入和多窗隔离。用合成票据，真实拖放事件和独立 PDF 句柄。"""

from dataclasses import replace
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QMimeData, QPoint, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QEnterEvent, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from shiboken6 import isValid

from ocr import OCRDocument
from styles import apply_theme, tokens as T
from table import TableDialog, open_document, open_table, open_text_workbench
from table import controller
from tools.check_recognition_workbench import flush, sample
from tools.check_spatial_cards import sample_invoice, top_click
from tools.check_table import _write_pdf
from ui import AppButton


def windows():
    gc.collect()
    flush(app)
    return {w for w in app.topLevelWidgets() if isinstance(w, TableDialog) and w.isVisible()}


def button(dialog, name):
    found, = [b for b in dialog.findChildren(AppButton) if b.text() == name and b.isVisible()]
    return found


def capture(dialog, state):
    flush(app)
    switches = dialog.space.switches
    gear = button(dialog, "设置 · 右键置顶")
    title = dialog.findChild(QLabel, "WorkbenchTitle")
    assert title.height() == gear.height() == switches.height() == T.WORKBENCH_PILL_HEIGHT
    assert title.y() == gear.y() == switches.y() == dialog.chrome._min.y()
    assert gear.x() - title.geometry().right() - 1 == T.SPACE_4
    assert switches.x() - gear.geometry().right() - 1 == T.SPACE_2
    assert switches.geometry().right() < dialog.chrome._min.x()
    for b in [gear, *(switches.button(key) for key in dialog.space.panes),
              dialog.chrome._min, dialog.chrome._max, dialog.chrome._close]:
        assert dialog.childAt(b.mapTo(dialog, b.rect().center())) is b
        assert b.width() >= b.sizeHint().width()
    blank = QPoint(switches.geometry().right() + T.SPACE_2, gear.geometry().center().y())
    assert dialog.childAt(blank) is dialog.chrome
    with patch.object(dialog.windowHandle(), "startSystemMove", return_value=True) as move:
        QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=blank)
        move.assert_called_once()
    image = dialog.grab()
    assert image.size() == dialog.size() * dialog.devicePixelRatioF()
    assert image.save(str(output / f"{dialog._mode}-{state}.png"))
    if state == "empty":
        colors = T.GEMINI[dialog._mode]
        point = QPoint(T.WORKBENCH_TRACK_INSET + 2, gear.height() // 2)
        assert gear.grab().toImage().pixelColor(point * gear.devicePixelRatioF()) == QColor(colors["segmentTrack"])
        pos = gear.rect().center()
        app.sendEvent(gear, QEnterEvent(pos, gear.mapTo(dialog, pos), gear.mapToGlobal(pos)))
        QTest.qWait(T.MOTION_BASE + 30)
        hover = gear.grab().toImage()
        assert hover.pixelColor(point * gear.devicePixelRatioF()) == QColor(colors["segmentHover"])
        assert hover.pixelColor(QPoint(1, pos.y()) * gear.devicePixelRatioF()) == QColor(colors["segmentTrack"])
        assert dialog.grab().save(str(output / f"{dialog._mode}-hover.png"))
        app.sendEvent(gear, QEvent(QEvent.Leave))


def check_upload_corners(upload):
    # 单独抓取透明控件，镜像比对四角的线段和间隙，允许抗锯齿造成的细小差异。
    image = upload.grab().toImage()
    span = round((T.GEMINI_METRICS["cardRadius"] + T.SPACE_2) * image.devicePixelRatio())
    points = [(x, y) for y in range(span) for x in range(span)]
    corner = [image.pixelColor(x, y).alpha() for x, y in points]
    assert min(corner) == 0 and max(corner) > 0
    for right, bottom in ((True, False), (False, True), (True, True)):
        opposite = [image.pixelColor(image.width() - 1 - x if right else x,
                                     image.height() - 1 - y if bottom else y).alpha() for x, y in points]
        assert sum(abs(a - b) for a, b in zip(corner, opposite)) < sum(corner) * .05


def drop(widget, paths, hint):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    args = (widget.rect().center(), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.ShiftModifier)
    enter = QDragEnterEvent(*args)
    app.sendEvent(widget, enter)
    assert enter.isAccepted()
    label, = [w for w in widget.window().findChildren(QLabel) if hint in w.text() and w.isVisible()]
    event = QDropEvent(*args)
    app.sendEvent(widget, event)
    assert event.isAccepted() and event.dropAction() == Qt.CopyAction and not label.isVisible()
    flush(app)


def check(folder, mode):
    apply_theme(app, mode)
    image, result = sample_invoice()
    png, pdf = folder / "采购单.PNG", folder / "报表.pdf"
    bad, wrong = folder / "损坏.png", folder / "不支持.txt"
    assert image.save(str(png))
    wrong.write_bytes(png.read_bytes())
    bad.write_bytes(png.read_bytes()[:64])
    _write_pdf(pdf, [image, image])
    settings.setValue("workbench/hideSource", "yes")
    with patch("PySide6.QtWidgets.QFileDialog.getOpenFileNames", return_value=([], "")) as choose:
        dialog = open_document()
        choose.assert_not_called()
        assert windows() == {dialog} and not dialog.pages and not controller._active
        dialog.resize(1120, 640)
        capture(dialog, "empty")
        upload = dialog._upload
        check_upload_corners(upload)
        assert (upload.geometry().center() - upload.parentWidget().rect().center()).manhattanLength() <= 2
        with patch("settings.SettingsDialog") as preferences:
            top_click(button(dialog, "设置 · 右键置顶"))
            preferences.return_value.open.assert_called_once()
        for key in ("source", "result"):
            top_click(dialog.space.switches.button(key))
            assert key not in dialog.space.cards
            top_click(dialog.space.switches.button(key))
        assert set(dialog.space.cards) == {"source", "result"}
        assert not dialog.space.switches.button("reference").isEnabled()
        assert "不含原图" not in dialog._mode_bar.button("table").toolTip()
        assert not dialog._mode_bar.isEnabled() and dialog._table_pane is None
        select = button(dialog, "选择文件")
        assert select.kind == "primary" and "Ctrl+O" in select.toolTip()
        with patch("table.controller.show_toast") as notice:
            top_click(select)
            notice.assert_called_once()
        choose.assert_called_once()
        QTest.keyClick(dialog, Qt.Key_Escape)
        assert not dialog.pages and dialog.isVisible()
        with patch("table.controller.show_message") as error:
            drop(dialog, [wrong], "仅支持")
            drop(dialog, [bad], "松开以打开文件")
            assert error.call_count == 2 and not dialog.pages and not controller._active
        choose.return_value = ([str(pdf)], "")
        QTest.keyClick(dialog, Qt.Key_O, Qt.ControlModifier)
        assert windows() == {dialog} and len(dialog.pages) == 2
        assert settings.value("document/open_dir") == str(folder)
        handle = dialog.pages[0].source
        assert handle.parent() is dialog
        request = controller._active[dialog]
        # _write_pdf 把合成票据画在 A4 页的 (120, 160) 处。
        placed = replace(result, rect=result.rect.translated(120, 160))
        controller._Service._finished(None, request, (result.tokens, (placed,)), "")
        pending = controller._active[dialog]
        assert pending.page == 1
        dialog.resize(dialog.minimumWidth(), 500)
        capture(dialog, "narrow")
        new = button(dialog, "打开文件")
        assert new.toolTip() == "打开新文档 (Ctrl+O)"
        assert new.width() >= new.sizeHint().width()
        dialog.resize(1120, 640)
        capture(dialog, "loaded")
        review = dialog._review
        old = review.document.rows[1][1]
        review.edit(1, 1, "人工改字")
        dialog._refresh()
        choose.return_value = ([str(png)], "")
        with patch("table.controller.show_message") as error:
            drop(dialog, [bad], "松开以在新窗口打开")
            error.assert_called_once()
            assert windows() == {dialog} and controller._active[dialog] is pending
        for method in ("click", "key", "drop"):
            dialog.activateWindow()
            flush(app)
            if method == "click":
                top_click(new)
            elif method == "key":
                QTest.keyClick(dialog._table, Qt.Key_O, Qt.ControlModifier)
            else:
                drop(dialog._table.viewport(), [png], "松开以在新窗口打开")
            other, = windows() - {dialog}
            # Windows 拖放返回正斜杠路径，文件框可能返回反斜杠。同时核实路径和磁盘文件身份。
            source = Path(other.pages[0].source)
            assert source == png and source.samefile(png), (method, source, png)
            assert other.parent() is None, method
            active = controller._active[other]
            assert dialog._review is review and review.document.rows[1][1] == "人工改字"
            assert controller._active[dialog] is pending and not pending.cancelled
            other.close()
            assert windows() == {dialog} and active.cancelled and isValid(handle)
        dialog.activateWindow()
        dialog.apply_text_results(sample()[1], 0, image)
        dialog.set_mode("text")
        flush(app)
        editor = dialog.text_pane._text
        editor.insertPlainText("草稿")
        draft = editor.toPlainText()
        drop(editor.viewport(), [png], "松开以在新窗口打开")
        other, = windows() - {dialog}
        assert editor.toPlainText() == draft and editor.document().isUndoAvailable()
        other.close()
        editor.undo()
        assert "草稿" not in editor.toPlainText()
        review.undo()
        assert review.document.rows[1][1] == old
        second = open_document(paths=[])
        drop(second, [pdf], "松开以打开文件")
        assert second.pages[0].source.parent() is second and second.pages[0].source is not handle
        dialog.close()
        assert windows() == {second} and not isValid(handle) and pending.cancelled
        assert not controller._active[second].cancelled
        second.close()
        assert not windows()
        pdf.unlink()  # Windows 上仍有文件句柄会在这里直接失败。
    settings.clear()
    with patch("table.controller.show_message") as skipped:
        direct = open_document(paths=[str(wrong), str(png)])
        assert len(direct.pages) == 1 and direct in controller._active
        assert wrong.name in skipped.call_args.args[2]
        direct.close()
    shot = open_table(image)
    shot.apply_analysis(result.tokens, (result,))
    shot.resize(1120, 640)
    capture(shot, "capture")
    assert not shot.acceptDrops() and all(b.text() != "打开文件" for b in shot.findChildren(AppButton))
    shot.close()
    legacy = open_text_workbench(OCRDocument([]))
    assert "不含原图" in legacy._mode_bar.button("table").toolTip()
    assert not legacy.space.switches.button("source").isEnabled() and not legacy.acceptDrops()
    legacy.close()
    assert not windows() and not controller._active


def check_last_window():
    # 独立入口没有托盘持有窗口，最后一窗才应结束事件循环。
    first = open_document(paths=[])
    second = open_document()
    closed = []
    app.lastWindowClosed.connect(lambda: closed.append("last"))
    QTimer.singleShot(0, first.close)
    QTimer.singleShot(50, lambda: (closed.append("second"), second.close()))
    timer = QTimer(singleShot=True)
    timer.timeout.connect(lambda: app.exit(1))
    timer.start(3000)
    assert app.exec() == 0 and closed == ["second", "last"]


if __name__ == "__main__":
    app = QApplication([])
    if sys.platform == "win32" and app.platformName() == "offscreen":
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"))
    output = ROOT / ".scratch" / "document-workbench" / f"{app.devicePixelRatio():g}x"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        settings = QSettings(str(Path(tmp) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings), patch("table.controller._service", Mock()):
            try:
                for theme in ("light", "dark"):
                    check(Path(tmp), theme)
                check_last_window()
            finally:
                # 断言失败也释放 PDF，避免临时目录的清理错误掩盖首个失败。
                app.closeAllWindows()
                flush(app)
    print("PASS 文档入口、跨窗口编辑与任务隔离、PDF 释放、顶栏命中和明暗渲染", output)
