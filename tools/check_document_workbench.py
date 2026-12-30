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

from PySide6.QtCore import QMimeData, QPoint, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFontDatabase, QPixmap, QTransform, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton, QTableWidgetSelectionRange, QToolButton
from shiboken6 import isValid

from ocr import OCRDocument
from settings import SettingsDialog
from styles import apply_theme, tokens as T
from table import TableDialog, open_document, open_table, open_text_workbench
from table import controller
from tools.check_recognition_workbench import flush, sample, wait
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


def check_footers(dialog, image):
    pixels = image.toImage()
    scale = image.devicePixelRatio()
    lines = set()
    for key in dialog.space.cards:
        card = dialog.space.panes[key]
        bottom = card.height() - card.header_line
        point = card.mapTo(dialog, QPoint(card.width() // 2, bottom)) * scale
        top = card.mapTo(dialog, QPoint(card.width() // 2, card.header_line)) * scale
        lines.add((top.y(), point.y()))
        assert pixels.pixelColor(top) == QColor(T.GEMINI[dialog._mode]["line"]), (key, top)
        assert card.header.geometry().height() == T.WORKBENCH_PILL_HEIGHT
        assert card.stack.y() == card.header_line + T.SPACE_1
        if key == "reference":
            panel = dialog.space.panel
            assert card.header.geometry().contains(panel.direction.geometry())
            assert panel.output.mapTo(card, QPoint()).y() == card.stack.y()
        elif key == "result" and dialog.mode == "table" and dialog.pages:
            assert dialog._table.mapTo(card, QPoint()).y() == card.stack.y()
        elif key == "source" and dialog.mode == "table" and dialog.pages:
            assert dialog._area.geometry() == dialog._source_pane.rect()
        assert pixels.pixelColor(point) == QColor(T.GEMINI[dialog._mode]["line"]), (key, point)
        if key == "source":
            bar = dialog.space.image_tools
            if bar.isVisible():
                assert bar.y() == bottom + T.SPACE_1 and bar.height() == T.WORKBENCH_PILL_HEIGHT
                assert bar.deskew.geometry().right() < bar.stamp.x() < bar.slider.x() < bar.level.x()
                assert abs(bar.slider.geometry().center().x() - bar.rect().center().x()) <= T.SPACE_1
                controls = [*bar.findChildren(AppButton), bar.level, bar.slider]
                for i, control in enumerate(controls):
                    assert bar.rect().contains(control.geometry())
                    assert control.width() >= control.minimumWidth()
                    assert all(not control.geometry().intersects(other.geometry()) for other in controls[:i])
            continue
        if key == "result":
            row = dialog._stack.currentWidget().notice
        else:
            row = dialog.space.panel._actions
        right = 0
        for index in range(row.count()):
            widget = row.itemAt(index).widget()
            if widget and widget.isVisible():
                pos = widget.mapTo(card, QPoint())
                assert pos.y() == bottom + T.SPACE_1 and widget.height() == T.WORKBENCH_PILL_HEIGHT
                assert right <= pos.x() and pos.x() + widget.width() <= card.width() - T.SPACE_2
                right = pos.x() + widget.width()
                if isinstance(widget, AppButton):
                    assert widget.text() != "翻译" and widget.width() >= widget.sizeHint().width() - 2 * (
                        T.WORKBENCH_PILL_PADDING - T.SPACE_1)
    assert len(lines) == 1


def capture(dialog, state):
    flush(app)
    bar = dialog.space.image_tools
    if bar.isVisible():
        card = dialog.space.panes["source"]
        assert card.rect().contains(bar.geometry()) and bar.y() > card.stack.geometry().bottom()
    switches = dialog.space.switches
    opener = button(dialog, "打开文件")
    assert opener.toolTip() == "打开文件 (Ctrl+O)" and opener._symbol == "folder-open"
    assert dialog.acceptDrops()
    gear = button(dialog, "设置 · 右键置顶")
    title = dialog.findChild(QLabel, "WorkbenchTitle")
    assert title.height() == gear.height() == switches.height() == T.WORKBENCH_PILL_HEIGHT
    assert title.y() == gear.y() == switches.y() == dialog.chrome._min.y()
    assert opener.x() - title.geometry().right() - 1 == T.SPACE_4
    assert gear.x() - opener.geometry().right() - 1 == T.SPACE_2
    assert switches.x() - gear.geometry().right() - 1 == T.SPACE_2
    assert switches.geometry().right() < dialog.chrome._min.x()
    for b in [opener, gear, *(switches.button(key) for key in dialog.space.panes),
              dialog.chrome._min, dialog.chrome._max, dialog.chrome._close]:
        assert dialog.childAt(b.mapTo(dialog, b.rect().center())) is b
        assert b.width() >= b.sizeHint().width()
    for key, meter in (("result", dialog._progress), ("reference", dialog._translation_progress)):
        card = dialog.space.panes[key]
        assert meter.parentWidget() is card
        if meter.isVisible():
            assert meter.height() == 2 and meter.width() == card.width() - 2 * T.HAIRLINE
            assert meter.x() == meter.y() == T.HAIRLINE
            assert meter.geometry().bottom() < card.stack.y()
            label = dialog._page_count if key == "result" else dialog.space.panel.status
            assert label.isVisible() and label.font().pixelSize() == 11
            assert label.text().startswith(("识别中", "翻译中"))
    blank = QPoint(switches.geometry().right() + T.SPACE_2, gear.geometry().center().y())
    assert dialog.childAt(blank) is dialog.chrome
    with patch.object(dialog.windowHandle(), "startSystemMove", return_value=True) as move:
        QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=blank)
        move.assert_called_once()
    if dialog._progress.isVisible() or dialog._translation_progress.isVisible():
        QTest.qWait(T.MOTION_BASE + 30)
    image = dialog.grab()
    assert image.size() == dialog.size() * dialog.devicePixelRatioF()
    assert image.save(str(output / f"{dialog._mode}-{state}.png"))
    colors = T.GEMINI[dialog._mode]
    pixels = image.toImage()
    scale = image.devicePixelRatio()
    check_footers(dialog, image)
    for key in dialog.space.cards:
        card = dialog.space.panes[key]
        meter = card.progress
        if meter and meter.isVisible():
            assert meter.value() == 1
            for x in (0, meter.width() - 1):
                corner = meter.mapTo(dialog, QPoint(x, 1))
                assert pixels.pixelColor(corner * scale) not in (QColor(colors["accent"]), QColor(colors["off"]))
            for x, role in ((meter.width() // (2 * meter.maximum()), "accent"), (meter.width() - T.SPACE_4, "off")):
                pos = meter.mapTo(dialog, QPoint(x, 1))
                assert pixels.pixelColor(pos * scale) == QColor(colors[role]), (key, pos, role)
    if state == "empty":
        assert dialog.chrome._max._symbol == "square"
        assert opener.size() == gear.size()
        first = title_states(dialog, opener, blank, colors)
        assert title_states(dialog, gear, blank, colors) == first


def title_states(dialog, button, blank, colors):
    window = dialog.windowHandle()
    center = button.mapTo(dialog, button.rect().center())

    def background():
        image = button.grab().toImage()
        # 排除中心图标，只对比四周完整的底色、圆角和焦点环。
        edge = int((button.width() - T.GEMINI_METRICS["iconSize"]) * image.devicePixelRatio() / 2)
        return [image.pixel(x, y) for y in range(image.height()) for x in range(image.width())
                if min(x, y, image.width() - 1 - x, image.height() - 1 - y) < edge]

    QTest.mouseMove(window, blank)
    button.clearFocus()
    QTest.qWait(T.MOTION_BASE + 30)
    idle = background()
    QTest.mouseMove(window, center)
    QTest.qWait(T.MOTION_BASE + 30)
    assert button.underMouse()
    hover = background()
    assert hover != idle and QColor(colors["hover"]).rgba() in hover
    if button._symbol == "settings":
        assert dialog.grab().save(str(output / f"{dialog._mode}-hover.png"))
    QTest.mousePress(window, Qt.LeftButton, pos=center)
    assert button.isDown()
    pressed = background()
    assert pressed == hover
    QTest.mouseRelease(window, Qt.LeftButton, pos=blank)
    QTest.mouseMove(window, blank)
    dialog.setAttribute(Qt.WA_KeyboardFocusChange)
    button.setFocus(Qt.TabFocusReason)
    QTest.qWait(T.MOTION_BASE + 30)
    assert button.hasFocus() and not button.underMouse()
    focus = background()
    assert focus != idle
    button.clearFocus()
    return idle, hover, pressed, focus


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


def check_editor_paste(dialog, png):
    table = dialog._table
    item = table.item(0, 1)
    table.setCurrentItem(item)
    table.focus_table()
    table.editItem(item)
    flush(app)
    editor = table.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    editor.selectAll()
    paste_text(editor, png)
    QTest.keyClick(editor, Qt.Key_Escape)


def paste_text(editor, png):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(png))])
    mime.setText("粘贴改字")
    app.clipboard().setMimeData(mime)
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier)
    assert "粘贴改字" in editor.toPlainText() and windows() == {editor.window()}


def recent_paths():
    return [Path(path) for path in settings.value("document/recent", [], type=list)]


def recent_rows(dialog):
    flush(app)
    rows = [b for b in dialog.findChildren(QPushButton, "RecentFile") if b.isVisible()]
    rows.sort(key=lambda b: b.y())
    assert [Path(b.toolTip()) for b in rows] == recent_paths()
    assert any(w.isVisible() and w.text() == "最近打开" for w in dialog.findChildren(QLabel)) == bool(rows)
    assert any(w.isVisible() and w.text() == "清空" for w in dialog.findChildren(QToolButton)) == bool(rows)
    return rows


def check_recent(folder, png, pdf):
    observer = open_document()
    assert not recent_rows(observer)
    names = ("一季度对账单", "采购合同 & 附件", "营业执照", "华东分公司年度费用报销汇总表及各部门明细附件最终核对版 2026-12-15")
    files = [folder / f"{name}.png" for name in names]
    for path in files:
        path.write_bytes(png.read_bytes())
    for path in (png, *files, pdf):
        opened = open_document(paths=[str(path)])
        opened.close()
        assert windows() == {observer}
    assert recent_paths() == [pdf, *reversed(files)]
    alias = os.path.join(folder, ".", pdf.name)
    opened = open_document(paths=[alias, str(pdf)])
    opened.close()
    assert windows() == {observer} and recent_paths() == [pdf, *reversed(files)]
    dialog = open_document()
    dialog.resize(1120, 640)
    rows = recent_rows(dialog)
    assert len(rows) == 5 and all(not row.icon().isNull() for row in rows)
    assert rows[0].text() == pdf.name and "…" in rows[1].text()
    capture(dialog, "recent")
    dialog.resize(dialog.minimumWidth(), dialog.minimumHeight())
    capture(dialog, "recent-narrow")
    card = dialog.space.panes["source"]
    line = card.height() - card.header_line
    for row in rows:
        bottom = row.mapTo(card, row.rect().bottomLeft()).y()
        assert bottom < line, (row.text(), bottom, line)
        assert dialog.childAt(row.mapTo(dialog, row.rect().center())) is row
        assert row.visibleRegion().boundingRect() == row.rect()
    top_click(rows[-1])
    assert windows() == {observer, dialog} and dialog in controller._active
    assert Path(dialog.pages[0].source) == files[0]
    assert recent_paths() == [files[0], pdf, *reversed(files[1:])]
    assert not any(b.isVisible() for b in dialog.findChildren(QPushButton, "RecentFile"))
    dialog.close()
    assert windows() == {observer}
    observer.activateWindow()
    files[0].unlink()
    with patch("table.controller.show_toast") as toast:
        top_click(recent_rows(observer)[0])
        toast.assert_called_once_with("文件已移动或删除，已从最近记录移除")
    assert not observer.pages and not controller._active
    assert len(recent_rows(observer)) == 4 and files[0] not in recent_paths()
    top_click(next(b for b in observer.findChildren(QToolButton) if b.text() == "清空" and b.isVisible()))
    assert not recent_rows(observer) and not recent_paths()
    observer.close()
    assert not windows()


def check_paste(image, png, pdf, wrong, bad):
    dialog = open_document()
    flush(app)
    select = button(dialog, "选择文件")
    assert any("Ctrl+V" in label.text() for label in dialog.findChildren(QLabel) if label.isVisible())
    for text in ("", "只有文字"):
        app.clipboard().setText(text)
        with patch("table.controller.show_toast") as toast:
            QTest.keyClick(select, Qt.Key_V, Qt.ControlModifier)
            toast.assert_called_once_with("剪贴板中没有可识别的图片或 PDF")
        assert not dialog.pages and not controller._active and windows() == {dialog}
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(bad)), QUrl.fromLocalFile(str(wrong))])
    app.clipboard().setMimeData(mime)
    with patch("table.controller.show_message") as modal, patch("table.controller.show_toast") as toast:
        QTest.keyClick(select, Qt.Key_V, Qt.ControlModifier)
        modal.assert_not_called()
        toast.assert_called_once_with("剪贴板中没有可识别的图片或 PDF")
    assert not dialog.pages and not recent_paths()
    app.clipboard().setImage(image)
    QTest.keyClick(select, Qt.Key_V, Qt.ControlModifier)
    assert windows() == {dialog} and dialog._source_name.text() == "剪贴板图片"
    assert controller._active[dialog].image == image and len(dialog.pages) == 1
    first = controller._active[dialog]
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(pdf))])
    app.clipboard().setMimeData(mime)
    QTest.keyClick(dialog, Qt.Key_V, Qt.ControlModifier)
    assert windows() == {dialog} and controller._active[dialog] is first
    assert not recent_paths()
    dialog.close()
    assert not windows()
    for path in (png, pdf):
        dialog = open_document()
        flush(app)
        mime = QMimeData()
        mime.setImageData(image)
        mime.setUrls([QUrl("https://example.org/image.png"), QUrl.fromLocalFile(str(wrong)),
                      QUrl.fromLocalFile(str(path))])
        app.clipboard().setMimeData(mime)
        QTest.keyClick(dialog, Qt.Key_V, Qt.ControlModifier)
        assert windows() == {dialog} and dialog in controller._active
        assert dialog._source_name.text() == path.name and recent_paths()[0] == path
        assert len(dialog.pages) == (2 if path == pdf else 1)
        dialog.close()
        assert not windows()
    assert recent_paths() == [pdf, png]
    settings.clear()


