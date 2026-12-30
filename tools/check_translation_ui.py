"""三处只读预览共用真实 Qt 事件循环，模拟客户端故意在取消后返回。"""

from contextlib import ExitStack
import faulthandler
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import traceback
import warnings
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QFontDatabase, QKeySequence, QTextCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QPushButton, QTableWidget, QTableWidgetSelectionRange, QToolButton,
)

from table import TableDialog, export
from table.pages import ImagePage
import translation as tr
from settings import SettingsDialog, get_settings
from styles import apply_theme, tokens as T
from tools import check_ocr_capture_card as capture
from tools.check_recognition_workbench import analyzed, ready_dialog, flush, close, sample
from tools.check_translation_package import OfflineInstall
from tools.check_translation_service import WARNINGS, COPYABLE, SKIPPED, TRANSLATABLE
from tools.check_workbench_links import check_table_scroll
from ui import MessageDialog, TranslationPreview

OUTPUT = ROOT / ".scratch" / "translation"


def stage(name):
    # Windows runner 重定向 stdout 后会整段缓冲；即使 Qt 提前退出也要留下最后一步。
    print(f"RUN {name}", file=sys.stderr, flush=True)


def run_case(check, *args):
    stage(check.__name__)
    check(*args)


def wait(app, condition, message):
    # ZIP 校验与管道握手在 Python 工作线程中，轮询期间显式释放 GIL。
    deadline = monotonic() + 20
    while not condition():
        if monotonic() >= deadline:
            stages = [w._package_result.property("text") for w in app.topLevelWidgets()
                      if isinstance(w, SettingsDialog) and w.isVisible()]
            raise AssertionError((message, stages))
        sleep(.01)
        flush(app)


def check_entry():
    from translation import host
    assert host._host_command() == [sys.executable, str(ROOT / "main.py"), "--translation-host"]
    with patch.object(sys, "frozen", True, create=True):
        assert host._host_command() == [str(Path(sys.executable).resolve().parent / "GridStruct-V2.exe"),
                                        "--translation-host"]
    for filename in ("main.py", "document_main.py"):
        code = """
import runpy, sys
from unittest.mock import patch
sys.argv = [sys.argv[1], "--translation-host"]
with patch("translation.run_host", return_value=37) as host:
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except SystemExit as exc:
        assert exc.code == 37
    host.assert_called_once_with()
    assert "PySide6" not in sys.modules
"""
        subprocess.run([sys.executable, "-c", code, filename], cwd=ROOT, check=True, timeout=15)


class Stream:
    def __init__(self):
        self.calls = []
        self.chunks = ("译", "文")
        self.advance = Event()
        self.sent = Event()
        self.finish = Event()
        self.result = "译文"

    def translate(self, text, source, target, cancel, *, on_delta, on_stage):
        self.calls.append((text, source, target, cancel))
        self.sent.clear()
        on_stage("translating")
        on_delta(self.chunks[0])
        while not self.advance.wait(.01) and not cancel.is_set():
            continue
        for chunk in self.chunks[1:]:
            on_delta(chunk)
        self.sent.set()
        while not self.finish.wait(.01) and not cancel.is_set():
            continue
        if cancel.is_set():
            on_delta("迟到")
            return "迟到"
        if self.result == "host-error":
            raise tr.TranslationError("连接中断")
        if isinstance(self.result, tr.TranslationError):
            raise self.result
        return self.result


def preview(owner, button=None):
    client.advance.clear()
    if button is None:
        owner = owner.window()
        button = owner.space.switches.button("reference")
    button.click()
    flush(app)
    panel = next(p for p in owner.findChildren(TranslationPreview) if p.isVisible())
    assert not panel.isWindow() and panel.window() in (owner.window(), getattr(owner, "_toolbar", None))
    assert app.activeModalWidget() is None
    return panel


def copied(panel, text):
    assert panel.copy.isEnabled()
    panel.copy.click()
    assert app.clipboard().text() == text
    if isinstance(panel.output, QTableWidget):
        assert app.clipboard().mimeData().hasHtml()
    app.clipboard().setText("原剪贴板")


def copy_selection(widget, expected):
    widget.setFocus()
    QTest.keySequence(widget, QKeySequence(QKeySequence.Copy))
    assert app.clipboard().text() == expected, app.clipboard().text()
    if isinstance(widget, QTableWidget) and expected != "原剪贴板":
        assert app.clipboard().mimeData().hasHtml()
    app.clipboard().setText("原剪贴板")


def copy_menu(table, expected):
    point = table.visualItemRect(table.currentItem()).center()
    event = QContextMenuEvent(QContextMenuEvent.Mouse, point, table.viewport().mapToGlobal(point))
    app.sendEvent(table.viewport(), event)
    menu = app.activePopupWidget()
    action, = menu.actions()
    assert action.isEnabled()
    action.trigger()
    menu.close()
    assert app.clipboard().text() == expected
    app.clipboard().setText("原剪贴板")


def streaming(panel):
    wait(app, lambda: panel.output.toPlainText() == "译", "未显示首字")
    expected = f"翻译中 0/{panel.total} 段" if panel.spatial else "未完成"
    assert panel.output.isReadOnly() and panel.status.text().startswith(expected)
    copied(panel, "译")
    select(panel.output, 1)
    client.advance.set()
    wait(app, lambda: panel.output.toPlainText() == "译文", "未显示增量")
    assert panel.output.textCursor().selectedText() == "译"
    copy_selection(panel.output, "译")
    copied(panel, "译文")
    return client.calls[-1][-1]


def select(editor, count):
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(count, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)


def check_text():
    dialog = ready_dialog(app, 2)
    dialog.set_mode("text")
    pane = dialog.text_pane
    editor = pane._text
    editor.insertPlainText("hello ")
    select(editor, 5)
    original = pane._document.text(), editor.document().availableUndoSteps()
    panel = preview(pane)
    stopped = streaming(panel)
    themes(dialog, "workbench-text")
    assert panel.mapTo(dialog.space, QPoint()).x() > dialog.space.cards["result"].right()
    assert panel.texts == (editor.toPlainText(),)
    assert client.calls[-1][:3] == (editor.toPlainText().splitlines()[0], "en", "zh")
    panel.direction.set_current_value(("zh", "en"))
    assert stopped.is_set()
    wait(app, lambda: client.calls[-1][1:3] == ("zh", "en"), "未按手选方向重启")
    stop = client.calls[-1][-1]
    wait(app, lambda: panel.output.toPlainText() == "译文", "切换后未生成")
    panel.cancel.click()
    assert stop.is_set()
    QTest.qWait(120)
    copied(panel, "译文")
    assert "未完成" in panel.status.text()
    panel.output.setFocus()
    QTest.keyClick(panel.output, Qt.Key_Escape)
    assert dialog.isVisible() and not panel.isVisible()
    assert (pane._document.text(), editor.document().availableUndoSteps()) == original
    assert editor.textCursor().selectedText() == "hello"
    for interrupt in (lambda: editor.insertPlainText("改"), lambda: dialog.show_page(1),
                      lambda: dialog.set_mode("table"), dialog.close):
        dialog.show_page(0)
        dialog.set_mode("text")
        panel = preview(pane)
        stop = streaming(panel)
        interrupt()
        assert stop.is_set() and not panel.isVisible()
    close(app, dialog)


