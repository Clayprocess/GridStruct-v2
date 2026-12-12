"""离屏检查划词入口、选区保护、真实 Qt Quick 卡片与共享翻译任务。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, QSize, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from capture import ScreenshotFlow
from selection import SelectionController, uia
from selection.card import _anchor, placement
from settings import SettingsDialog, stored_hotkeys
from styles import apply_theme
from tools.check_translation_ui import Stream, wait
from tray import HOTKEY_DEFAULTS
from ui import TranslationTask

OUTPUT = ROOT / ".scratch" / "selection_card"


def check_windows_com():
    # 不读取 CI 桌面上的选区。实际验证 MTA、COM 虚表及释放顺序。
    with ExitStack() as stack:
        automation = uia._automation(stack)
        desktop = uia._interface(stack, uia._get(automation, 5))
        assert not uia._integer(desktop, 35)


def check_reader(app):
    if sys.platform == "win32":
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(check_windows_com).result(timeout=5)
    with patch.object(uia, "foreground", return_value=10), patch.object(uia, "_user", create=True), \
            patch.object(uia, "_allowed", return_value=False), patch.object(uia, "_automation") as automation:
        assert uia.read(10) is None
        automation.assert_not_called()
    with patch.object(uia, "_integer", return_value=0), patch.object(uia, "_ranges"):
        assert uia._selected(None, None) is None
    with patch.object(uia, "_integer", return_value=1), patch.object(uia, "_ranges") as ranges:
        assert uia._selected(None, None) is None
        ranges.assert_not_called()
    assert uia.normalize(" \t\n", None) is None
    assert uia.normalize("  " + "中" * 3000 + " ", None).truncated is False
    assert uia.normalize("  " + "中" * 3001, None) == uia.Selection("中" * 3000, None, True)
    ctrl = SelectionController(app)
    gate = Event()

    def blocked(hwnd):
        gate.wait(2)
        return uia.Selection("late")

    with patch.object(uia, "read", blocked), patch.object(ctrl, "_show") as show, \
            patch.object(uia, "foreground", return_value=1):
        start = monotonic()
        ctrl.trigger()
        assert monotonic() - start < .15
        QTest.qWait(340)
        assert not ctrl.timer.isActive()
        gate.set()
        QTest.qWait(50)
        show.assert_not_called()
        gate.clear()
        ctrl.trigger()
        flow = ScreenshotFlow(app)
        flow.beforeCapture.connect(ctrl.dismiss)
        with patch("capture.flow.capture_virtual_desktop", side_effect=OSError), patch("capture.flow.show_message"):
            flow.start()
        gate.set()
        QTest.qWait(50)
        show.assert_not_called()


def check_capture(app, ctrl):
    flow = ScreenshotFlow(app)
    flow.beforeCapture.connect(ctrl.dismiss)

    def grab():
        assert not ctrl.card.isVisible() and not ctrl.timer.isActive()
        raise OSError("模拟中断")

    with patch("capture.flow.capture_virtual_desktop", side_effect=grab) as capture, \
            patch("capture.flow.show_message"):
        flow.start()
        capture.assert_called_once()


def check_position():
    from capture import ScreenManager
    manager = ScreenManager.instance()
    screen = Mock()
    records = {screen: (QRect(-2560, 0, 2560, 1440), QRect(-3840, 0, 3840, 2160), 1.5)}
    with patch.object(manager, "_records", records), patch.object(manager, "cursor_position", return_value=QPoint(-50, 50)):
        assert _anchor((-3690, 150, 300, 30)) == (screen, QRect(-2460, 100, 200, 20))
        assert _anchor(None) == (screen, QRect(-50, 50, 1, 1))
    for area in (QRect(-2560, -120, 2560, 1390), QRect(3840, 100, 1920, 1030), QRect(0, 0, 300, 170)):
        for corner in (area.topLeft(), area.bottomRight(), area.center()):
            anchor = QRect(corner, QSize(4, 16))
            rect = placement(anchor, area, QSize(404, 180))
            assert area.contains(rect)
            if area.height() > 400:
                assert rect.bottom() < anchor.top() or rect.top() > anchor.bottom()


def click(view, item):
    point = item.mapToScene(item.boundingRect().center()).toPoint()
    QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, point)
    QTest.qWait(30)


def check_keys(config):
    config.setValue("hotkey/document", "Alt+Q")
    assert not stored_hotkeys(config)["selection"]
    config.clear()
    register = Mock(return_value=None)
    with patch("settings.dialog.get_settings", return_value=config), \
            patch("settings.dialog._write_autostart"), patch("settings.dialog.show_message"):
        dialog = SettingsDialog(apply_hotkeys=register)
        dialog._root.navigate(4)
        dialog.show()
        QTest.qWait(40)
        edit = dialog._hotkeys["selection"]
        assert dialog._hotkey_texts() == HOTKEY_DEFAULTS and edit.property("sequence") == "Alt+Q"
        click(dialog._view, edit)
        QTest.keyClick(dialog._view, Qt.Key_1, Qt.ControlModifier | Qt.KeypadModifier)
        dialog._save()
        assert "同一个组合" in dialog._root.property("hotkeyError")
        register.assert_not_called()
        dialog._item("reset").click()
        assert dialog._hotkey_texts() == HOTKEY_DEFAULTS
        edit.setKeySequence("Alt+W")
        dialog._save()
        assert config.value("hotkey/selection") == "Alt+W"
        dialog.deleteLater()
        doc = SettingsDialog()
        assert not doc._hotkeys["selection"].isEnabled()
        doc._hotkeys["selection"].clear()
        doc._save()
        assert config.value("hotkey/selection") == "Alt+W"
        doc.deleteLater()


def check_card(app, config):
    session = TranslationTask.session()
    ctrl = SelectionController(app)
    selection = uia.Selection("Invoice 100", None, True)
    stream = Stream()
    app.clipboard().setText("原有剪贴板内容")
    with patch.object(session.client, "translate", stream.translate), \
            patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(uia, "read", return_value=selection):
        ctrl.trigger()
        wait(app, lambda: ctrl.card and ctrl.card.root.property("result") == "译", "未显示首字")
        card = ctrl.card
        root = card.root

        def item(name):
            return root.findChild(QQuickItem, name)

        def copy(expected):
            assert item("copy").isEnabled()
            click(card, item("copy"))
            assert app.clipboard().text() == expected

        assert app.clipboard().text() == "原有剪贴板内容"
        assert stream.calls[0][:3] == ("Invoice 100", "en", "zh")
        assert "3000" in item("footer").property("text")
        copy("译")
        output = item("output")
        output.select(0, 1)
        stream.advance.set()
        wait(app, lambda: root.property("result") == "译文", "未追加译文")
        assert output.property("selectedText") == "译"
        click(card, item("stop"))
        wait(app, lambda: not session.active, "未取消")
        assert "未完成" in root.property("status")
        copy("译文")
        stream.finish.set()
        stream.result = "请在本月结束前核对发票编号 102，并将签字后的确认函发送给财务部门。"
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            card.present(selection)
            wait(app, lambda: not card.task, "翻译未完成")
            assert "编号" in root.property("status")
            QTest.qWait(80)
            assert card.grabFramebuffer().save(str(OUTPUT / f"{mode}.png"))
            copy(stream.result)
        stream.calls.clear()
        card.present(uia.Selection("文" * 3000))
        wait(app, lambda: not card.task, "长中文分段失败")
        from translation.service import prompt_for
        assert "".join(call[0] for call in stream.calls) == "文" * 3000
        assert all(prompt_for(*call[:3]) for call in stream.calls)
        card.present(selection)
        wait(app, lambda: not card.task, "翻译未完成")
        click(card, item("direction"))
        assert item("direction").property("down")
        QTest.keyClick(card, Qt.Key_End)
        QTest.keyClick(card, Qt.Key_Return)
        wait(app, lambda: not card.task, "切换方向失败")
        assert stream.calls[-1][1:3] == ("zh", "en")
        stream.advance.clear()
        card.present(selection)
        wait(app, lambda: root.property("result") == "译", "超时前首字未显示")
        card.timeout.timeout.emit()
        assert stream.calls[-1][3].is_set() and "超时" in root.property("status")
        copy("译")
        for action in ("escape", "deactivate", "capture"):
            card.present(selection)
            wait(app, lambda: root.property("result") == "译", "关闭前首字未显示")
            if action == "escape":
                output.forceActiveFocus()
                QTest.keyClick(card, Qt.Key_Escape)
            elif action == "deactivate":
                app.sendEvent(card, QEvent(QEvent.WindowDeactivate))
            else:
                check_capture(app, ctrl)
            assert not card.isVisible() and stream.calls[-1][3].is_set(), (action, card.isVisible(), stream.calls[-1])
            wait(app, lambda: not session.active, "关闭后任务未结束")
            assert not root.property("result")

    pages = []
    with patch("selection.card.translation_installed", return_value=(False, "")), \
            patch("settings.dialog.get_settings", return_value=config), \
            patch.object(SettingsDialog, "exec", lambda d: pages.append(d._root.property("page"))):
        card.present(uia.Selection("Hello"))
        QTest.qWait(50)
        assert item("settings").isVisible()
        assert card.grabFramebuffer().save(str(OUTPUT / "install.png"))
        click(card, item("settings"))
        assert not card.isVisible()
        assert pages == [5]
    card.deleteLater()


def main():
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "light")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as folder:
        config = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        check_reader(app)
        check_position()
        check_keys(config)
        try:
            with patch.object(uia, "foreground", return_value=10):
                check_card(app, config)
        finally:
            TranslationTask.session().shutdown()
    print("PASS 划词保护、超时与取消、流式选字复制、快捷键、跨屏定位、失焦与截图、离线包入口")


if __name__ == "__main__":
    main()