def check_page_tools(image, result):
    dialog = open_table(image)
    dialog.set_mode("table")
    dialog.resize(1120, 640)
    flush(app)
    bar = dialog.space.image_tools
    original = controller._active[dialog]
    controller._Service._finished(None, original, (result.tokens, (result,)), "")
    with patch("table.dialog.show_toast") as notice:
        top_click(bar.deskew)
        notice.assert_called_once()
        assert dialog not in controller._active and dialog.pages[0].render() == image
    item = dialog._table.item(1, 1)
    dialog._table.setCurrentItem(item)
    dialog._table.editItem(item)
    flush(app)
    dialog.cell_editor().setPlainText("未导出")
    prompts = []

    def cancel():
        modal = app.activeModalWidget()
        prompts.append([label.text() for label in modal.findChildren(QLabel)])
        QTest.keyClick(modal, Qt.Key_Escape)

    for i, action in enumerate((bar.left, bar.right, bar.deskew, bar.stamp)):
        QTimer.singleShot(0, cancel)
        top_click(action)
        assert len(prompts) == i + 1 and any("未导出的手动修改" in text for text in prompts[-1])
        assert dialog._review.document.rows[1][1] == "未导出"
        assert dialog.pages[0].render() == image and dialog not in controller._active
    # 真实保存后不再警告；继续改字要重新保护。
    with TemporaryDirectory() as folder, patch("table.dialog.show_toast"), patch(
            "table.dialog.QFileDialog.getSaveFileName", return_value=(str(Path(folder) / "改字.xlsx"), "")):
        dialog._export_file()
        assert (Path(folder) / "改字.xlsx").is_file() and not dialog._has_page_edits()
    dialog._table.item(1, 1).setText("再次改字")
    assert dialog._has_page_edits()
    with patch("table.dialog.ask_confirmation", return_value=True):
        top_click(bar.right)
    rotated = controller._active[dialog]
    assert rotated.image == image.transformed(QTransform().rotate(90))
    assert rotated.results is None and rotated.tokens is None and not dialog._table.rowCount()
    capture(dialog, "rotated")
    top_click(bar.left)
    assert rotated.cancelled and controller._active[dialog].image == image
    controller._Service._recognized(None, rotated, ["过期"])
    assert dialog.pages[0].results is None
    dialog.close()
    flush(app)