def check_burst():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("Single paragraph")
    client.chunks = ("首",) + ("段",) * 100 + ("末",)
    full = "".join(client.chunks)
    for action in ("停顿", "取消", "断流", "完成"):
        client.result = "host-error" if action == "断流" else full
        panel = preview(pane)
        output = panel.output
        wait(app, lambda: output.toPlainText() == "首", "首段未立即显示")
        select(output, 1)
        changes = []
        output.document().contentsChange.connect(
            lambda pos, removed, added: changes.append(output.toPlainText()) if removed or added else None)
        client.advance.set()
        assert client.sent.wait(3)
        # 只派发已经排队的跨线程信号，不让定时器提前替取消或结束刷出末段。
        QCoreApplication.sendPostedEvents(panel, QEvent.MetaCall)
        assert not changes, (action, len(changes))
        if action == "停顿":
            wait(app, lambda: output.toPlainText() == full, "停顿后丢失末段")
            panel.cancel.click()
        elif action == "取消":
            panel.cancel.click()
        else:
            client.finish.set()
            wait(app, lambda: panel.task is None, "突发增量后未收尾")
            client.finish.clear()
        if action in ("取消", "断流"):
            assert changes == [full], changes
        else:
            assert 1 < len(changes) < len(client.chunks) and changes[-1] == full, changes
            assert all(b.startswith(a) and len(b) > len(a) for a, b in zip(changes, changes[1:]))
        assert output.textCursor().selectedText() == "首"
        copied(panel, full)
        if action == "取消":
            client.advance.clear()
            panel.retry.click()
            # 已取消任务的迟到输出不能覆盖新的首段。
            wait(app, lambda: output.toPlainText() == "首", "新任务未显示首段")
            QTest.qWait(100)
            assert output.toPlainText() == "首"
        panel.close()
    client.chunks = ("译", "文")
    client.result = "译文"
    close(app, dialog)
    dialog = ready_dialog(app)
    table = dialog._table
    table.item(0, 0).setText("First cell")
    table.item(0, 1).setText("Second cell")
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 0, 1), True)

    def first_then_pause(text, *args, **kwargs):
        if text == "First cell":
            kwargs["on_delta"]("第")
            kwargs["on_delta"]("一")
            return "第一格"
        return client.translate(text, *args, **kwargs)

    with patch.object(tr.TranslationClient, "translate", side_effect=first_then_pause):
        panel = preview(dialog)
        wait(app, lambda: panel.output.entries[1].text() == "译", "第二格未独立刷新")
        client.advance.set()
        wait(app, lambda: panel.output.entries[1].text() == "译文", "第二格丢失尾段")
        panel.cancel.click()
        copied(panel, "第一格\t译文\r\n\t\r\n")
    close(app, dialog)
    print("PASS 突发增量合并，停顿、取消、断流和完成不丢末段，重试与换格隔离")


def check_stream_selection():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("Single paragraph")
    client.chunks = ("  𠀀A\r\nB\u00a0C", "\r\nD  ")
    client.result = "".join(client.chunks).strip()
    for anchor, position in ((2, 9), (9, 2)):
        dialog.session.translation_cache.clear()
        panel = preview(pane)
        output = panel.output
        wait(app, lambda: output.toPlainText() == "  𠀀A\nB C", "未显示含不换行空格的首段")
        cursor = output.textCursor()
        cursor.setPosition(anchor)
        cursor.setPosition(position, QTextCursor.KeepAnchor)
        output.setTextCursor(cursor)
        selected = cursor.selectedText()
        client.advance.set()
        wait(app, lambda: output.toPlainText().endswith("D  "), "未追加跨行增量")
        cursor = output.textCursor()
        assert (cursor.anchor(), cursor.position(), cursor.selectedText()) == (anchor, position, selected)
        client.finish.set()
        wait(app, lambda: panel.task is None, "未清理首尾空白")
        assert output.toPlainText() == "𠀀A\nB C\nD"
        cursor = output.textCursor()
        assert (cursor.anchor(), cursor.position(), cursor.selectedText()) == (anchor - 2, position - 2, selected)
        panel.close()
        client.finish.clear()
    client.chunks = ("译", "文")
    client.result = "译文"
    close(app, dialog)
    print("PASS CRLF、不换行空格、UTF-16 跨行正反选区与首尾清理")


def check_manual_direction():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("123")
    panel = preview(pane)
    wait(app, panel.error.isVisible, "无方向未提示")
    assert "手动选择" in panel.error.text() and not panel.copy.isEnabled()
    panel.copy.click()
    assert app.clipboard().text() == "原剪贴板"
    client.result = "123"
    client.finish.set()
    client.advance.set()
    panel.direction.set_current_value(("en", "zh"))
    wait(app, lambda: panel.task is None, "手选方向未完成")
    assert client.calls[-1][:3] == ("123", "en", "zh")
    assert app.clipboard().text() == "原剪贴板"
    panel.copy.click()
    assert app.clipboard().text() == "123"
    app.clipboard().setText("原剪贴板")
    client.finish.clear()
    client.result = "译文"
    close(app, dialog)


def check_combo_selection(combo, mode):
    from ui import AppDropdown
    if isinstance(combo, AppDropdown):
        combo.click()
        view = combo._popup.view
    else:
        combo.showPopup()
        view = combo.view()
    view.setCurrentIndex(view.model().index(1, 0))
    flush(app)
    # Qt 代理可能沿用本体的强反色，即便列表调色板已经正确。检查实际行底。
    image = view.viewport().grab().toImage()
    y = round(view.visualRect(view.currentIndex()).center().y() * image.devicePixelRatio())
    expected = QColor(T.GEMINI[mode]["optionHighlight" if isinstance(combo, AppDropdown) else "selected"])
    assert sum(image.pixelColor(x, y) == expected for x in range(image.width())) > image.width() // 3
    if isinstance(combo, AppDropdown):
        QTest.keyClick(view, Qt.Key_Escape)
    else:
        combo.hidePopup()


