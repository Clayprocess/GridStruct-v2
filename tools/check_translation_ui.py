"""三处只读预览共用真实 Qt 事件循环，模拟客户端故意在取消后返回。"""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton, QTableWidgetSelectionRange

from table import export
import translation as tr
from settings import SettingsDialog
from styles import apply_theme
from tools import check_ocr_capture_card as capture
from tools.check_recognition_workbench import ready_dialog, flush, close
from tools.check_translation_package import OfflineInstall
from ui import MessageDialog, TranslationPreview

OUTPUT = ROOT / ".scratch" / "translation"


def wait(app, condition, message):
    # ZIP 校验与管道握手在 Python 工作线程中，轮询期间显式释放 GIL。
    deadline = monotonic() + 20
    while not condition():
        if monotonic() >= deadline:
            stages = [w._package_result.text() for w in app.topLevelWidgets()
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
        self.advance = Event()
        self.finish = Event()
        self.result = "译文"

    def translate(self, text, source, target, cancel, *, on_delta, on_stage):
        self.calls.append((text, source, target, cancel))
        on_stage("translating")
        on_delta("译")
        while not self.advance.wait(.01) and not cancel.is_set():
            continue
        sleep(.06)
        on_delta("文")
        while not self.finish.wait(.01) and not cancel.is_set():
            continue
        if cancel.is_set():
            on_delta("迟到")
            return "迟到"
        if self.result == "host-error":
            on_delta("100")
            raise tr.TranslationError(tr.integrity_warning(text, "译文100"))
        return self.result


def preview(owner, button):
    client.advance.clear()
    button.click()
    flush(app)
    return next(p for p in owner.findChildren(TranslationPreview) if p.isVisible())


def streaming(panel):
    wait(app, lambda: panel.output.toPlainText() == "译", "未显示首字")
    client.advance.set()
    wait(app, lambda: panel.output.toPlainText() == "译文", "未显示增量")
    assert not panel.copy.isEnabled()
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
    panel = preview(pane, pane._translate)
    stopped = streaming(panel)
    assert client.calls[-1][:3] == ("hello", "en", "zh")
    panel.direction.setCurrentIndex(2)
    assert stopped.is_set()
    wait(app, lambda: client.calls[-1][1:3] == ("zh", "en"), "未按手选方向重启")
    stop = client.calls[-1][-1]
    panel.cancel.click()
    assert stop.is_set()
    QTest.qWait(120)
    assert not panel.copy.isEnabled() and "迟到" not in panel.output.toPlainText()
    QTest.keyClick(panel, Qt.Key_Escape)
    assert dialog.isVisible() and not panel.isVisible()
    assert (pane._document.text(), editor.document().availableUndoSteps()) == original
    assert editor.textCursor().selectedText() == "hello"
    for interrupt in (lambda: dialog.show_page(1), lambda: dialog.set_mode("table"), dialog.close):
        dialog.show_page(0)
        dialog.set_mode("text")
        panel = preview(pane, pane._translate)
        stop = streaming(panel)
        interrupt()
        assert stop.is_set() and not panel.isVisible()
    close(app, dialog)


def check_manual_direction():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    pane._text.selectAll()
    pane._text.insertPlainText("123")
    panel = preview(pane, pane._translate)
    wait(app, panel.error.isVisible, "无方向未提示")
    assert "手动选择" in panel.error.text() and not panel.copy.isEnabled()
    client.result = "123"
    client.finish.set()
    client.advance.set()
    panel.direction.setCurrentIndex(1)
    wait(app, panel.copy.isEnabled, "手选方向未完成")
    assert client.calls[-1][:3] == ("123", "en", "zh")
    assert app.clipboard().text() == "原剪贴板"
    panel.copy.click()
    assert app.clipboard().text() == "123"
    app.clipboard().setText("原剪贴板")
    client.finish.clear()
    client.result = "译文"
    close(app, dialog)


def check_capture():
    window, doc = capture.open_window(app, capture.sample())
    pixels, original = window._render().toImage(), doc.text()
    bar = window._toolbar
    select(bar.ocr_editor, 7)
    panel = preview(window, bar._translate)
    stop = streaming(panel)
    themes(panel, "text")
    assert client.calls[-1][0] == "Invoice"
    assert window._render().toImage() == pixels and doc.text() == original
    assert app.clipboard().text() == "原剪贴板" and window._canvas._undo.isClean()
    with patch.object(window._ocr._service, "requested"):
        window._on_action("ocr")
        assert stop.is_set() and not panel.isVisible()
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
    assert images[0].pixelColor(2, 2) != images[1].pixelColor(2, 2)


def check_package(base):
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    with patch("translation.package._hash", side_effect=AssertionError("提前哈希")):
        panel = preview(pane, pane._translate)
        assert not panel.copy.isEnabled() and "未安装" in panel.status.text()
        assert panel.screen().availableGeometry().contains(panel.frameGeometry())
        assert panel.settings.isVisible() and not (base / "translation").exists()
        opened = []

        def inspect():
            settings = app.activeModalWidget()
            opened.append(isinstance(settings, SettingsDialog) and settings._import_zip.isVisible())
            settings.reject()

        QTimer.singleShot(80, inspect)
        panel.settings.click()
        assert opened == [True]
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
        assert settings._package_status.text() == "未安装"
        assert not fixture.data.exists()
        assert settings._package_page.horizontalScrollBar().maximum() == 0
        for source in (base / "broken.zip", fixture.source):
            if source != fixture.source:
                source.write_bytes(b"ZIP")
            original = source.read_bytes()
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                settings._import_zip.click()
                wait(app, settings._import_zip.isEnabled, f"{source.name} 导入未结束")
            assert source.read_bytes() == original
            assert tr.is_installed() == (source == fixture.source), settings._package_result.text()
        assert settings._package_status.text() == "已安装"
        settings._import_zip.setFocus()
        QTest.keyClick(settings._import_zip, Qt.Key_Tab)
        assert settings.focusWidget() is settings._release
        themes(settings, "settings")
        settings._release.click()
        wait(app, settings._release.isEnabled, "未完成释放")
        assert "已释放" in settings._package_result.text()

        def uninstall():
            confirmation = []

            def confirm():
                message = app.activeModalWidget()
                button = next(b for b in message.findChildren(QPushButton) if b.text() == "卸载扩展包")
                confirmation.append((isinstance(message, MessageDialog), message.focusWidget().text(),
                                     button.property("class")))
                button.click()

            QTimer.singleShot(80, confirm)
            settings._uninstall.click()
            assert confirmation == [(True, "取消", "destructive")]
            wait(app, settings._release.isEnabled, "卸载未结束")

        with tr.use_install():
            uninstall()
            assert tr.is_installed() and "正在安装或使用" in settings._package_result.text()
        uninstall()
        assert not tr.is_installed() and fixture.source.read_bytes() == fixture.original
        close(app, settings)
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
        try:
            tr.uninstall_package(data)
        except tr.TranslationError as exc:
            assert "正在安装或使用" in str(exc)
        else:
            raise AssertionError("共享服务未持有租约")
        settings = SettingsDialog()
        settings.show_translation()
        settings.show()
        settings._release.click()
        wait(app, settings._release.isEnabled, "未通知另一个入口的 host")
        assert "已释放" in settings._package_result.text()
        tr.uninstall_package(data)
        close(app, settings)
    print("PASS 未连接客户端通过 Windows 管道释放共享模型")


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
    panel = preview(dialog, dialog._translate)
    wait(app, lambda: panel.output.item(0, 2).text() == "译", "表格未显示首字")
    client.advance.set()
    wait(app, lambda: panel.output.item(0, 2).text() == "译文", "表格未显示增量")
    assert "1/4" in panel.status.text()
    client.finish.set()
    wait(app, panel.copy.isEnabled, "未完成表格")
    assert len(client.calls) == before + 1
    assert all("跳过" in panel.output.item(i, 3).text() for i in (1, 2, 3))
    assert snapshot() == original and app.clipboard().text() == "原剪贴板"
    panel.copy.click()
    assert app.clipboard().text().splitlines() == ["译文\tAB-CD", "=SUM(A1)\t1,234.56"]
    app.clipboard().setText("原剪贴板")
    client.result = "金额 100"
    panel.retry.click()
    wait(app, panel.error.isVisible, "金额风险未提示")
    assert "金额" in panel.error.text() and not panel.copy.isEnabled()
    assert "禁止复制" in panel.output.item(0, 3).text()
    panel.output.setCurrentCell(0, 2)
    QTest.keyClick(panel.output, Qt.Key_C, Qt.ControlModifier)
    themes(panel, "table")
    assert not panel.copy.isEnabled() and app.clipboard().text() == "原剪贴板"
    assert snapshot() == original
    client.result = "host-error"
    panel.retry.click()
    wait(app, panel.error.isVisible, "host 风险未标出")
    assert not panel.copy.isEnabled() and "禁止复制" in panel.output.item(0, 3).text()
    panel.close()
    client.result = "译文"
    client.finish.clear()
    table.setRangeSelected(QTableWidgetSelectionRange(1, 1, 1, 1), True)
    dialog._preview_amounts()
    assert dialog._amount_preview and not dialog._translate.isVisible()
    dialog._cancel_amounts()
    assert snapshot() == original
    for action in (lambda: dialog.show_page(1), lambda: dialog.set_mode("text"),
                   lambda: table.item(0, 1).setText("XYZ"), lambda: table.editItem(table.item(0, 0)), dialog.close):
        dialog.show_page(0)
        dialog.set_mode("table")
        table.clearSelection()
        table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 0, 0), True)
        panel = preview(dialog, dialog._translate)
        assert panel.output.rowCount() == 1
        client.advance.set()
        wait(app, lambda: panel.output.item(0, 2).text() == "译文", "未翻译选区")
        stop = client.calls[-1][-1]
        action()
        assert stop.is_set() and not panel.isVisible()
    close(app, dialog)
    print("PASS 跳过、TSV、风险拦截、原表导出、切页、模式、编辑及关窗")


def main():
    check_entry()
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
            check_package(base)
            if os.name == "nt":
                check_windows_release(base)
            shutdown.reset_mock()
            stack.enter_context(patch.object(tr.TranslationClient, "translate", side_effect=client.translate))
            stack.enter_context(patch("translation.is_installed", return_value=True))
            check_table(base)
            check_text()
            check_manual_direction()
            check_capture()
        finally:
            client.advance.set()
            client.finish.set()
            app.aboutToQuit.emit()
        shutdown.assert_called_once()
        print("PASS 截图/工作台首字、增量、方向、取消、迟到结果、退出断开")


if __name__ == "__main__":
    app = QApplication([])
    client = Stream()
    main()
