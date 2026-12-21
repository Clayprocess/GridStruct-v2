"""离屏点击文档和译文卡，保存框与翻译模型均不离开测试环境。"""

from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QInputMethodEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QTextEdit

from ocr import OCRDocument
from table import TableBlock, TableDialog, TextBlock, controller, open_document, open_table, open_text_workbench
from table.analysis import analyze
from tools.check_layout_workbench import sample
from tools.check_recognition_workbench import flush, wait


@pytest.fixture
def pages(qapp, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("table.analysis.SlanetPlus.suggest_grid", lambda self, pixels, **_kw: None)
    monkeypatch.setattr("table.dialog.show_message", Mock())
    monkeypatch.setattr("table.dialog.show_toast", Mock())
    # 无字体的离屏 Qt 会把大标题画成连排方框，误检为第三张表。
    # 样本已有完整 OCR 文字和坐标，图像只需绘制真实表线。
    with patch.object(QPainter, "drawText"):
        return sample(), sample()


@pytest.fixture
def workbench(qapp, tmp_path, pages):
    first, second = pages
    dialog = TableDialog([first, second])
    dialog._word_path = Mock(return_value=str(tmp_path / "result.docx"))
    # 覆盖三卡窄窗。
    dialog.resize(1080, 780)
    dialog.show()
    dialog.activateWindow()
    dialog.apply_analysis(*analyze(first.image, first.results))
    flush(qapp)
    assert len(dialog._state.tables) == 2
    yield dialog
    dialog.close()
    flush(qapp)


def exported_text(tmp_path):
    with ZipFile(tmp_path / "result.docx") as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    return [t.text for t in root.findall(".//{*}t")]


def title_editor(pane):
    first = next(pane.layout_page.reading_order())
    assert isinstance(first, TextBlock) and first.role == "heading" and first.text == "Field Notes"
    editor = pane.body.views[0]
    assert isinstance(editor, QTextEdit) and editor.toPlainText() == first.text
    return editor


def test_close_workbench_keeps_recording_screens(qapp, tmp_path, monkeypatch):
    from capture import ScreenManager

    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    # 先启动截图，再让工作台按屏幕自动定尺寸，关闭后录屏仍要使用原来的屏幕对象。
    screens = ScreenManager.instance().screens
    before = [screen.geometry() for screen in screens]
    dialog = open_document()
    dialog.close()
    flush(qapp)
    assert [screen.geometry() for screen in screens] == before


@pytest.mark.parametrize("entry", ["file", "capture", "draft", "redo"])
def test_analysis_preserves_full_text_history(pages, qapp, tmp_path, monkeypatch, entry):
    monkeypatch.setattr(controller, "_service", Mock())
    page, other = pages
    if entry == "file":
        paths = [str(tmp_path / f"page{i}.png") for i in range(2)]
        for path in paths:
            assert page.image.save(path)
        dialog = open_document(paths=paths)
        controller._Service._recognized(None, controller._active[dialog], page.results)
    elif entry == "draft":
        document = OCRDocument(page.results, page.image)
        document.set_draft(document.text().replace("Field Notes", "Old Notes"))
        dialog = open_text_workbench(document)
        dialog.show()
    else:
        dialog = open_table(page.image, page.results)
    try:
        dialog.resize(1100, 720)
        dialog.activateWindow()
        flush(qapp)
        pane = dialog.text_pane
        editor = pane._text
        editor.setFocus()
        original = editor.toPlainText()
        cursor = editor.document().find("Old Notes" if entry == "draft" else "Field Notes")
        cursor.setPosition(cursor.selectionStart())
        editor.setTextCursor(cursor)
        QTest.keyClicks(editor, "NEW ")
        changed = editor.toPlainText()
        assert "NEW " in changed and editor.document().isUndoAvailable()
        if entry == "redo":
            QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
            assert pane._document.draft is None and editor.document().isRedoAvailable()
        controller._Service._finished(None, controller._active[dialog], analyze(page.image, page.results), "")
        flush(qapp)
        assert dialog.text_pane is pane and editor.hasFocus()
        assert len(dialog._state.tables) == 2
        if entry != "redo":
            QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
        assert editor.toPlainText() == original
        QTest.keyClick(editor, Qt.Key_Y, Qt.ControlModifier)
        assert editor.toPlainText() == pane._document.text() == changed

        QTest.keyClick(editor, Qt.Key_Tab, Qt.ControlModifier)
        assert dialog.mode == "table" and dialog._table.item(1, 1).text() == "0034"
        dialog._table.item(1, 1).setText("000987")
        dialog.set_mode("text")
        assert dialog.text_pane is pane and editor.document().isUndoAvailable()
        dialog._word_path = Mock(return_value=str(tmp_path / "result.docx"))
        assert pane.word.isVisible()
        with patch.object(dialog, "_choose_export", return_value="wait"):
            pane.word.click()
        if entry == "file":
            request = controller._active[dialog]
            controller._Service._recognized(None, request, other.results)
            controller._Service._finished(None, request, analyze(other.image, other.results), "")
        texts = exported_text(tmp_path)
        assert texts[0] == ("NEW Old Notes" if entry == "draft" else "NEW Field Notes")
        assert texts.count("000987") == 1
        assert texts.count("0034") == (3 if entry == "file" else 1)
        with patch("table.dialog.ask_confirmation", return_value=False):
            dialog._resolve.click()
        assert dialog.text_pane is pane and editor.document().isUndoAvailable()
        with patch("table.dialog.ask_confirmation", return_value=True):
            dialog._resolve.click()
        flush(qapp)
        layout = dialog.text_pane
        assert layout.body.views[0].toPlainText() == texts[0]
        blocks = list(layout.layout_page.reading_order())
        second = [i for i, block in enumerate(blocks) if isinstance(block, TableBlock)][1]
        QTest.mouseClick(layout.body.views[second].viewport(), Qt.LeftButton)
        assert dialog.mode == "table" and dialog._state.current == 1
    finally:
        dialog.close()
        flush(qapp)


def test_whole_document_waits_and_freezes_edits(workbench, qapp, tmp_path):
    from table.dialog import show_toast

    dialog = workbench
    assert dialog.mode == "text"
    dialog.set_mode("table")
    table = dialog._table
    item = table.item(1, 1)
    assert item is not None and item.text() == "0034"
    table.setCurrentItem(item)
    table.focus_table()
    table.editItem(item)
    flush(qapp)
    cell = dialog.cell_editor()
    assert cell is not None
    cell.setPlainText("000987")
    dialog.set_mode("text")
    pane = dialog.text_pane
    with patch.object(dialog, "_choose_export", return_value="cancel"):
        pane.word.click()
    dialog._word_path.assert_not_called()
    other = dialog.pages[1]
    dialog.apply_analysis(*analyze(other.image, other.results), page=1)
    editor = title_editor(pane)
    editor.setFocus()
    qapp.sendEvent(editor, QInputMethodEvent("draft", []))
    pane.word.click()
    dialog._word_path.assert_not_called()
    qapp.sendEvent(editor, QInputMethodEvent())
    editor.setPlainText("Before save")
    dialog._word_path.side_effect = lambda scope: editor.setPlainText("Later") or str(tmp_path / "result.docx")
    pane.word.click()
    assert "整份原文" in dialog._word_path.call_args.args[0]
    texts = exported_text(tmp_path)
    assert texts[0] == "Before save" and "Later" not in texts
    assert texts.count("000987") == 1 and texts.count("Field Notes") == 1
    assert "已导出" in show_toast.call_args.args[0]


def test_interrupted_drag_before_exporting_another_page(workbench, tmp_path):
    dialog = workbench
    other = dialog.pages[1]
    dialog.apply_analysis(*analyze(other.image, other.results), page=1)
    dialog.set_mode("text")
    title_editor(dialog.text_pane).setPlainText("Revised title")
    dialog.set_mode("table")
    review = dialog._review
    review.edit(1, 1, "000345")
    grid = review.document.grid.with_moved_line("v", 1, 260)
    dialog._canvas.grid = grid
    dialog._canvas._dragging = ("v", 1)
    dialog._grid_changed(grid, False)
    dialog.show_page(1)
    dialog.set_mode("text")
    dialog.text_pane.word.click()
    assert review._base is None
    texts = exported_text(tmp_path)
    assert texts[0] == "Revised title" and texts.count("000345") == 1
    assert texts.count("0034") == 3


def test_translated_snapshot_and_locked_target(workbench, qapp, tmp_path, monkeypatch):
    from table.dialog import show_message, show_toast

    dialog = workbench
    dialog.set_mode("text")
    pane = dialog.text_pane
    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("ui.translation_preview._Session.submit", Mock())
    monkeypatch.setattr("translation.TranslationClient.translate", Mock(return_value="译文"))
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    assert panel.word.isHidden()
    assert dialog._progress.isHidden()
    meter = dialog._translation_progress
    assert meter.parentWidget() is dialog.space.panes["reference"]
    while panel.task:
        assert meter.isVisible()
        assert meter.accessibleName() == panel.status.text() == f"翻译中 {panel.completed}/{panel.total} 段"
        if panel.completed == 4:
            # 第五段首字尚未到达，等过扫光延迟，首段仍应清晰可见。
            QTest.qWait(400)
            assert meter.accessibleName() == "翻译中 4/18 段"
            assert panel.output.views[0].toPlainText() == "译文"
            assert panel._waiting.isHidden()
        task = panel.task
        task.execute()
        wait(qapp, lambda: panel.task is not task, "离线队列未前进")
    assert not panel.word.isHidden()
    assert meter.isHidden() and panel.status.isHidden()
    panel.markdown.click()
    markdown = qapp.clipboard().text()
    panel.word.click()
    assert "第 1 页译文" == dialog._word_path.call_args.args[0]
    texts = exported_text(tmp_path)
    for value in ("译文", "0034", "0012", "2026-06-07"):
        assert texts.count(value) == markdown.count(value) > 0
    assert "Field Notes" not in texts
    show_toast.reset_mock()
    monkeypatch.setattr("table.docx_export.save", Mock(side_effect=PermissionError("locked")))
    panel.word.click()
    assert show_message.call_args.args[1] == "导出失败"
    show_toast.assert_not_called()
    title_editor(pane).setPlainText("Changed")
    assert panel.word.isHidden()


@pytest.mark.parametrize("choice", ["partial", "wait", "failed"])
def test_export_scope(workbench, tmp_path, choice):
    dialog = workbench
    assert dialog.mode == "text" and dialog._table_pane is None
    if choice == "failed":
        dialog.show_error("识别失败", 1)
        with patch("table.dialog.ask_confirmation", return_value=False) as confirm:
            dialog.text_pane.word.click()
            assert "第 2 页识别失败" in confirm.call_args.args[2]
            dialog._word_path.assert_not_called()
    with patch.object(dialog, "_choose_export", return_value=choice), \
            patch("table.dialog.ask_confirmation", return_value=True):
        dialog.text_pane.word.click()
        if choice == "wait":
            dialog._word_path.assert_not_called()
            other = dialog.pages[1]
            dialog.apply_analysis(*analyze(other.image, other.results), page=1)
    dialog._word_path.assert_called_once()
    assert dialog._table_pane is None
    assert ("部分" in dialog._word_path.call_args.args[0]) == (choice != "wait")
    assert exported_text(tmp_path).count("Field Notes") == (2 if choice == "wait" else 1)


def test_auto_export_waits_for_composition(workbench, qapp, tmp_path):
    dialog = workbench
    dialog.set_mode("text")
    pane = dialog.text_pane
    with patch.object(dialog, "_choose_export", return_value="wait"):
        pane.word.click()
    editor = title_editor(pane)
    editor.setFocus()
    qapp.sendEvent(editor, QInputMethodEvent("draft", []))
    other = dialog.pages[1]
    dialog.apply_analysis(*analyze(other.image, other.results), page=1)
    dialog._word_path.assert_not_called()
    commit = QInputMethodEvent()
    commit.setCommitString("Saved")
    qapp.sendEvent(editor, commit)
    flush(qapp)
    dialog._word_path.assert_called_once()
    assert "Saved" in exported_text(tmp_path)[0]
