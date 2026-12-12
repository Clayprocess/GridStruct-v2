"""离屏检查划词入口、选区保护、真实 Qt Quick 卡片与共享翻译任务。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import ctypes
from functools import partial
from multiprocessing import get_context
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


def check_uia_ranges():
    def selected(parts, stopped=lambda: False):
        ole = Mock()
        buffers = []
        limits = []

        def get(item, slot, argument):
            if slot == 4:
                return argument.value
            assert slot == 12
            limit = argument.value
            assert 0 < limit <= 6064
            limits.append(limit)
            buffer = ctypes.create_unicode_buffer(parts[item][:limit])
            buffers.append(buffer)
            ole.SysStringLen.return_value = len(buffer) - 1
            return ctypes.c_void_p(ctypes.addressof(buffer))

        with patch.object(uia, "_ole", ole, create=True), patch.object(uia, "_ranges"), \
                patch.object(uia, "_integer", side_effect=[0, len(parts)]), \
                patch.object(uia, "_get", get), patch.object(uia, "_interface", lambda stack, obj: obj), \
                patch.object(uia, "_bounds", return_value=None) as bounds:
            result = uia._selected(None, None, stopped)
            assert ole.SysFreeString.call_count == len(limits) and bounds.call_count <= 1
            return result, limits

    assert selected(["文" * 1_000_000])[0] == uia.Selection("文" * 3000, None, True)
    assert selected(["A\0B"])[0] == uia.Selection("A B")
    assert selected(["  " + "𠀀" * 3000 + "  "])[0] == uia.Selection("𠀀" * 3000)
    result, limits = selected(["a" * 2990, "b" * 500])
    assert result == uia.Selection("a" * 2990 + "\n" + "b" * 9, None, True)
    assert limits[1] < 100
    assert len(selected([""] * 10000)[1]) == 32
    stopped = Mock(side_effect=[False, False, False, True])
    assert selected(["A", "B"], stopped)[0] is None

    # 非一维、非 double、残缺的四元组均不允许解引用。
    for dim, size, count in ((2, 8, 4), (1, 4, 4), (1, 8, 5), (1, 8, 0), (1, 8, 8)):
        ole = Mock()
        ole.SafeArrayGetDim.return_value = dim
        ole.SafeArrayGetElemsize.return_value = size
        ole.SafeArrayGetVartype.side_effect = lambda a, v: setattr(v._obj, "value", 5)
        ole.SafeArrayGetUBound.side_effect = lambda a, d, v: setattr(v._obj, "value", count - 1)
        ole.SafeArrayGetElement.side_effect = lambda a, i, v: setattr(v._obj, "value", i._obj.value)
        with patch.object(uia, "_get", return_value=ctypes.c_void_p(1)), \
                patch.object(uia, "_ole", ole, create=True), patch.object(ctypes, "oledll", create=True) as dll:
            dll.oleaut32 = ole
            rect = uia._bounds(None, lambda: False)
            assert rect == ((4, 5, 6, 7) if count == 8 else None)
            assert ole.SafeArrayGetElement.call_count == (4 if count == 8 else 0)
            ole.SafeArrayDestroy.assert_called_once()


def _test_worker(ready, entered, pipe):
    ready.set()

    def read(hwnd, stopped):
        if hwnd == 1:
            entered.set()
            Event().wait()
        return uia.Selection("Invoice 100", None, True)
    with patch.object(uia, "read", read):
        uia.serve(pipe)


@contextmanager
def test_controller(app):
    # 真正启动和回收子进程，只替代子进程内部的 UIA 提供程序。
    ctx = get_context("spawn")
    ready, entered = ctx.Event(), ctx.Event()
    ctrl = SelectionController(app)
    with patch.object(uia, "serve", partial(_test_worker, ready, entered)):
        ctrl.prepare()
        try:
            wait(app, ready.is_set, "取词进程未启动")
            yield ctrl, ready, entered
        finally:
            ctrl.shutdown()


def check_reader(app):
    if sys.platform == "win32":
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(check_windows_com).result(timeout=5)
    with patch.object(uia, "foreground", return_value=10), patch.object(uia, "_user", create=True), \
            patch.object(uia, "_allowed", return_value=False), patch.object(uia, "_automation") as automation:
        assert uia.read(10, lambda: False) is None
        automation.assert_not_called()
    with patch.object(uia, "_integer", return_value=0), patch.object(uia, "_ranges"):
        assert uia._selected(None, None, lambda: False) is None
    with patch.object(uia, "_integer", return_value=1), patch.object(uia, "_ranges") as ranges:
        assert uia._selected(None, None, lambda: False) is None
        ranges.assert_not_called()
    assert uia.normalize(" \t\n", None) is None
    assert uia.normalize("  " + "中" * 3000 + " ", None).truncated is False
    assert uia.normalize("  " + "中" * 3001, None) == uia.Selection("中" * 3000, None, True)

    with test_controller(app) as (ctrl, ready, entered), patch.object(uia, "foreground", return_value=1) as fg, \
            patch("selection.card.translation_installed", return_value=(False, "")):
        for _ in range(2):
            old = ctrl.worker
            ready.clear()
            entered.clear()
            start = monotonic()
            for _ in range(20):
                ctrl.trigger()
            assert monotonic() - start < .15
            wait(app, entered.is_set, "未进入阻塞调用")
            QTest.qWait(330)
            assert not ctrl.timer.isActive() and ctrl.card is None
            wait(app, ready.is_set, "超时后进程未恢复")
            assert old is not ctrl.worker and old._closed
        fg.return_value = 2
        ctrl.trigger()
        wait(app, lambda: ctrl.card and ctrl.card.isVisible(), "两次阻塞后正常窗口划词失效")
        ctrl.dismiss()
        fg.return_value = 1
        entered.clear()
        ctrl.trigger()
        wait(app, entered.is_set, "未进入截图前读取")
        check_capture(app, ctrl)
        ctrl.card.deleteLater()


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


def check_conflict(app, config):
    from main import _bind_hotkeys
    from tray import GlobalHotkey
    from tray.hotkey import MOD_ALT, MOD_NOREPEAT

    config.clear()
    config.setValue("theme", "light")
    manager = GlobalHotkey(app)
    with patch("tray.hotkey._user32") as user, patch("tray.hotkey.show_message"), \
            patch("settings.dialog.get_settings", return_value=config), \
            patch("settings.dialog._write_autostart"), patch("settings.dialog.show_message") as warning:
        user.RegisterHotKey.side_effect = lambda h, i, m, key: key not in (ord("Q"), ord("W"))
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            apply, _ = _bind_hotkeys(manager, dict.fromkeys(HOTKEY_DEFAULTS), config, Mock())
        assert user.RegisterHotKey.call_args.args[2:] == (MOD_ALT | MOD_NOREPEAT, ord("Q"))
        calls = user.RegisterHotKey.call_count
        dialog = SettingsDialog(apply_hotkeys=apply)
        assert "未启用" in dialog._hotkeys["selection"].property("text")
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        dialog._save()
        assert dialog.result() and config.value("theme") == "dark"
        assert user.RegisterHotKey.call_count == calls
        warning.assert_not_called()
        dialog.deleteLater()
        dialog = SettingsDialog(apply_hotkeys=apply)
        dialog._hotkeys["selection"].setKeySequence("Alt+W")
        dialog._save()
        assert not dialog.result() and config.value("hotkey/selection") == "Alt+Q"
        assert warning.call_args.args[1] == "快捷键冲突"
        dialog.deleteLater()
        user.RegisterHotKey.side_effect = [False, True]
        with patch("tray.hotkey.sys") as system, patch.object(ctypes, "get_last_error", return_value=87, create=True):
            system.platform = "win32"
            assert manager.register("Alt+Q", Mock(), no_repeat=True)
        assert user.RegisterHotKey.call_args.args[2] == MOD_ALT
        manager.unregister()
    config.clear()
    apply_theme(app, "light")


def check_parts():
    from selection.card import _parts
    from translation.service import prompt_for

    def echo(text, source, target, cancel, *, on_delta, on_stage):
        assert prompt_for(text, source, target)
        on_delta(text.strip())
        return text.strip()

    for token in ("100.50", "2026-12-13", "INV-100.50/A", "2026年12月13日", "1,234.56",
                  "Dec. 13, 2026", "13 December 2026", "2026 年 12 月 13 日",
                  "￥１，２３４．５６", "INV－2026－001", "ＡＢＣ-1234", "2026．12．13", "二〇二六年十二月十三日",
                  "（2026）沪01民初123号", "USD 100.50", "Dec 13,2026", "2026-12-13 14:36:00",
                  "2026-12-13T14:36:00+08:00"):
        for offset in range(1, len(token.encode())):
            count, spaces = divmod(3600 - offset, 3)
            source = "文" * count + " " * spaces + token + " 元整"
            parts = list(_parts(source))
            assert "".join(parts) == source
            assert sum(token in part for part in parts) == 1, (token, offset)
            assert all(len(prompt_for(part, "zh", "en").encode()) <= 3800 for part in parts)
        for prefix in ("文" * 1198 + " ", "文" * 1199):
            text = prefix + token + " 元整。  \t" + "文" * 1200 + "\n\n尾段"
            parts = list(_parts(text))
            assert "".join(parts) == text and any(token in p for p in parts)
            task = TranslationTask.for_text(text, None, iter(parts))
            task.client = Mock(translate=echo)
            streamed, final = [], []
            task.streamed.connect(lambda index, chunk: streamed.append(chunk))
            task.updated.connect(lambda index, result, note, hint: final.append((result, hint)))
            task.run()
            assert "".join(streamed) == text and final == [(text, False)]
            task.deleteLater()


def check_stream_selection():
    from selection.card import SelectionCard, _parts
    from translation import TranslationService

    card = SelectionCard()
    root = card.root
    output = root.findChild(QQuickItem, "output")
    service = TranslationService()
    server = service._server = Mock()
    server.process.poll.return_value = None
    for separator in (" ", "  \t", "\n\n", "\r\n", "\u00a0"):
        source = "文" * 1198 + separator + "100.50 元整"
        server.stream.side_effect = [
            [" ", "Al", "pha\n"],
            ["\t100.", "50 ", "paid", " ", "today "],
        ]
        task = TranslationTask.for_text(source, None, _parts(source))
        task.client = service
        streamed, final = [], []
        task.streamed.connect(lambda index, chunk: streamed.append(chunk))
        task.updated.connect(lambda index, result, note, hint: final.append(result))
        task.run()
        root.clearOutput()
        for chunk in streamed:
            root.appendChunk(chunk)
        start = root.property("result").index("100.50")
        output.select(start, start + 6)
        assert output.property("selectedText") == "100.50"
        root.finishOutput(final[0])
        assert output.property("selectedText") == "100.50", output.property("selectedText")
        assert "".join(streamed) == final[0] == "Alpha" + separator + "100.50 paid today"
        task.deleteLater()
    service.shutdown()
    card.deleteLater()


def check_card(app, config):
    session = TranslationTask.session()
    selection = uia.Selection("Invoice 100", None, True)
    stream = Stream()
    app.clipboard().setText("原有剪贴板内容")
    with patch.object(session.client, "translate", stream.translate), \
            patch("selection.card.translation_installed", return_value=(True, "")), \
            test_controller(app) as (ctrl, _, _):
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
            assert item("copy").property("glyph") == "check"

        assert app.clipboard().text() == "原有剪贴板内容"
        assert stream.calls[0][:3] == ("Invoice 100", "en", "zh")
        assert "选区过长，仅翻译部分内容" in item("footer").property("text")
        ctrl.trigger()
        QTest.qWait(30)
        assert card.isVisible() and len(stream.calls) == 1 and not stream.calls[0][3].is_set()
        assert item("stop").property("glyph") == "stop"
        assert item("copy").property("glyph") == "copy"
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
        stream.result = "host-error"
        card.present(selection)
        wait(app, lambda: not card.task, "断流未结束")
        assert root.property("status") == "未完成 · 连接中断"
        copy("译文")
        stream.result = "译文"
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
        ctrl.dismiss()
        for action in ("escape", "deactivate", "capture"):
            ctrl.trigger()
            wait(app, lambda: root.property("result") == "译", "外部重新选词未显示首字")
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
        check_uia_ranges()
        check_reader(app)
        check_stream_selection()
        check_parts()
        check_conflict(app, config)
        check_position()
        check_keys(config)
        try:
            with patch.object(uia, "foreground", return_value=10):
                check_card(app, config)
        finally:
            TranslationTask.session().shutdown()
    print("PASS 限长与内嵌 NUL、密码拦截、连续挂起回收、热键冲突与防重复、金额分段、断流复制、跨屏与截图")


if __name__ == "__main__":
    main()