def check_pdf_progress(pdf, result):
    dialog = open_document(paths=[str(pdf)])
    dialog.resize(1200, 660)
    flush(app)
    ocr, translation = dialog._progress, dialog._translation_progress
    assert ocr.isVisible() and dialog._page_count.text() == "识别中 0/2 页" and translation.isHidden()
    request = controller._active[dialog]
    dialog.transform_page(90)
    assert request.cancelled
    controller._Service._finished(None, request, None, "迟到")
    assert ocr.value() == 0 and not dialog._state.error
    dialog.transform_page(-90)
    request = controller._active[dialog]
    placed = replace(result, rect=result.rect.translated(120, 160))
    controller._Service._recognized(None, request, sample()[1])
    controller._Service._finished(None, request, (result.tokens, (placed,)), "")
    assert dialog._page_count.text() == "识别中 1/2 页" and ocr.value() == 1
    capture(dialog, "progress-ocr")
    dialog.set_mode("text")
    dialog.text_pane._text.setPlainText("Invoice number\n\nTotal amount\nPayment date")
    with (patch("translation.is_installed", return_value=True),
          patch("ui.translation_preview._Session.submit")):
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        old = panel.task
        assert ocr.isVisible() and panel.status.text() == "翻译中 0/3 段"
        panel.cancel.click()
        assert translation.isHidden() and old.cancel.is_set()
        panel.retry.click()
        old.partFinished.emit()
        assert translation.isVisible() and translation.value() == 0
        panel.task.streamed.emit(0, "发票编号")
        panel.task.partFinished.emit()
        assert panel.status.text() == "翻译中 1/3 段"
        wait(app, lambda: not panel._stream._timer.isActive(), "首段显示未收尾")
        assert panel.output.toPlainText() == "发票编号" and panel.copy.isEnabled()
        capture(dialog, "progress-both")
        dialog.space.toggle("reference")
        assert not translation.isVisible() and panel.task
        dialog.show_page(1)
        assert panel.task is None and translation.isHidden() and ocr.value() == 1
        dialog.show_page(0)
        dialog.set_mode("table")
        QTest.keyClick(dialog._table, Qt.Key_3, Qt.ControlModifier)
        panel = dialog.space.panel
        assert panel.isVisible() and panel.task and translation.isVisible() and panel.status.text().endswith(" 格")
        panel.task.updated.emit(0, "商品名称", "已翻译", False)
        panel.task.finished.emit("已完成", True)
        flush(app)
        assert translation.value() == 1 and translation.maximum() == 12
        panel.task.progress.emit("正在翻译…")
        assert "B1" in panel.status.text() and panel.task.texts == ("Qty.",)
        capture(dialog, "progress-table")
        panel.task.finished.emit("模拟失败", False)
        assert translation.isHidden() and "模拟失败" in panel.error.text()
        panel.retry.click()
        dialog.set_mode("text")
        assert translation.isHidden()
        controller._Service._finished(None, controller._active[dialog], None, "坏页")
        assert ocr.isHidden()
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        with patch("translation.TranslationClient.translate", side_effect=["发票编号", "总金额", "付款日期"]) as model:
            counts = []
            panel.task.partFinished.connect(lambda: counts.append(translation.value()))
            panel.task.execute()
        assert counts == [1, 2, 3]
        assert model.call_count == 3
        wait(app, lambda: panel.task is None, "译文未完成")
        assert translation.isHidden() and panel.copy.isEnabled()
        capture(dialog, "progress-done")
        pane = dialog.text_pane
        card = dialog.space.panes["result"]
        assert pane._text.mapTo(card, QPoint()).y() == card.stack.y()
        assert card.header.geometry().contains(pane._tools.geometry())
        dialog.resize(1500, 660)
        flush(app)
        assert pane._layouts.isVisible() and pane._no_spaces.isVisible()
        assert pane._layouts.x() < pane._no_spaces.x()
        dialog.resize(dialog.minimumWidth(), 660)
        flush(app)
        assert pane._layouts.isVisible() and pane._no_spaces.isHidden()
        top_click(card.menu_button)
        menu = app.activePopupWidget()
        toggle, = [action for action in menu.actions() if action.text() == "去空格"]
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(toggle).center())
        assert pane._no_spaces.isChecked()
        dialog.activateWindow()
        flush(app)
        dialog.set_mode("table")
        dialog.resize(1500, 760)
        top_click(dialog.space.switches.button("reference"))
        panel = dialog.space.panel
        # 首格已在上一轮译完并进入会话缓存，再次打开直接命中，仅需推进其余 11 格。
        assert panel.output.entries[0].text() == "商品名称" and panel.total == 11
        for text in ("数量", "单价", "行合计", "精装书", "复印纸", "文件夹", "邮袋", "签字笔", "记号笔", "标签卷", "总计"):
            task = panel.task
            task.updated.emit(0, text, "已翻译", False)
            task.finished.emit("已完成", True)
            wait(app, lambda: panel.task is not task, "译表未前进")
        assert panel.task is None and translation.isHidden()
        assert panel.output.entries[1].text() == "数量"
        dialog._table.setRangeSelected(QTableWidgetSelectionRange(1, 1, 3, 1), True)
        assert dialog._summary.total.text() == "求和 96"
        capture(dialog, "table-summary")
        assert dialog._summary.average.isVisible()
        dialog.resize(1080, 660)
        capture(dialog, "table-narrow")
        assert dialog._summary.total.isVisible()
        assert dialog._summary.average.isVisible() or "均值 32" in dialog._summary.total.toolTip()
        dialog.show_page(1)
        dialog.transform_page(90)
        assert ocr.isVisible() and ocr.value() == 1
        active = controller._active[dialog]
        dialog.close()
        assert active.cancelled and ocr.isHidden()
    flush(app)


