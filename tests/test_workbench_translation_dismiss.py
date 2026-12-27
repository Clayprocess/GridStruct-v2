"""真实卡头点击；在提交边界挂起模型，精确控制迟到的增量与完成信号。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QTimer
from PySide6.QtTest import QSignalSpy, QTest

from table.layout import PageLayout, TableBlock, TextBlock
from table.model import GridSpec, Rect, TableCell, TableDocument
from tools.check_recognition_workbench import close, flush, ready_dialog, wait
from tools.check_spatial_cards import top_click


@pytest.fixture
def desk(qapp, light_theme, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: True)
    tasks = []
    monkeypatch.setattr("ui.translation_preview._Session.submit", lambda session, task: tasks.append(task))
    dialog = ready_dialog(qapp, pages=2)
    dialog.resize(1440, 760)
    yield dialog, tasks
    close(qapp, dialog)


def document(dialog, rows, running):
    grid = GridSpec(tuple(range(0, (rows + 1) * 10, 10)), tuple(range(0, 801, 100)))
    cells = tuple(tuple(TableCell("125.00") for _ in range(8)) for _ in range(rows))
    table = TableDocument(grid, cells)
    if running:
        table = table.with_cells({(0, 0): TableCell("Total amount"), (0, 1): TableCell("Invoice date")})
    block = TableBlock(Rect(0, 0, 800, rows * 10), dialog._review.region_id, (), table)
    dialog.set_mode("text")
    dialog._show_text_page(chosen_layout=PageLayout("page", (), (1200, 800), (block,), (), ()))
    return dialog.text_pane.body.views[0]


class ParentChanges(QObject):
    def __init__(self):
        super().__init__()
        self.changes = []

    def eventFilter(self, obj, event):
        if event.type() == QEvent.ParentChange:
            self.changes.append(obj)
        return False


@pytest.mark.parametrize("mode", ["document", "table"])
@pytest.mark.parametrize("running", [True, False])
def test_close_discards_without_moving_header(desk, qapp, mode, running):
    dialog, tasks = desk
    if mode == "document":
        document(dialog, 70, running)
    else:
        dialog._table.item(0, 0).setText("Total amount" if running else "100")
        dialog._table.item(1, 0).setText("Invoice date" if running else "200")
    flush(qapp)
    space = dialog.space
    top_click(space.switches.button("reference"))
    flush(qapp)
    panel = space.panel
    assert bool(panel.task) == running
    watch = ParentChanges()
    for control in (panel.collapse, panel.direction, panel.title):
        control.installEventFilter(watch)
    table = panel.output.views[0] if mode == "document" else panel.output
    writes, states = QSignalSpy(table.cellChanged), QSignalSpy(panel.changed)
    emitted = QSignalSpy(panel._stream.text)
    if running:
        tasks[0].streamed.emit(0, "不应补吐的缓冲" * 100)
    top_click(panel.collapse)
    assert space.panel is space.link is None
    assert not watch.changes
    assert emitted.count() == writes.count() == states.count() == 0
    assert not dialog._translation_progress.isVisible()
    if running:
        assert tasks[0].cancel.is_set()
        dialog.translate()
        new = space.panel
        tasks[0].streamed.emit(0, "过期")
        tasks[0].updated.emit(0, "过期", "已翻译", False)
        tasks[0].finished.emit("已完成", True)
        flush(qapp)
        assert len(tasks) == 2 and new.task is tasks[1] and new.completed == 0


@pytest.mark.parametrize("running", [True, False])
def test_only_measure_changed_column_widths(desk, qapp, running):
    dialog, _ = desk
    view = document(dialog, 200, running)
    flush(qapp)
    minimum = dialog.minimumWidth()
    dialog.translate()
    flush(qapp)
    assert dialog.minimumWidth() > minimum and view.horizontalScrollBar().maximum() > 0
    with patch.object(view, "resizeRowsToContents", wraps=view.resizeRowsToContents) as measure:
        QTest.mouseClick(dialog.space.panel.collapse, Qt.LeftButton)
        assert dialog.minimumWidth() == minimum and measure.call_count == 0
        flush(qapp)
        assert view.horizontalScrollBar().maximum() == 0
        assert measure.call_count == 1
        measure.reset_mock()
        view.setFixedHeight(view.height() + 10)
        flush(qapp)
        assert measure.call_count == 0
        before = view.rowHeight(1)
        block = dialog.text_pane.layout_page.blocks[0]
        view.load(block.document.with_cell(1, 1, TableCell("长内容\n换行\n第三行")))
        flush(qapp)
        assert view.rowHeight(1) > before and measure.call_count == 1


@pytest.mark.parametrize("mode", ["document", "table"])
def test_queued_next_and_late_finish_cannot_cross_pages(desk, qapp, mode):
    dialog, tasks = desk
    if mode == "document":
        document(dialog, 70, True)
    else:
        dialog._table.item(0, 0).setText("Total amount")
        dialog._table.item(1, 0).setText("Invoice date")
    dialog.translate()
    flush(qapp)
    space = dialog.space
    beats = []
    for i in range(3):
        old = tasks[-1]
        if i == 0:
            # 已完成第一格，但切到下一格的零时器还未执行。
            old.updated.emit(0, "合计", "已翻译", False)
            old.finished.emit("已完成", True)
        QTest.mouseClick(space.panel.collapse, Qt.LeftButton)
        assert space.panel is None and old.cancel.is_set()
        dialog.translate()
        assert space.panel.task is tasks[-1] and tasks[-1] is not old
        if i:
            old.streamed.emit(0, "旧页")
            old.finished.emit("已完成", True)
        QTimer.singleShot(0, lambda: beats.append(True))
        flush(qapp)
        assert len(beats) == i + 1 and len(tasks) == i + 2
        assert tasks[-1].texts == ("Invoice date",)
    pending = tasks[-1]
    dialog.show_page(1)
    assert space.panel is None and pending.cancel.is_set()
    dialog.translate()
    current = space.panel
    pending.updated.emit(0, "过期", "已翻译", False)
    pending.finished.emit("已完成", True)
    flush(qapp)
    assert space.panel is current and current.completed == 0


def test_fold_keeps_stream_and_stop_preserves_received_text(desk, qapp):
    dialog, tasks = desk
    document(dialog, 70, True)
    dialog.translate()
    flush(qapp)
    panel = dialog.space.panel
    QTest.keyClick(dialog, Qt.Key_3, Qt.ControlModifier)
    assert not panel.isVisible() and not tasks[0].cancel.is_set()
    tasks[0].streamed.emit(0, "已收到")
    dialog.space.switches.button("reference").click()
    assert dialog.space.panel is panel and panel.isVisible()
    QTest.mouseClick(panel.cancel, Qt.LeftButton)
    assert tasks[0].cancel.is_set() and "已取消" in panel.status.text()
    assert panel.output.views[0].item(0, 0).text() == "已收到"


def test_long_document_releases_editors_between_turns(desk, qapp):
    dialog, tasks = desk
    dialog.set_mode("text")
    blocks = tuple(TextBlock("body", Rect(0, y, 800, y + 5), (), "Invoice date") for y in range(0, 720, 6))
    dialog._show_text_page(chosen_layout=PageLayout("page", (), (1200, 800), blocks, (), ()))
    dialog.translate()
    flush(qapp)
    panel = dialog.space.panel
    released = QSignalSpy(panel.destroyed)
    beats = []
    # 第一次子树销毁后，下一轮事件必须有机会处理其他输入。
    for editor in panel.output.views:
        editor.destroyed.connect(lambda: QTimer.singleShot(0, lambda: beats.append(released.count())))
    top_click(panel.collapse)
    dialog.text_pane.body.views[0].setPlainText("Edited source")
    wait(qapp, lambda: released.count() and beats, "译文编辑器没有释放")
    assert 0 in beats and len(tasks) == 1