def check_capture_settings():
    window, _ = capture.open_window(app, capture.sample())
    bar = window._toolbar
    card = bar._ocr_feedback
    flag = Qt.WindowStaysOnTopHint
    assert window.windowFlags() & flag and bar.windowFlags() & flag
    with patch("translation.is_installed", return_value=False):
        panel = preview(window, bar._translate)
        dialog = open_settings(panel)
        assert dialog.isVisible() and dialog.parentWidget() is panel
        assert dialog.windowFlags() & flag and dialog.windowHandle().flags() & flag
        dialog.reject()
        flush(app)
        assert app.activeModalWidget() is None

        tray = SettingsDialog.open_from_tray(None)
        assert not tray.windowFlags() & flag
        for _ in range(2):
            panel.settings.click()
            flush(app)
            assert tray.isVisible() and tray.windowHandle().flags() & flag and tray.windowFlags() & flag
            assert tray.parentWidget() is None and not tray.isModal() and tray._import_zip.isVisible()
            assert SettingsDialog.open_from_tray(None) is tray
            assert not (tray.windowFlags() | tray.windowHandle().flags()) & flag
        panel.settings.click()
        panel.close()
        flush(app)
        assert tray.isVisible() and not tray.windowFlags() & flag
        tray.close()
        flush(app)

        def tight():
            assert card.height() == card.sizeHint().height(), (card.size(), card.sizeHint())
            assert bar.height() == bar.sizeHint().height()
            assert bar._ocr_layout.y() == card.layout().contentsMargins().top()

        tight()
        initial = bar.geometry()
        for close_hidden in (False, True):
            panel = preview(window, bar._translate)
            dismissed = QSignalSpy(panel.dismissed)
            assert bar.height() > initial.height()
            bar.hide()
            assert not dismissed.count()
            if close_hidden:
                panel.close()
            bar.show()
            tight()
            if not close_hidden:
                assert panel.isVisible() and not dismissed.count()
                panel.collapse.click()
            assert dismissed.count() == 1
            flush(app)
            tight()
            assert bar.geometry() == initial
        assert bar._ocr_notes.isVisible()
        bar.ocr_editor.setPlainText("Invoice")
        flush(app)
        assert bar._ocr_notes.isHidden() and bar.height() < initial.height()
        tight()
    window.close()
    flush(app)


def check_capture_heights():
    from ocr import OCRDocument, OCRResult
    window, _ = capture.open_window(app, capture.sample())
    bar = window._toolbar
    lines = [OCRResult(QRect(12, 10 * i, 480, 9), "Invoice amount " * 6, .95) for i in range(18)]
    document = OCRDocument(lines, window._render())
    assert window._ocr.adopt_document(document, window._render())
    panel = preview(window, bar._translate)
    streaming(panel)
    assert panel.copy.text() == "复制已有译文"
    for mode in ("dark", "light"):
        apply_theme(app, mode)
        capture.check_layout_popup(app, bar, mode)
        check_combo_selection(panel.direction, mode)
    window.select_tool("rect")
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen:
        for bounds in (QRect(0, 0, 1024, 800), QRect(-640, 0, 640, 480), QRect(0, 0, 800, 360),
                       QRect(0, 0, 640, 360), QRect(-480, -854, 480, 854), QRect(-600, 0, 600, 960),
                       QRect(0, 0, 640, 320), QRect(0, 0, 800, 850)):
            screen.return_value.availableGeometry.return_value = bounds
            bar.set_manual_position(bounds.topLeft())
            bar.set_position_near(window.geometry())
            flush(app)
            assert bounds.contains(bar.geometry()), (bounds, bar.geometry())
            for button in (bar._buttons["confirm"], bar._buttons["cancel"], bar._copy_full,
                           bar._collapse, panel.copy, panel.collapse):
                rect = QRect(button.mapToGlobal(QPoint()), button.size())
                assert button.isVisible() and button.isEnabled() and bounds.contains(rect), (button.text(), rect)
                assert bar.childAt(bar.mapFromGlobal(rect.center())) == button, (button.text(), rect)
            assert panel.output.isVisible() and panel.output.height() >= bar._translation_minimum(panel)
            if bounds.width() == 1024:
                assert (bar.ocr_editor.height(), panel.output.height()) == (154, 126)
            if bounds.width() == 640:
                assert bar._more.isVisible()
                assert all(action.isVisible() for action in bar._overflow.values())
                assert bar._buttons["ocr"].isVisible() and bar._buttons["confirm"].isVisible()
            if bar._swap_text.isVisible():
                bar._swap_text.click()
                assert bounds.contains(bar.geometry()), (bounds, bar.geometry())
                assert bar.ocr_editor.isVisible() and bar.ocr_editor.height() >= bar._ocr_minimum
                assert not panel.output.isVisible() and panel.copy.isVisible()
                copied(panel, "译文")
                bar._swap_text.click()
                assert panel.output.isVisible() and panel.output.textCursor().selectedText() == "译"
            else:
                assert bar.ocr_editor.isVisible() and bar.ocr_editor.height() >= bar._ocr_minimum
        window.select_tool("text")
        flush(app)
        for tip in ("文字背景", "文字描边"):
            button = next(b for b in bar._options.findChildren(QToolButton) if b.toolTip() == tip)
            if not button.isChecked():
                button.click()
            flush(app)
            assert bounds.contains(bar.geometry()), (tip, bar.geometry())
        for width in (796, 600, 480, 1024):
            bounds = QRect(-width, 0, width, 850)
            screen.return_value.availableGeometry.return_value = bounds
            bar.set_position_near(window.geometry())
            flush(app)
            assert bounds.contains(bar.geometry()), (bounds, bar.geometry())
            for button in bar._options.findChildren(QToolButton):
                if button.isVisible():
                    assert bounds.contains(QRect(button.mapToGlobal(QPoint()), button.size()))
    window.close()
    flush(app)


def check_capture():
    window, doc = capture.open_window(app, capture.sample())
    pixels, original = window._render().toImage(), doc.text()
    bar = window._toolbar
    select(bar.ocr_editor, 7)
    panel = preview(window, bar._translate)
    stop = streaming(panel)
    bar.hide()
    bar.show()
    assert not stop.is_set() and panel.isVisible()
    ended = []
    window.finished.connect(ended.append)
    bar.activateWindow()
    flush(app)
    panel.copy.setFocus()
    panel.copy.click()
    assert app.clipboard().text() == "译文"
    copy_selection(panel.copy, "译")
    assert not ended and window.isVisible()
    select(panel.output, 0)
    copy_selection(panel.direction, "译文")
    copy_selection(panel.cancel, "译文")
    assert not ended and window.isVisible()
    themes(bar, "capture-inline")
    assert bar._ocr_feedback.isAncestorOf(panel) and panel.y() > bar.ocr_editor.y()
    bounds = bar.screen().availableGeometry()
    for point in (bounds.center(), bounds.bottomRight(), bounds.topLeft()):
        bar.set_manual_position(point)
        bar.set_position_near(window.geometry())
        flush(app)
        assert bounds.contains(bar.frameGeometry()), (point, bar.frameGeometry(), bounds)
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen:
        compact = QRect(0, 0, 900, 480)
        screen.return_value.availableGeometry.return_value = compact
        window.select_tool("rect")
        bar.set_position_near(window.geometry())
        flush(app)
        assert compact.contains(bar.geometry()) and panel.output.viewport().height() > 0
    QTest.keyClick(panel.output, Qt.Key_Escape)
    assert window.isVisible() and stop.is_set() and not panel.isVisible()
    panel = preview(window, bar._translate)
    stop = streaming(panel)
    assert client.calls[-1][0] == "Invoice"
    assert window._render().toImage() == pixels and doc.text() == original
    assert app.clipboard().text() == "原剪贴板" and window._canvas._undo.isClean()
    with patch.object(window._ocr._service, "requested"):
        window._on_action("ocr")
        assert stop.is_set() and not panel.isVisible()
    window.close()
    flush(app)
    window, doc = capture.open_window(app, capture.sample())
    panel = preview(window, window._toolbar._translate)
    stop = streaming(panel)
    assert client.calls[-1][0] == doc.text()
    window.close()
    assert stop.is_set()
    flush(app)

    window, _ = capture.open_window(app, capture.sample())
    panel = preview(window, window._toolbar._translate)
    streaming(panel)
    client.finish.set()
    wait(app, lambda: panel.task is None, "截图译文未完成")
    window._toolbar.activateWindow()
    flush(app)
    panel.output.setFocus()
    QTest.keyClick(panel.output, Qt.Key_Tab)
    assert panel.retry.hasFocus()
    copy_selection(panel.retry, "译")
    assert window.isVisible()
    client.finish.clear()
    window.activateWindow()
    window._canvas.setFocus()
    flush(app)
    ended = []
    window.finished.connect(ended.append)
    QTest.keySequence(window._canvas, QKeySequence(QKeySequence.Copy))
    assert len(ended) == 1 and not window.isVisible()
    flush(app)
    with patch("translation.is_installed", return_value=False):
        window, _ = capture.open_window(app, capture.sample())
        panel = preview(window, window._toolbar._translate)
        window._toolbar.activateWindow()
        flush(app)
        copy_selection(panel.settings, "原剪贴板")
        assert window.isVisible()
        window.close()
        flush(app)