def check_pdf_rotation(pdf):
    dialog = open_document(paths=[str(pdf)])
    dialog.resize(1120, 640)
    flush(app)
    bar = dialog.space.image_tools
    before = dialog.pages[0].render()
    top_click(bar.left)
    rotated = controller._active[dialog]
    assert rotated.image == before.transformed(QTransform().rotate(-90))
    dialog.show_page(1)
    assert dialog.pages[1].render() == before
    dialog.show_page(0)
    assert not rotated.cancelled and dialog.pages[0].render() == rotated.image
    dialog.close()
    flush(app)


def check_deskew_zoom(image, result):
    tilted = image.transformed(QTransform().rotate(3), Qt.SmoothTransformation)
    dialog = open_table(tilted)
    dialog.set_mode("table")
    dialog.resize(1120, 640)
    flush(app)
    bar = dialog.space.image_tools
    with patch("table.dialog.show_toast"):
        automatic = controller._active[dialog]
        assert automatic.image.width() > tilted.width() and "还原" in bar.deskew.toolTip()
        top_click(bar.deskew)
        assert automatic.cancelled and controller._active[dialog].image == tilted
        top_click(bar.deskew)
        assert controller._active[dialog].image == automatic.image
        assert controller._active[dialog].image.width() > tilted.width()
        corrected = controller._active[dialog].image
        # 透明角在白纸上合成，不能变成黑色楔形。
        assert all(corrected.pixelColor(x, 35) == QColor(T.PAPER_BACKGROUND) for x in range(corrected.width()))
        assert "还原" in bar.deskew.toolTip()
        top_click(bar.stamp)
        assert bar.stamp.isChecked()
        controller._Service._finished(None, controller._active[dialog], (result.tokens, (result,)), "")
        flush(app)
        with patch("translation.is_installed", return_value=True), patch("ui.translation_preview._Session.submit"):
            dialog.space.switches.button("reference").click()
            assert len(dialog.space.cards) == 3
            dialog.space.panel.cancel.click()
            capture(dialog, "corrected")
        top_click(bar.stamp)
        assert not bar.stamp.isChecked()
        top_click(bar.deskew)
        assert controller._active[dialog].image == tilted
    top_click(bar.level)
    view = bar.level._popup.view
    index = view.model().index(bar.level.values.index(150), 0)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(index).center())
    flush(app)
    assert dialog.space.scale == 1.5
    viewport = dialog._area.viewport()
    pos = viewport.rect().center()
    app.sendEvent(viewport, QWheelEvent(pos, viewport.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                                       Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    assert bar.slider.value() == 162 and bar.level.text() == "162%"
    top_click(bar.slider, QPoint(bar.slider.width() - 8, bar.slider.height() // 2))
    assert bar.slider.value() > 162 and bar.slider.value() == round(dialog.space.scale * 100)
    bar.slider.setValue(75)
    assert dialog.space.scale == .75 and bar.level.text() == "75%"
    dialog.activateWindow()
    bar.slider.setFocus()
    flush(app)
    QTest.keyClick(dialog, Qt.Key_Plus, Qt.ControlModifier)
    assert bar.slider.value() == 81 and bar.level.text() == "81%"
    QTest.keyClick(dialog, Qt.Key_Minus, Qt.ControlModifier)
    assert bar.slider.value() == 75 and bar.level.text() == "75%"
    QTest.keyClick(dialog, Qt.Key_0, Qt.ControlModifier)
    assert dialog.space._fit and bar.slider.value() == round(dialog.space.scale * 100)
    assert bar.level.text() == f"{bar.slider.value()}%"
    dialog.close()
    flush(app)


def check_text_rotation():
    image, records = sample()
    document = OCRDocument(records, image)
    document.set_draft("正文草稿")
    dialog = open_text_workbench(document)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    bar = dialog.space.image_tools
    original = controller._active[dialog]
    assert original.results == document.raw_results
    with patch("table.dialog.ask_confirmation", return_value=False) as confirm:
        top_click(bar.left)
        confirm.assert_called_once()
        assert dialog.text_pane._document.draft == "正文草稿"
        assert controller._active[dialog] is original and not original.cancelled
    with patch("table.dialog.ask_confirmation", return_value=True):
        QTest.keyClick(dialog, Qt.Key_Left, Qt.ControlModifier | Qt.AltModifier)
    request = controller._active[dialog]
    assert original.cancelled and request.image == image.transformed(QTransform().rotate(-90))
    controller._Service._recognized(None, request, records)
    flush(app)
    assert dialog.text_pane._document is not document
    assert dialog.text_pane._pixmap.size() == image.size().transposed()
    dialog.close()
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
    settings.clear()
    check_page_tools(image, result)
    single = folder / "单页.pdf"
    _write_pdf(single, [image])
    for paths in ([str(single)], [str(single), str(png)]):
        dialog = open_document(paths=paths)
        assert dialog._progress.isHidden()
        assert dialog.mode == "text"
        dialog.apply_text_results(sample()[1], 0, image)
        with patch("translation.is_installed", return_value=True), patch("ui.translation_preview._Session.submit"):
            dialog.space.switches.button("reference").click()
            assert dialog.space.panel.task and dialog._translation_progress.isVisible()
        dialog.close()
        flush(app)
    check_pdf_progress(pdf, result)
    check_pdf_rotation(pdf)
    check_deskew_zoom(image, result)
    check_text_rotation()
    settings.clear()
    check_paste(image, png, pdf, wrong, bad)
    check_recent(folder, png, pdf)
    settings.setValue("workbench/hideSource", "yes")
    with patch("PySide6.QtWidgets.QFileDialog.getOpenFileNames", return_value=([], "")) as choose:
        dialog = open_document()
        choose.assert_not_called()
        assert windows() == {dialog} and not dialog.pages and not controller._active
        dialog.resize(1120, 640)
        capture(dialog, "empty")
        assert not dialog.space.image_tools.isEnabled()
        upload = dialog._upload
        check_upload_corners(upload)
        assert (upload.geometry().center() - upload.parentWidget().rect().center()).manhattanLength() <= 2
        center = upload.mapTo(dialog.space.waiting, upload.rect().center())
        assert (center - dialog.space.waiting.rect().center()).manhattanLength() <= 2
        with patch("settings.dialog.get_settings", return_value=settings):
            gear = button(dialog, "设置 · 右键置顶")
            top_click(gear)
            preferences = SettingsDialog._standalone
            assert preferences.isVisible() and not preferences.isModal()
            top_click(gear)
            assert SettingsDialog._standalone is preferences
            preferences.close()
            # 离屏平台不会自动把键盘焦点还给前一个独立窗口。
            dialog.activateWindow()
            flush(app)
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
        assert dialog.mode == "text"
        dialog.set_mode("table")
        assert settings.value("document/open_dir") == str(folder)
        assert recent_paths() == [pdf]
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
        assert new.width() >= new.sizeHint().width()
        dialog.resize(1120, 640)
        capture(dialog, "loaded")
        check_editor_paste(dialog, png)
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
            assert recent_paths() == [png, pdf]
            assert other.parent() is None and other.mode == "text", method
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
        paste_text(editor, png)
        editor.undo()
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
        assert recent_paths() == [pdf, png]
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
        assert direct._progress.isHidden()
        assert recent_paths() == [png]
        assert wrong.name in skipped.call_args.args[2]
        direct.close()
    check_image_entries(image, result, png)


def check_pin_layer(image, records):
    from pin import PinWindow

    pixmap = QPixmap.fromImage(image)
    source = PinWindow(pixmap, document=OCRDocument(records, image))
    reference = PinWindow(pixmap)
    for pin in (source, reference):
        pin._allow_close = True
        pin.show()
    flush(app)
    original = source.winId(), source.geometry(), source.state()
    for open_workbench in (source._recognize_table, source._recognize):
        open_workbench()
        dialog, = windows()
        for focus in (dialog, reference, source, dialog):
            focus.activateWindow()
            flush(app)
            assert app.activeWindow() is focus
            assert not source.windowFlags() & Qt.WindowStaysOnTopHint
            assert reference.windowFlags() & Qt.WindowStaysOnTopHint
            assert (source.winId(), source.geometry(), source.state()) == original
        dialog.close()
        assert not windows() and source.windowFlags() & Qt.WindowStaysOnTopHint
    source._recognize()
    first, = windows()
    source._recognize_table()
    second, = windows() - {first}
    first.close()
    assert windows() == {second} and not source.windowFlags() & Qt.WindowStaysOnTopHint
    second.showMinimized()
    flush(app)
    assert second.isMinimized() and not source.windowFlags() & Qt.WindowStaysOnTopHint
    second.close()
    assert not windows() and source.windowFlags() & Qt.WindowStaysOnTopHint
    source._recognize()
    dialog, = windows()
    QTest.keyClick(source, Qt.Key_T)
    assert source.windowFlags() & Qt.WindowStaysOnTopHint
    assert (source.winId(), source.geometry(), source.state()) == original
    QTest.keyClick(source, Qt.Key_T)
    assert not source.windowFlags() & Qt.WindowStaysOnTopHint
    dialog.close()
    assert not windows() and not source.windowFlags() & Qt.WindowStaysOnTopHint
    source.set_topmost(False)
    source._recognize_table()
    dialog, = windows()
    dialog.close()
    assert not windows() and not source.windowFlags() & Qt.WindowStaysOnTopHint
    source.close()
    reference.close()
    wait(app, lambda: not isValid(source) and not isValid(reference), "贴图未关闭")


def check_image_entries(image, result, png):
    from annotate import AnnotationWindow
    from pin import PinWindow

    settings.setValue("window/ocr_topmost", True)
    settings.setValue("window/table_topmost", False)
    records = sample()[1]
    check_pin_layer(image, records)
    pixmap = QPixmap.fromImage(image)
    for entry in ("截图", "贴图", "浮卡", "纯文字"):
        controller._service.requested.emit.reset_mock()
        if entry == "纯文字":
            dialog = open_text_workbench(OCRDocument(records))
            dialog.show()
        elif entry == "贴图":
            pin = PinWindow(pixmap, document=OCRDocument(records, image))
            pin._recognize_table()
            pin._allow_close = True
            pin.close()
        else:
            window = AnnotationWindow(pixmap, QPoint())
            window.show()
            flush(app)
            if entry == "截图":
                QTest.keyClick(window._canvas, Qt.Key_T)
            else:
                rendered = window._render()
                assert window._ocr.adopt_document(OCRDocument(records, rendered), rendered)
                window._toolbar._open_workbench.click()
            assert not window.isVisible()
        dialog, = windows()
        dialog.resize(1120, 640)
        dialog.activateWindow()
        flush(app)
        if entry == "贴图":
            assert dialog.mode == "table" and dialog._mode_bar.button("table").isChecked()
            dialog.set_mode("text")
            flush(app)
        assert dialog.mode == "text" and dialog._mode_bar.button("text").isChecked()
        assert dialog._pin.isChecked() == (entry in ("浮卡", "纯文字"))
        pending = controller._active.get(dialog)
        if entry == "纯文字":
            assert pending is None and not dialog.space.switches.button("source").isEnabled()
            assert "不含原图" in dialog._mode_bar.button("table").toolTip()
        else:
            assert pending and pending.dialog is dialog
            controller._service.requested.emit.assert_called_once_with(pending)
            if entry == "截图":
                assert dialog.space.waiting.image == pending.image
                controller._Service._recognized(None, pending, records)
                capture(dialog, "capture")
            top_click(dialog.space.switches.button("source"))
            flush(app)
            assert "source" not in dialog.space.cards
        editor = dialog.text_pane._text
        original = editor.toPlainText()
        # 贴图或截图已关闭，编辑共享草稿不能再调用已销毁窗口的信号。
        with patch.object(sys, "excepthook") as errors:
            editor.insertPlainText("人工修改")
            errors.assert_not_called()
        draft = editor.toPlainText()
        for method in ("click", "key", "drop"):
            dialog.activateWindow()
            editor.setFocus()
            flush(app)
            with patch("table.controller.QFileDialog.getOpenFileNames", return_value=([str(png)], "")):
                if method == "click":
                    top_click(button(dialog, "打开文件"))
                elif method == "key":
                    QTest.keyClick(editor, Qt.Key_O, Qt.ControlModifier)
                else:
                    drop(editor.viewport(), [png], "松开以在新窗口打开")
            other, = windows() - {dialog}
            assert other.mode == "text" and other.parent() is None and other in controller._active
            assert Path(other.pages[0].source).samefile(png)
            assert editor.toPlainText() == draft and editor.document().isUndoAvailable()
            assert controller._active.get(dialog) is pending and (not pending or not pending.cancelled)
            other.close()
            assert windows() == {dialog}
        if entry == "截图":
            controller._Service._finished(None, pending, (result.tokens, (result,)), "")
            assert dialog.mode == "text" and dialog._review is not None
            dialog.activateWindow()
            flush(app)
            assert dialog.text_pane._text is editor
            editor.setFocus()
            QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
            assert editor.toPlainText() == original
            QTest.keyClick(editor, Qt.Key_Y, Qt.ControlModifier)
            assert editor.toPlainText() == draft
            QTest.keyClick(dialog, Qt.Key_Tab, Qt.ControlModifier)
            flush(app)
            assert dialog.mode == "table"
            check_editor_paste(dialog, png)
        dialog.close()
        settings.remove("workbench/hideSource")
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
                app.aboutToQuit.emit()
                flush(app)
                # 离屏剪贴板持有 Python 创建的 QMimeData，晚于解释器销毁时会崩溃。
                app.clipboard().clear()
    print("PASS 文档入口、剪贴板与编辑焦点、最近打开、跨窗任务隔离、PDF 释放、顶栏命中和明暗渲染", output)
