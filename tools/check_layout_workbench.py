"""匿名分栏双表，覆盖编辑打断、翻译迟到、缓存与整窗渲染。"""

from dataclasses import replace
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QImage, QInputMethodEvent, QPainter, QPen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from ocr import OCRDocument, OCRResult
from styles import apply_theme, tokens as T
from table import ColumnGroup, TableBlock, TableDialog, open_text_workbench
from table.analysis import analyze
from table.pages import ImagePage
from tools.check_document_workbench import check_footers
from tools.check_recognition_workbench import flush, wait
from ui import AppToast


def sample():
    image = QImage(970, 1060, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = []
    with QPainter(image) as painter:
        def word(text, x, y, w, h=26):
            font = QFont("Arial")
            font.setPixelSize(round(.76 * h))
            painter.setFont(font)
            rect = QRect(x, y, w, h)
            painter.setPen(QColor(T.LIGHT["foreground"]))
            painter.drawText(rect, Qt.AlignVCenter, text)
            records.append(OCRResult(rect, text, .99))

        word("Field Notes", 54, 55, 325, 62)
        word("Garden Studio", 450, 65, 235)
        word("West Avenue", 450, 98, 235)
        word("North District", 450, 131, 235)
        word("Report A", 770, 42, 136)
        for top, title, item in [(264, "Spring collection", "Paper lanterns"),
                                 (632, "Autumn collection", "Glass vases")]:
            word(title, 54, top - 60, 570)
            for r, row in enumerate([("Item name", "Unit count", "Delivery date"),
                                     (item, "0034", "2026-06-07"),
                                     ("Plant pots", "0012", "Next week")]):
                for c, text in enumerate(row):
                    x, y = 54 + 286 * c, top + 78 * r
                    painter.setPen(QPen(QColor(T.LIGHT["foreground"]), 2))
                    painter.drawRect(x, y, 286, 78)
                    word(text, x + 14, y + 24, 250)
        word("Please check the delivery dates.", 54, 930, 625)
    return ImagePage(image, tuple(records))


def check(app, folder, mode):
    apply_theme(app, mode)
    page = sample()
    dialog = TableDialog([page, sample()])
    dialog.resize(1470, 832)
    dialog.show()
    dialog.activateWindow()
    dialog.apply_analysis(*analyze(page.image, page.results))
    assert dialog.mode == "text"
    flush(app)
    pane = dialog.text_pane
    assert isinstance(pane.layout_page.blocks[0], ColumnGroup)
    blocks = list(pane.layout_page.reading_order())
    tables = [i for i, block in enumerate(blocks) if isinstance(block, TableBlock)]
    assert len(tables) == 2
    # 内嵌表没有表头，Qt 只绘制右边线和下边线，四边和内部都要清晰。
    grid = pane.body.views[tables[0]]
    shot = grid.grab().toImage()
    line = QColor(T.THEMES[mode]["table_grid"])
    for x, y in ((0, 8), (8, 0), (shot.width() - 1, 8), (8, shot.height() - 1)):
        assert shot.pixelColor(x, y) == line
    cells = grid.viewport().grab().toImage()
    # 取一条逻辑像素线的中心，避开分数缩放时的半像素边缘。
    boundary = int((grid.columnWidth(0) - .5) * cells.devicePixelRatio())
    assert cells.pixelColor(boundary, 8) == line
    editor = pane.body.views[0]
    assert pane.status.font().pixelSize() < editor.font().pixelSize()
    editor.setFocus()
    app.sendEvent(editor, QInputMethodEvent("test", []))
    dialog.set_mode("table")
    assert dialog.mode == "text"
    app.sendEvent(editor, QInputMethodEvent())
    editor.setPlainText("Field guide")
    pane.markdown.click()
    assert "# Field guide" in app.clipboard().text()
    assert "0034" in app.clipboard().text()
    path = folder / f"{mode}.txt"
    settings = QSettings(str(folder / "export.ini"), QSettings.IniFormat)
    settings.setValue("table/export_dir", str(folder / "previous"))
    copied = app.clipboard().text()
    with patch.object(dialog.space, "settings", settings), \
            patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")) as choose, \
            patch("table.dialog.show_toast"):
        QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
        suggested = Path(choose.call_args.args[2])
        assert suggested.parent == folder / "previous" and suggested.match("识别文字_*.txt")
        assert settings.value("table/export_dir") == str(folder)
        assert app.clipboard().text() == copied
    text = path.read_text(encoding="utf-8")
    assert "Field guide\n\n" in text
    assert "Item name\tUnit count\tDelivery date\nPaper lanterns\t0034\t2026-06-07\nPlant pots\t0012\tNext week" in text

    def capture(name):
        flush(app)
        path = folder / f"{mode}-{dialog.devicePixelRatioF():g}-{name}.png"
        image = dialog.grab()
        assert image.save(str(path))
        check_footers(dialog, image)

    with patch("translation.is_installed", return_value=True), patch("ui.translation_preview._Session.submit"):
        QTest.keyClick(editor, Qt.Key_3, Qt.ControlModifier)
        panel = dialog.space.panel
        assert panel.isVisible() and panel.task
        stale = panel.task
        dialog.show_page(1)
        stale.updated.emit(0, "过期", "", False)
        stale.finished.emit("", True)
        assert stale.cancel.is_set() and dialog.space.panel is None
        dialog.show_page(0)
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        calls = []

        def translate(text, *args, on_delta, **kwargs):
            calls.append(text)
            result = {"Field guide": "田野指南", "Report A": "报告 A",
                      "Spring collection": "春季系列", "Autumn collection": "秋季系列",
                      "Paper lanterns": "纸灯笼", "Glass vases": "玻璃花瓶", "Plant pots": "盆栽",
                      "Item name": "品名", "Unit count": "数量", "Delivery date": "交付日期",
                      "Please check the delivery dates.": "请核对交付日期。"}.get(text, "花园工作室\n西大道\n北区")
            on_delta(result)
            return result

        def finish():
            while panel.task:
                task = panel.task
                task.execute()
                wait(app, lambda: panel.task is not task, "翻译队列未前进")
                if panel.completed == 4 and panel.task:
                    QTest.qWait(400)
                    assert panel.output.views[0].toPlainText() == "田野指南"
                    assert panel.status.text() == "翻译中 4/18 段", panel.status.text()
                    assert panel._waiting.isHidden()
                    capture("translating")

        with patch("translation.TranslationClient.translate", side_effect=translate):
            finish()
            assert not any(c[0].isdigit() for c in calls)
            panel.markdown.click()
            assert "纸灯笼" in app.clipboard().text() and "0034" in app.clipboard().text()
            calls.clear()
            editor.setPlainText("New guide")
            wait(app, lambda: panel.task is not None, "编辑后未重译")
            finish()
            assert calls == ["New guide"], calls
            editor.setPlainText("Field guide")
            wait(app, panel.markdown.isVisible, "缓存未命中")
            assert calls == ["New guide"]
        QTest.mouseClick(panel.output.views[tables[0]].viewport(), Qt.LeftButton)
        assert pane.body.active == tables[0] and pane._document.focused_ids
        assert panel.status.font().pixelSize() < panel.output.views[tables[0]].font().pixelSize()
        capture("document")
        with TemporaryDirectory() as tmp:
            txt = Path(tmp) / "document.txt"
            with patch.object(dialog.space, "settings", settings), \
                    patch("PySide6.QtWidgets.QFileDialog.getSaveFileName", return_value=(str(txt), "")) as choose:
                QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
                assert Path(choose.call_args.args[2]).parent == folder
            text = txt.read_text(encoding="utf-8")
            assert "Field guide" in text and "0034" in text
            notice, = [w for w in app.topLevelWidgets() if isinstance(w, AppToast)
                       and w.isVisible() and w.findChild(QPushButton)]
            button = notice.findChild(QPushButton)
            assert button.text() == "复制路径"
            QTest.mouseClick(button, Qt.LeftButton)
            assert app.clipboard().text() == str(txt) and not notice.isVisible()
        # 离屏平台关闭可点击的 Tool 后没有活动窗口，QTest 不会像系统点击那样激活工作台。
        dialog.activateWindow()
        flush(app)
        pane._document.focus([blocks[0].sources[0].item_id])
        assert pane.body.active == panel.output.active == 0
        editor.selectAll()
        QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier)
        assert app.clipboard().text() == "Field guide"
        QTest.mouseClick(pane.body.views[tables[1]].viewport(), Qt.LeftButton)
        assert dialog.mode == "table" and dialog._state.current == 1
        assert dialog._status.font().pixelSize() < T.GEMINI_METRICS["bodySize"]
        capture("table")
        dialog._table.item(1, 0).setText("Revised")
        QTest.keyClick(dialog._table, Qt.Key_Tab, Qt.ControlModifier)
        flush(app)
        pane._copy.click()
        assert "Revised" in app.clipboard().text() and "Field guide" in app.clipboard().text()
        dialog.set_mode("table")
        dialog._undo()
        dialog.set_mode("text")
        dialog.text_pane._copy.click()
        assert "Revised" not in app.clipboard().text()
    dialog.close()
    flush(app)