def themes(widget, name):
    images = []
    for theme in ("light", "dark"):
        apply_theme(app, theme)
        flush(app)
        QTest.qWait(180)
        image = widget.grab().toImage()
        assert image.save(str(OUTPUT / f"{theme}-{name}.png"))
        images.append(image)
    assert images[0].pixelColor(24, 24) != images[1].pixelColor(24, 24)


def open_settings(panel):
    panel.settings.click()
    flush(app)
    settings = app.activeModalWidget()
    assert isinstance(settings, SettingsDialog) and settings._import_zip.isVisible()
    assert settings.windowModality() == Qt.WindowModal
    return settings


def interrupt_confirmation(settings, title, interrupt):
    if title == "检查更新":
        settings._root.navigate(6)
    button = settings._item("update" if title == "检查更新" else "uninstall")
    assert button.property("text") == title
    button.forceActiveFocus()
    assert button.isVisible() and button.isEnabled()
    events = []
    settings.rejected.connect(lambda: events.append("取消设置"))
    timeout = QTimer(singleShot=True, interval=3000)

    def interrupt_modal():
        message = app.activeModalWidget()
        events.append((isinstance(message, MessageDialog), message.windowTitle()))
        message.rejected.connect(lambda: events.append("取消确认"))
        interrupt()
        # 在 exec() 返回前处理父窗的延迟销毁，复现嵌套循环中的中断。
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    timeout.start()
    # 若 click() 内就进入模态循环，超时会关闭弹窗并令本例失败。
    timeout.timeout.connect(lambda: app.activeModalWidget().reject())
    button.click()
    assert settings._job is None
    assert app.activeModalWidget() is settings and timeout.isActive()
    button.click()
    QTimer.singleShot(0, interrupt_modal)
    flush(app)
    assert timeout.isActive(), (title, events)
    timeout.stop()
    expected = "卸载离线翻译包" if title == "卸载翻译包" else title
    assert events == [(True, expected), "取消确认", "取消设置"], events


def check_tray_interrupts():
    # 托盘独立设置使用 exec，没有翻译预览替它关闭子弹窗。
    for action in ("关闭", "拒绝", "最小化", "切页"):
        for queued in (True, False):
            settings = SettingsDialog(apply_hotkeys=lambda _: None)
            settings._root.navigate(5)
            settings._item("search").setProperty("text", "卸载")
            settings._root.setProperty("packageInfo", dict(settings._root.property("packageInfo"), canUninstall=True))
            interrupt = {"关闭": settings.close, "拒绝": settings.reject, "最小化": settings.showMinimized,
                         "切页": lambda: settings._root.navigate(0)}[action]
            events = []

            def stop():
                message = app.activeModalWidget()
                if not queued:
                    events.append(isinstance(message, MessageDialog))
                    message.rejected.connect(lambda: events.append("拒绝"))
                interrupt()
                if not queued:
                    events.append(not message.isVisible() and app.activeModalWidget() is not message)
                # 排程中立刻恢复以检查旧请求失效，确认中则保持最小化直到关闭，覆盖两次隐藏。
                if queued and action == "最小化":
                    settings.showNormal()
                if action == "切页":
                    settings._root.navigate(5)
                timer.start(50)

            def start():
                button = settings._uninstall
                center = button.mapToScene(button.boundingRect().center()).toPoint()
                QTest.mouseClick(settings._view, Qt.LeftButton, Qt.NoModifier, center)
                events.append(app.activeModalWidget() is settings)
                if queued:
                    stop()
                else:
                    QTimer.singleShot(0, stop)

            def finish():
                # 旧实现会留下可继续接受的确认框。任务入口已替换，不会真的卸载。
                for message in settings.findChildren(MessageDialog):
                    if message.isVisible():
                        events.append("残留")
                        message.accept()
                if settings.isVisible():
                    settings.reject()

            with patch.object(settings, "_package_action") as task:
                QTimer.singleShot(40, settings, start)
                timer = QTimer(singleShot=True)
                timer.timeout.connect(finish)
                timer.start(5000)
                settings.exec()
                timer.stop()
                flush(app)
                task.assert_not_called()
            assert events == ([True] if queued else [True, True, "拒绝", True]), (action, queued, events)
            assert app.activeModalWidget() is None
            settings.deleteLater()
            flush(app)
    print("PASS 托盘设置排程前后中断、最小化还原、切页返回均不残留卸载确认")


def check_settings_interrupts(fixture=None, title=None):
    from capture import ScreenshotFlow
    for action in ("最小化", "切页", "改正文", "关闭", "取消截图"):
        get_settings().setValue("theme", "light")
        apply_theme(app, "light")
        stage(f"{title or '设置页'} / {action}")
        if action == "取消截图":
            flow = ScreenshotFlow(app)
            owner, _ = capture.open_window(app, capture.sample())
            flow._ann = owner
            panel = preview(owner, owner._toolbar._translate)
            interrupt = flow.cancel
        else:
            owner = ready_dialog(app, 2)
            owner.set_mode("text")
            pane = owner.text_pane
            panel = preview(pane)
            interrupt = {"最小化": owner.showMinimized, "切页": lambda: owner.show_page(1),
                         "改正文": lambda: pane._text.insertPlainText("改"), "关闭": owner.close}[action]
        original = app.styleSheet(), app.palette()
        if fixture:
            # 预览仍显示设置入口时，另一个入口已安装本地包。
            assert panel.settings.isVisible()
            fixture.install()
        settings = open_settings(panel)
        settings._theme.setCurrentIndex(settings._theme.findData("dark"))
        assert app.property("theme_mode") == "dark"
        saved = app.styleSheet(), app.palette()
        assert saved != original and get_settings().value("theme") == "dark"
        if title:
            with patch.object(SettingsDialog, "_package_action") as task:
                interrupt_confirmation(settings, title, interrupt)
                task.assert_not_called()
        else:
            interrupt()
        flush(app)
        assert app.activeModalWidget() is None, action
        assert app.property("theme_mode") == app.property("theme_preference") == "dark", action
        assert get_settings().value("theme") == "dark" and (app.styleSheet(), app.palette()) == saved, action
        if fixture:
            assert tr.is_installed() and tr.verify_install().model == fixture.model
            tr.uninstall_package()
        if action not in ("取消截图", "关闭"):
            close(app, owner)
    print("PASS 设置随窗口中断、保留已生效主题与调色板", title or "设置页")


def check_failed_reimport(path):
    owner = ready_dialog(app)
    owner.set_mode("text")
    pane = owner.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("hello")
    with patch.object(tr.TranslationClient, "translate", return_value="译文") as translate:
        panel = preview(pane)
        wait(app, panel.copy.isEnabled, "首次翻译未完成")
        # 首字出现即可复制，整段内容要等预览把流式尾段显示完。
        wait(app, lambda: panel.task is None, "首次译文未收尾")
        settings = SettingsDialog()
        settings.show_translation()
        settings.show()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            settings._import_zip.click()
            flush(app)
            wait(app, settings._import_zip.isEnabled, "坏 ZIP 未返回")
        error = settings._package_result.property("text")
        settings.reject()
        flush(app)
        assert tr.is_installed() and error and panel.error.text() == error
        copied(panel, "译文")
        assert panel.retry.isVisible() and panel.retry.isEnabled()
        panel.retry.click()
        wait(app, panel.copy.isEnabled, "旧包重试失败")
        wait(app, lambda: panel.task is None, "重试译文未收尾")
        assert translate.call_count == 2 and panel.output.toPlainText() == "译文"
        close(app, settings)
    close(app, owner)
    print("PASS 独立设置导入失败后，已有包仍可重试")


def check_install_reopen():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("hello")
    panel = preview(pane)
    installed = False
    config = get_settings()
    for fail in (True, False):
        resume = Event()

        def install(path, *, cancel, on_stage):
            nonlocal installed
            on_stage("正在校验测试包")
            assert resume.wait(10)
            if fail:
                raise tr.TranslationError("测试包校验失败")
            installed = True
            return True

        with patch("translation.install_package", side_effect=install), \
                patch("translation.is_installed", side_effect=lambda: installed), \
                patch.object(tr.TranslationClient, "translate", return_value="译文"):
            settings = open_settings(panel)
            before = config.value("ocr/direct_copy", False, type=bool)
            settings._ocr_copy.toggle()
            settings._package_action("import", "test.zip")
            wait(app, lambda: settings._package_result.property("text") == "正在校验测试包", "未进入导入")
            settings.reject()
            flush(app)
            assert panel.status.text() == "正在校验测试包" and not panel.copy.isEnabled()
            settings = open_settings(panel)
            assert not settings._import_zip.isEnabled() and settings._package_result.property("text") == "正在校验测试包"
            assert settings._download.property("text") == "下载翻译包" and not settings._download.isEnabled()
            resume.set()
            wait(app, settings._import_zip.isEnabled, "重开后未收到结果")
            if fail:
                assert settings._package_result.property("text") == panel.error.text() == "测试包校验失败"
            else:
                assert settings._root.property("packageInfo")["status"] == "已安装"
                wait(app, panel.copy.isEnabled, "安装完成后未翻译")
            settings.reject()
            flush(app)
            assert config.value("ocr/direct_copy", type=bool) != before
            if fail:
                assert panel.error.text() == "测试包校验失败" and not panel.copy.isEnabled()
    close(app, dialog)
    print("PASS 安装中关闭重开、进度及失败与完成同步")


def release_model(settings):
    stage("释放翻译模型")
    assert settings._release.isEnabled()
    settings._release.click()
    session = settings._session
    wait(app, lambda: session.package_action == "release" and session.package_success is not None
         and settings._release.isEnabled(), "未完成释放")
    result = settings._package_result.property("text")
    assert session.package_success and "已释放" in result, result


def check_package(base):
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    with patch("translation.package._hash", side_effect=AssertionError("提前哈希")):
        panel = preview(pane)
        assert not panel.copy.isEnabled() and "未安装" in panel.status.text()
        assert pane.rect().contains(panel.geometry())
        assert panel.settings.isVisible() and not (base / "translation").exists()
        settings = open_settings(panel)
        assert not settings._autostart.isEnabled()
        assert all(not edit.isEnabled() for edit in settings._hotkeys.values())
        settings.reject()
        flush(app)
        with patch.object(app, "apply_hotkeys", lambda _: None, create=True):
            settings = open_settings(panel)
            assert all(edit.isEnabled() for edit in settings._hotkeys.values())
            settings.reject()
    close(app, dialog)
    fixture = OfflineInstall()
    with ExitStack() as stack:
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        stack.enter_context(patch("settings.data_directory", return_value=fixture.data))
        settings = SettingsDialog()
        settings.resize(640, 440)
        settings.show_translation()
        settings.show()
        flush(app)
        assert settings._root.property("packageInfo")["status"] == "未安装"
        assert not fixture.data.exists()
        assert settings._item("scroll").property("contentWidth") == settings._item("scroll").width()
        for source in (base / "broken.zip", fixture.source):
            stage(f"导入 {source.name}")
            if source != fixture.source:
                source.write_bytes(b"ZIP")
            original = source.read_bytes()
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                settings._import_zip.click()
                flush(app)
                wait(app, settings._import_zip.isEnabled, f"{source.name} 导入未结束")
            assert source.read_bytes() == original
            assert tr.is_installed() == (source == fixture.source), settings._package_result.property("text")
        assert settings._root.property("packageInfo")["status"] == "已安装"
        settings._import_zip.forceActiveFocus()
        QTest.keyClick(settings._view, Qt.Key_Tab)
        assert settings._release.hasActiveFocus()
        themes(settings, "settings")
        release_model(settings)

        def uninstall():
            stage("卸载确认")
            confirmation = []

            def confirm():
                message = app.activeModalWidget()
                button = next(b for b in message.findChildren(QPushButton) if b.text() == "卸载翻译包")
                confirmation.append((isinstance(message, MessageDialog), message.focusWidget().text(),
                                     button.property("class")))
                button.click()

            QTimer.singleShot(80, confirm)
            settings._uninstall.click()
            flush(app)
            assert confirmation == [(True, "取消", "destructive")]
            wait(app, settings._release.isEnabled, "卸载未结束")

        with tr.use_install():
            uninstall()
            assert tr.is_installed() and "正在安装或使用" in settings._package_result.property("text")
        uninstall()
        assert not tr.is_installed() and fixture.source.read_bytes() == fixture.original
        close(app, settings)
        with patch("settings.dialog.QDesktopServices.openUrl") as open_url:
            check_settings_interrupts(fixture, "卸载翻译包")
            # 此处需触发缺少更新源的提示框。正常留空会直接检查 GitHub，另由设置页回归覆盖。
            with patch.dict(os.environ, GRIDSTRUCT_UPDATE_URL=""):
                check_settings_interrupts(fixture, "检查更新")
            open_url.assert_not_called()
        fixture.install()
        check_failed_reimport(base / "broken.zip")
    print("PASS 未安装引导、ZIP 原件、Tab、在用拦截和危险确认")