def check_sources(app, folder, mode):
    apply_theme(app, mode)
    page = sample()
    # 单字窄框属于原行，真正的竖排旁注仍须单列并提示复核。
    page.results += (OCRResult(QRect(697, 930, 3, 26), "|", .99),
                     OCRResult(QRect(720, 930, 130, 26), "April", .99),
                     OCRResult(QRect(923, 900, 16, 96), "待校对", .99))
    pages = [replace(page, results=tuple(replace(r, pdf_text=i < count)
                                         for i, r in enumerate(page.results)))
             for count in (0, len(page.results), len(page.results)-1)]
    dialog = TableDialog(pages)
    dialog.resize(1120, 640)
    dialog.show()
    with patch("translation.is_installed", return_value=True), patch("ui.translation_preview._Session.submit"):
        for index, (item, label) in enumerate(zip(pages, ("图像识别", "PDF 文字层", "PDF 文字层 + 局部识别"))):
            dialog.apply_analysis(*analyze(item.image, item.results), page=index)
            dialog.show_page(index)
            for view in ("table", "text"):
                dialog.set_mode(view)
                if not dialog.space.panel:
                    dialog.space.switches.button("reference").click()
                flush(app)
                assert len(dialog.space.cards) == 3 and dialog.size().toTuple() == (1120, 640)
                source = dialog._text_source
                assert source.isVisible() and source.text() == label
                assert source.width() >= source.fontMetrics().horizontalAdvance(label), (
                    view, label, source.width(), source.fontMetrics().horizontalAdvance(label))
                assert source.font().pixelSize() < T.GEMINI_METRICS["bodySize"]
                if view == "text":
                    layout = dialog.text_pane.layout_page
                    line, note = list(layout.reading_order())[-2:]
                    assert line.text == "Please check the delivery dates. | April"
                    assert note.role == "aside" and note.text == "待校对"
                    assert layout.pending_sources == note.sources
                image = dialog.grab()
                check_footers(dialog, image)
                if index == 2:
                    assert image.save(str(folder / f"{mode}-{dialog.devicePixelRatioF():g}-{view}-source.png"))
    dialog.close()
    flush(app)