def check_windows_release(root):
    from tools import check_translation_service as service
    from translation import host
    data = root / "user-data"
    command = [sys._base_executable, str(Path(service.__file__).resolve()), "--test-host",
               str(root), service.sample(data)]
    with patch.object(host, "_host_command", return_value=command), ExitStack() as stack:
        other = tr.TranslationClient()
        stack.callback(other.shutdown)
        assert other.translate("hello", "en", "zh") == "译文"
        pid = int((root / "host.pid").read_text())
        try:
            tr.uninstall_package(data)
        except tr.TranslationError as exc:
            assert "正在安装或使用" in str(exc)
        else:
            raise AssertionError("共享服务未持有租约")
        settings = SettingsDialog()
        settings.show_translation()
        settings.show()
        flush(app)
        release_model(settings)
        tr.uninstall_package(data)
        close(app, settings)
    # 最后一个客户端断开后，等本次测试的 host 退出再复用临时目录。
    wait(app, lambda: not host._alive(pid), "共享翻译服务未退出")
    print("PASS 未连接客户端通过 Windows 管道释放共享模型")


def check_copy_reference():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    client.finish.set()
    for source, result in WARNINGS + COPYABLE:
        # 同一会话内复用相同原文测试不同模拟返回，每轮清空缓存以独立验证模型输出与核对提示。
        dialog.session.translation_cache.clear()
        pane._text.selectAll()
        pane._text.insertPlainText(source)
        client.result = result
        panel = preview(pane)
        if source == "$12.00":
            wait(app, panel.error.isVisible, "需手选方向")
            panel.direction.set_current_value(("en", "zh"))
        client.advance.set()
        wait(app, lambda: panel.task is None, source)
        assert not panel.error.isVisible() and panel.output.toPlainText() == result, (source, result)
        assert ("建议核对" in panel.status.text()) == ((source, result) in WARNINGS)
        assert panel.status.property("class") == "muted"
        panel.output.selectAll()
        copy_selection(panel.output, result)
        copied(panel, result)
        panel.close()
    dialog.session.translation_cache.clear()
    client.result = "host-error"
    panel = preview(pane)
    client.advance.set()
    wait(app, panel.error.isVisible, "断流未提示")
    assert "未完成" in panel.error.text()
    copied(panel, "译文")
    close(app, dialog)
    client.result = "译文"
    client.finish.clear()
    print("PASS 编号、金额符号、币种差异轻提示，选中与整段复制、断流保留")


def check_cell_editor():
    for strong in (False, True):
        dialog = ready_dialog(app)
        table, button, review = dialog._table, dialog.space.switches.button("reference"), dialog._review
        if strong:
            button.setFocusPolicy(Qt.StrongFocus)
        table.item(0, 0).setText("one")
        table.item(0, 0).setText("two")
        dialog._undo_button.click()
        assert len(review._undo) == len(review._redo) == 1
        original = review.document, tuple(review._undo), tuple(review._redo)
        table.setCurrentCell(0, 0)
        table.setFocus()
        table.editItem(table.item(0, 0))
        flush(app)
        editor = table.focusWidget()
        editor.setPlainText("draft")
        assert not button.isEnabled() and "完成或取消" in button.toolTip()
        QTest.mouseClick(button, Qt.LeftButton)
        flush(app)
        assert editor.hasFocus() and editor.toPlainText() == "draft"
        assert table.item(0, 0).text() == "one" and not dialog.findChildren(TranslationPreview)
        assert original == (review.document, tuple(review._undo), tuple(review._redo))
        QTest.keyClick(editor, Qt.Key_Escape)
        assert button.isEnabled() and "离线翻译" in button.toolTip()
        close(app, dialog)
    print("PASS 单元格草稿与撤销重做历史保留")


def check_table_snapshot():
    from dataclasses import replace
    from table.editor import ADD_HORIZONTAL
    from table.model import CellMerge

    dialog = ready_dialog(app)
    table = dialog._table
    client.finish.set()
    for index, normal in enumerate(TRANSLATABLE):
        skipped = tuple(SKIPPED[(index + i) % len(SKIPPED)] for i in range(3))
        for i, value in enumerate((*skipped, normal)):
            table.item(*divmod(i, 2)).setText(value)
        table.clearSelection()
        before = len(client.calls)
        panel = preview(dialog)
        client.advance.set()
        wait(app, lambda: panel.task is None, normal)
        assert [call[0] for call in client.calls[before:]] == [normal]
        for i, value in enumerate(skipped):
            assert panel.output.entries[i].text() == value and "跳过" in panel.output.entries[i].data(Qt.UserRole)
        panel.close()

    for column in range(2):
        table.item(0, column).setText("Item name")
    table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 0, 1), True)
    table.item(1, 0).setText("123")
    table.item(1, 1).setText("456")
    client.result = '数量 "10"\t件'
    panel = preview(dialog)
    client.advance.set()
    wait(app, lambda: panel.task is None, "两格差异未汇总")
    assert "2 格待核对数字、金额符号、日期或编号" in panel.status.text()
    assert panel.copy.text() == "复制译表" and "Excel / WPS" in panel.copy.toolTip()
    copied(panel, '"数量 ""10""\t件"\t"数量 ""10""\t件"\r\n123\t456\r\n')
    panel.output.clearSelection()
    copy_selection(panel.output, "原剪贴板")
    panel.output.selectAll()
    copy_selection(panel.output, '"数量 ""10""\t件"\t"数量 ""10""\t件"\r\n123\t456\r\n')
    panel.collapse.click()
    assert not panel.isVisible()
    client.result = "译文"

    grid = replace(dialog._review.document.grid, merges=(CellMerge(0, 0, 2, 2),))
    dialog._grid_changed(grid, True)
    table.item(0, 0).setText("Item name")
    for selected in (False, True):
        # 同一会话内复用 "Item name" 测试不同模拟返回和取消，清空缓存以隔离用例。
        dialog.session.translation_cache.clear()
        table.clearSelection()
        if selected:
            table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 1, 1), True)
        before = len(client.calls)
        panel = preview(dialog)
        client.advance.set()
        wait(app, lambda: panel.task is None, "合并单元格")
        assert len(client.calls) == before + 1 and len(panel.output.entries) == 1
        assert panel.output.rowSpan(0, 0) == panel.output.columnSpan(0, 0) == 2
        panel.output.clearSelection()
        app.clipboard().setText("原剪贴板")
        copy_selection(panel.output, "原剪贴板")
        copied(panel, "译文\t\r\n\t\r\n")
        panel.copy.click()
        assert app.clipboard().text().splitlines() == ["译文\t", "\t"]
        app.clipboard().setText("原剪贴板")
        if selected:
            dialog._regions_button.click()
            assert dialog._regions_mode
        else:
            dialog._tool_buttons[ADD_HORIZONTAL].click()
            assert dialog._canvas.tool == ADD_HORIZONTAL
        assert not panel.isVisible()
    client.finish.clear()
    close(app, dialog)
    dialog = ready_dialog(app)
    table = dialog._table
    page = dialog.pages[0]
    tokens, tables = analyzed(page.image, page.results)
    dialog.apply_analysis(tokens, tables * 2)
    table.item(0, 0).setText("Item name")
    table.clearSelection()
    panel = preview(dialog)
    wait(app, panel.copy.isEnabled, "切表前未开始")
    stop = client.calls[-1][-1]
    dialog._tabs.setCurrentIndex(1)
    assert stop.is_set() and not panel.isVisible()
    close(app, dialog)
    print("PASS 全中文日期、大写金额、全角公式原样跳过，合并格尺寸及绘图前收起预览")


def check_table(base):
    from zipfile import ZipFile
    dialog = ready_dialog(app, 2)
    table = dialog._table
    review = dialog._review
    for i, text in enumerate(("Item name", "AB-CD", "=SUM(A1)", "1,234.56")):
        table.item(*divmod(i, 2)).setText(text)
    table.clearSelection()

    def snapshot():
        document = review.document
        path = base / "original.xlsx"
        export.save(document, str(path))
        with ZipFile(path) as archive:
            sheets = [archive.read(name) for name in archive.namelist() if name.startswith("xl/")]
        return (document, tuple(review._undo), tuple(review._redo), dict(dialog._amount_preview),
                export.to_tsv(document), export.to_html(document), sheets)

    original = snapshot()
    before = len(client.calls)
    panel = preview(dialog)
    wait(app, lambda: panel.output.entries[0].text() == "译", "表格未显示首字")
    client.advance.set()
    wait(app, lambda: panel.output.entries[0].text() == "译文", "表格未显示增量")
    assert "第 1/4 格" in panel.status.text() and panel.status.text().startswith("翻译中 0/1 格")
    copied(panel, "译文\t\r\n\t\r\n")
    panel.output.clearSelection()
    copy_selection(panel.output, "原剪贴板")
    client.finish.set()
    wait(app, lambda: panel.task is None, "未完成表格")
    assert len(client.calls) == before + 1
    assert all("跳过" in panel.output.entries[i].data(Qt.UserRole) for i in (1, 2, 3))
    assert snapshot() == original and app.clipboard().text() == "原剪贴板"
    panel.copy.click()
    assert app.clipboard().text().splitlines() == ["译文\tAB-CD", "'=SUM(A1)\t1,234.56"]
    app.clipboard().setText("原剪贴板")
    panel.output.clearSelection()
    copy_selection(panel.output, "原剪贴板")
    copied(panel, "译文\tAB-CD\r\n'=SUM(A1)\t1,234.56\r\n")
    table.setCurrentCell(0, 0)
    copy_selection(table, "Item name")
    table.clearSelection()
    client.result = "金额 100"
    panel.retry.click()
    wait(app, lambda: panel.task is None, "未完成核对")
    assert not panel.error.isVisible() and "1 格待核对数字、金额符号、日期或编号" in panel.status.text()
    assert "可对照" in panel.output.entries[0].data(Qt.UserRole)
    panel.output.setCurrentCell(0, 0)
    copy_selection(panel.output, "金额 100")
    copy_menu(panel.output, "金额 100")
    themes(dialog, "workbench-table")
    assert dialog.space.cards["reference"].left() > dialog.space.cards["result"].right()
    dialog.resize(860, 700)
    flush(app)
    assert dialog.space.cards["reference"].left() > dialog.space.cards["result"].right()
    themes(dialog, "table-narrow")
    copied(panel, "金额 100\tAB-CD\r\n'=SUM(A1)\t1,234.56\r\n")
    assert snapshot() == original
    client.result = "host-error"
    panel.retry.click()
    wait(app, panel.error.isVisible, "断流未标出")
    assert "未完成" in panel.error.text()
    copied(panel, "译文\t\r\n\t\r\n")
    QTest.keyClick(panel.output, Qt.Key_Escape)
    assert not panel.isVisible() and dialog.isVisible()
    client.result = "译文"
    client.finish.clear()
    dialog.session.translation_cache.clear()
    table.clearSelection()
    panel = preview(dialog)
    wait(app, panel.copy.isEnabled, "金额预览前未开始")
    stop = client.calls[-1][-1]
    table.setRangeSelected(QTableWidgetSelectionRange(1, 1, 1, 1), True)
    dialog._preview_amounts()
    assert stop.is_set() and not panel.isVisible()
    assert dialog._amount_preview and not dialog.space.switches.button("reference").isEnabled()
    dialog._cancel_amounts()
    assert snapshot() == original
    for reason, action in (("翻页", lambda: dialog.show_page(1)), ("切模式", lambda: dialog.set_mode("text")),
                           ("改值", lambda: table.item(0, 1).setText("XYZ")),
                           ("进编辑", lambda: table.editItem(table.item(0, 0))), ("关窗", dialog.close)):
        dialog.session.translation_cache.clear()
        dialog.show_page(0)
        dialog.set_mode("table")
        table.clearSelection()
        table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 0, 0), True)
        panel = preview(dialog)
        assert panel.texts == tuple(cell.text for row in review.document.cells for cell in row), (reason, panel.texts)
        assert len(panel.texts) == 4
        stop = panel.task.cancel
        wait(app, lambda: panel.output.entries[0].text() == "译", reason + "前未收到选区首字")
        assert client.calls[-1][-1] is stop
        client.advance.set()
        wait(app, lambda: panel.output.entries[0].text() == "译文", reason + "前未收到选区增量")
        action()
        assert stop.is_set() and not panel.isVisible()
        if not dialog.space.switches.button("reference").isEnabled():
            QTest.keyClick(table.focusWidget(), Qt.Key_Escape)
            assert dialog.space.switches.button("reference").isEnabled()
    close(app, dialog)
    print("PASS 跳过、TSV、差异提醒、原表导出、切页、模式、编辑及关窗")