def check_conflict(app):
    page = sample()
    shared = OCRDocument(page.results, page.image)
    draft = shared.text().replace("Paper lanterns", "Read carefully")
    shared.set_draft(draft)
    dialog = TableDialog([page], text_document=shared, initial_mode="table")
    dialog.apply_analysis(*analyze(page.image, page.results))
    dialog.show()
    dialog.set_mode("text")
    flush(app)
    assert dialog._resolve.isVisible()
    dialog.resize(760, 500)
    dialog._page_count.setText("识别中 12/120 页")
    dialog._page_count.show()
    flush(app)
    check_footers(dialog, dialog.grab())
    assert dialog._resolve.width() >= dialog._resolve.sizeHint().width()
    assert dialog.text_pane._status.width() > 0
    dialog._page_count.hide()
    with patch("table.dialog.ask_confirmation", return_value=False):
        dialog._resolve.click()
        assert shared.draft == draft
    with patch("table.dialog.ask_confirmation", return_value=True):
        dialog._resolve.click()
        assert shared.draft is None
    dialog.text_pane.body.views[0].setPlainText("New heading")
    assert "New heading" in shared.text()
    shared.set_draft(draft)
    assert dialog.text_pane._text.toPlainText() == draft
    dialog.close()
    flush(app)


def check_shared_projection(app):
    page = sample()
    shared = OCRDocument(page.results, page.image)
    dialog = TableDialog([page], text_document=shared, initial_mode="table")
    dialog.apply_analysis(*analyze(page.image, page.results))
    dialog.show()
    dialog.set_mode("text")
    dialog.text_pane.body.views[0].setPlainText("New heading")
    before = shared.draft
    assert "New heading" in before and "Paper lanterns" in before
    dialog.set_mode("table")
    dialog._table.item(1, 0).setText("Revised")
    dialog.set_mode("text")
    dialog.text_pane._copy.click()
    assert shared.draft == before.replace("Paper lanterns", "Revised")
    assert "Revised" in app.clipboard().text()
    reopened = open_text_workbench(shared)
    assert "Revised" in reopened.text_pane._text.toPlainText()
    dialog.set_mode("table")
    dialog._undo()
    dialog.set_mode("text")
    assert shared.draft == before
    assert "Paper lanterns" in reopened.text_pane._text.toPlainText()
    reopened.close()
    flush(app)
    dialog.set_mode("table")
    dialog._redo()
    draft = shared.recognized_text().replace("Paper lanterns", "External change")
    shared.set_draft(draft)
    dialog.set_mode("text")
    assert shared.draft == draft and dialog._resolve.isVisible()
    assert dialog.text_pane._text.toPlainText() == draft
    dialog.close()
    flush(app)