def check_small_windows():
    def clickable(control):
        assert control.isVisible() and control.width() >= control.sizeHint().width(), control.geometry()
        assert dialog.childAt(control.mapTo(dialog, control.rect().center())) is control

    for mode in ("light", "dark"):
        apply_theme(app, mode)
        dialog = TableDialog([ImagePage(*sample())], initial_mode="text")
        dialog.resize(640, 550)
        dialog.show()
        flush(app)
        pane = dialog.text_pane
        panel = preview(pane)
        wait(app, panel.copy.isEnabled, "窄文字窗未生成译文")
        for width, height in ((640, 550), (748, 600), (1280, 720), (640, 550)):
            dialog.resize(width, height)
            QTest.qWait(T.MOTION_BASE + 30)
            flush(app)
            assert (dialog.width(), dialog.height()) == (max(dialog.minimumWidth(), width), height)
            assert dialog.space.cards["reference"].left() > dialog.space.cards["result"].right()
            assert panel.width() == dialog.space.cards["reference"].width() - 2 * T.SPACE_2
            dialog.space.show_card("reference")
            assert not pane.preview.verticalScrollBar().isVisible()
            for button in (panel.copy, panel.cancel, panel.collapse):
                clickable(button)
            assert dialog.grab().save(str(OUTPUT / f"{mode}-text-{width}.png"))
        close(app, dialog)

        dialog = ready_dialog(app, 2)
        page = dialog.pages[0]
        tokens, tables = analyzed(page.image, page.results)
        dialog.apply_analysis(tokens, tables * 17)
        dialog.resize(860, 450)
        flush(app)
        two_card_minimum = dialog.minimumSize()
        assert two_card_minimum.width() <= 860 and two_card_minimum.height() <= 400, two_card_minimum

        def unobstructed(height):
            assert dialog.minimumHeight() <= height
            expected = QSize(860, height).expandedTo(dialog.minimumSize())
            assert dialog.size() == expected, (dialog.size(), expected, dialog.minimumSize(), dialog.space.cards)
            for top, bottom in ((dialog._grid_button, dialog._page_tools),
                                (dialog._review_tools, dialog._table_picker)):
                assert top.isVisible() and bottom.isVisible()
                assert not QRect(top.mapTo(dialog, QPoint()), top.size()).intersects(
                    QRect(bottom.mapTo(dialog, QPoint()), bottom.size()))
            table = dialog._table
            assert table.verticalScrollBar().isVisible() == (table.verticalHeader().length() > table.viewport().height())
        assert dialog._tabs.count() == 17
        unobstructed(450)
        # 混合行高，让不同平台的字体度量下都需要滚动，末行保留单行。
        for i, value in enumerate(("Item name\nDescription", "Bank name", "Postal\nAddress", "Account type")):
            dialog._table.item(*divmod(i, 2)).setText(value)
        dialog._table.clearSelection()
        client.finish.set()
        panel = preview(dialog)
        client.advance.set()
        wait(app, lambda: panel.task is None, "矮表格窗未完成四格翻译")
        client.finish.clear()
        QTest.qWait(T.MOTION_BASE + 30)
        table = panel.output
        assert len(table.entries) == 4 and all(table.entries[i].text() == "译文" for i in range(4))
        assert table.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
        for height in (450, 400, 600, 450):
            if height == 600:
                dialog.resize(1280, height)
                flush(app)
                assert dialog.space.cards["reference"].left() > dialog.space.cards["result"].right()
            dialog.resize(860, height)
            flush(app)
            unobstructed(height)
            assert dialog.space.cards["reference"].left() > dialog.space.cards["result"].right()
            dialog.space.show_card("reference")
            assert table.horizontalHeader().isVisible()
            assert table.viewport().height() >= table.rowHeight(1) > 0
            clickable(panel.copy)
            if height <= 450:
                assert not table.verticalScrollBar().isVisible()
                assert table.rowAt(0) == 0
                assert table.viewport().rect().contains(table.visualItemRect(table.entries[3]))
                assert dialog.grab().save(str(OUTPUT / f"{mode}-table-short-{height}.png"))
        panel.close()
        # 关闭译文后立即调宽。若最小宽度仍按三栏计算，Qt 会把这次缩窗钳在原宽。
        assert dialog.minimumSize() == two_card_minimum, (dialog.minimumSize(), two_card_minimum)
        dialog.resize(860, 450)
        flush(app)
        unobstructed(450)
        for row in range(dialog._table.rowCount()):
            for column in range(dialog._table.columnCount()):
                dialog._table.item(row, column).setText("")
        dialog._table.clearSelection()
        panel = preview(dialog)
        wait(app, lambda: panel.task is None, "空表未结束")
        assert not panel.copy.isEnabled()
        panel.output.clearSelection()
        copy_selection(panel.output, "原剪贴板")
        # 切表和刷新都请求延迟定位。先销毁窗口再处理回调，异常由脚本的 excepthook 捕获。
        destroyed = QSignalSpy(dialog._tabs.destroyed)
        dialog._tabs.setCurrentIndex(16)
        dialog._table_picker.refresh(reveal=True)
        dialog.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert destroyed.count() == 1
        flush(app)
    print("PASS 窄文字窗和多表矮窗明暗布局、按钮命中、空表复制")


def main():
    run_case(check_entry)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    apply_theme(app, "light")
    app.clipboard().setText("原剪贴板")
    with TemporaryDirectory() as folder, ExitStack() as stack:
        base = Path(folder)
        stack.enter_context(patch("settings.storage.data_directory", return_value=base))
        stack.enter_context(patch("settings.data_directory", return_value=base))
        stack.enter_context(patch("translation.host._root", return_value=base))
        shutdown = stack.enter_context(patch.object(tr.TranslationClient, "shutdown",
                                                   autospec=True, side_effect=tr.TranslationClient.shutdown))
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("error", category=RuntimeWarning, message=".*Failed to disconnect.*")
                run_case(check_tray_interrupts)
                run_case(check_package, base)
                run_case(check_settings_interrupts)
                run_case(check_capture_settings)
            run_case(check_install_reopen)
            if os.name == "nt":
                run_case(check_windows_release, base)
            shutdown.reset_mock()
            stack.enter_context(patch.object(tr.TranslationClient, "translate", side_effect=client.translate))
            stack.enter_context(patch("translation.is_installed", return_value=True))
            run_case(check_copy_reference)
            run_case(check_cell_editor)
            run_case(check_table_snapshot)
            run_case(check_table, base)
            run_case(check_text)
            run_case(check_manual_direction)
            with patch("ui.motion.motion_enabled", return_value=True):
                run_case(check_burst)
            run_case(check_stream_selection)
            run_case(check_small_windows)
            run_case(check_table_scroll, app)
            run_case(check_capture_heights)
            run_case(check_capture)
        finally:
            client.advance.set()
            client.finish.set()
            app.aboutToQuit.emit()
            app.clipboard().clear()
        shutdown.assert_called_once()
        print("PASS 截图/工作台首字、增量、方向、取消、迟到结果、退出断开")


if __name__ == "__main__":
    faulthandler.enable()
    stage("初始化 Qt")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if os.name == "nt" and app.platformName() == "offscreen":
        # 与工作台和 OCR 回归一致，离屏插件不会自动加载 Windows 系统字体。
        for filename in ("arial.ttf", "msyh.ttc"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
    client = Stream()
    errors = []

    def report_error(kind, value, tb):
        # PySide 将信号和定时器中的异常交给 excepthook，不会抛回调用者。
        traceback.print_exception(kind, value, tb, file=sys.stderr)
        sys.stderr.flush()
        errors.append(f"{kind.__name__}: {value}")

    with patch.object(sys, "excepthook", report_error):
        main()
        assert not errors, errors