def check_queue(app):
    page = sample()
    page.image.fill(QColor(T.PAPER_BACKGROUND))
    page.results = (page.results[0], page.results[-1])
    dialog = TableDialog([page], initial_mode="text")
    dialog.show()
    dialog.activateWindow()
    flush(app)
    editor = dialog.text_pane._text
    editor.setFocus()
    app.sendEvent(editor, QInputMethodEvent("test", []))
    assert dialog.space.composing
    dialog.apply_analysis(*analyze(page.image, page.results))
    assert dialog.text_pane._text is editor
    app.sendEvent(editor, QInputMethodEvent())
    flush(app)
    pane = dialog.text_pane
    with patch("translation.is_installed", return_value=True), patch(
            "translation.TranslationClient.translate", return_value="译文") as model:
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        wait(app, lambda: panel.task is None, "后台队列未完成")
        assert model.call_count == 2
        pane.body.views[1].setPlainText("Revised text")
        wait(app, panel.copy.isEnabled, "单栏修改未重译")
        assert model.call_count == 3 and model.call_args.args[0] == "Revised text"
        panel.copy.click()
        assert app.clipboard().text() == "译文\n\n译文"
    dialog.set_mode("table")
    dialog._review.edit(0, 0, "Verified")
    dialog.set_mode("text")
    assert dialog._include.isVisible()
    dialog._include.click()
    assert dialog._resolve.isVisible()
    with patch("table.dialog.ask_confirmation", return_value=True):
        dialog._resolve.click()
    dialog.text_pane._copy.click()
    assert "Verified" in app.clipboard().text()
    dialog.close()
    flush(app)


if __name__ == "__main__":
    app = QApplication([])
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    for mode in ("light", "dark"):
        check(app, folder, mode)
        check_sources(app, folder, mode)
    check_conflict(app)
    check_shared_projection(app)
    check_queue(app)
    app.aboutToQuit.emit()
    # 离屏剪贴板最后持有 Python 创建的 QMimeData，须在解释器退出前释放。
    app.clipboard().clear()
    print("PASS 分栏双表、草稿冲突、翻页迟到、单栏增量重译、复制与表格回写", folder)
