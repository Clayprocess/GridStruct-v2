"""离屏检查划词入口、选区保护、真实 Qt Quick 卡片与共享翻译任务。"""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import ctypes
from functools import partial
from multiprocessing import Pipe, get_context
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Timer
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from capture import ScreenshotFlow
from selection import SelectionController, uia
from selection.card import _anchor, placement
from settings import SettingsDialog, stored_hotkeys
from styles import apply_theme
from tools.check_translation_ui import Stream, wait
from translation import TranslationError
from tray import HOTKEY_DEFAULTS
from ui import TranslationTask

OUTPUT = ROOT / ".scratch" / "selection_card"
STAGE2 = ROOT / ".scratch" / "selection_stage2"


def check_gestures():
    from selection.gesture import Gesture, _external

    gesture = Gesture(500)
    def click_at(t, start=(10, 10), end=(10, 10), window=20):
        gesture.press(window, start, t)
        return gesture.release(20, end, t + 40)

    assert not click_at(10)
    assert click_at(130) and click_at(230)
    assert not click_at(1200, end=(17, 10))
    assert not click_at(1350, start=(22, 10), end=(22, 10))
    assert click_at(2000, end=(18, 10))
    assert not click_at(2200, end=(18, 10), window=21)
    assert not click_at(2300, end=(18, 10), window=None)
    gesture.press(20, (10, 10), 2500)
    gesture.reset()
    assert not gesture.release(20, (100, 10), 2550)
    with patch.object(uia, "foreground", return_value=20), patch.object(uia, "window_pid", return_value=os.getpid()):
        assert _external((10, 10)) is None
        assert uia.read(20, lambda: False, app_pid=os.getpid(), clipboard=True) is None
    with patch.object(uia, "_user", create=True) as user, patch.object(uia, "_get"), \
            patch.object(uia, "_interface"), patch.object(uia, "_integer") as value:
        user.GetAncestor.return_value = 20
        user.WindowFromPoint.return_value = 21
        for hit in (2, 6, 7, 1):
            user.SendMessageTimeoutW.side_effect = lambda *args: setattr(args[-1]._obj, "value", hit) or 1
            for control in (50000, 50014, 50027, 50037, 50020):
                value.side_effect = [control, 0]
                assert uia._client_area(None, None, 20, (1, 2)) == (hit == 1 and control == 50020)
    with patch.object(uia, "_automation"), patch.object(uia, "_client_area", return_value=True), \
            patch.object(uia, "_interface"), patch.object(uia, "_get"), patch.object(uia, "_allowed", return_value=True), \
            patch.object(uia, "window_pid", return_value=19), \
            patch.object(uia, "_integer", side_effect=lambda obj, slot: {20: 19, 35: 0}[slot]), \
            patch.object(uia, "foreground", return_value=10), patch.object(uia, "_selected") as selected:
        stale = uia.Selection("旧选区", (350, 350, 100, 20))
        selected.return_value = stale
        assert not uia.read(10, lambda: False, points=((20, 10), (80, 10)))
        assert uia.read(10, lambda: False, points=((450, 350), (350, 360))) == stale
        assert uia.read(10, lambda: False) == stale
        selected.return_value = uia.Selection("无位置")
        assert not uia.read(10, lambda: False, points=((20, 10), (80, 10)))


def check_copy_guard():
    for name in ("WindowsTerminal cmd powershell pwsh conhost mintty wezterm wezterm-gui alacritty kitty "
                 "Code cursor pycharm pycharm64 idea idea64 devenv sublime_text 1Password Bitwarden KeePass "
                 "KeePassXC GridStruct-V2 ms-teams Teams Zoom CptHost zWebView2Agent zCefAgent").split():
        assert not uia.copy_allowed("C:\\Apps\\" + name.swapcase() + ".EXE")
    assert not uia.copy_allowed("GridStruct-Doc.exe")
    for name in ("WeChat", "chrome", "msedgewebview2", "WINWORD", "AcroRd32", "notepad"):
        assert uia.copy_allowed(name + ".exe")
    assert not uia.copy_allowed("")
    fallback = Mock(return_value="允许复制")
    with patch.object(uia, "_ranges", return_value=None), patch.object(uia, "_integer") as password:
        password.return_value = 1
        assert not uia._selected(None, None, lambda: False, fallback)
        password.return_value = 0
        assert not uia._selected(None, None, lambda: True, fallback)
        assert not uia._selected(None, None, lambda: False)
        fallback.assert_not_called()
        assert uia._selected(None, None, lambda: False, fallback) == "允许复制"
    with patch.object(uia, "focused_window", return_value=30), patch.object(uia, "window_pid", return_value=3):
        for denied in (1, 2, 3):
            with patch.object(uia, "_allowed", side_effect=lambda pid, copying: pid != denied):
                assert not uia._copy_target(10, 1, 2, 9, (1, 2))
    with patch.object(uia, "_user", create=True) as user:
        def get_info(_, info):
            info._obj.active = 10
            info._obj.focus = 20
            return True
        user.GetGUIThreadInfo.side_effect = get_info
        user.GetClassNameW.side_effect = lambda h, name, size: setattr(name, "value", "RichEdit20W") or 11
        user.GetWindowLongW.return_value = 0x20
        assert not uia.focused_window(10)
        user.GetWindowLongW.return_value = 0
        assert uia.focused_window(10) == 20


def check_copy_focus():
    from selection import clipboard

    def read():
        return uia.read(10, lambda: False, clipboard=True, app_pid=99)

    with patch.object(uia, "foreground", return_value=10), patch.object(uia, "window_pid", return_value=7), \
            patch.object(uia, "_allowed", return_value=True), patch.object(uia, "focused_window", return_value=11), \
            patch.object(uia, "_automation"), patch.object(uia, "_interface", lambda stack, obj: obj), \
            patch.object(uia, "_ranges", return_value=None), patch.object(uia, "_runtime_id", side_effect=lambda s, e: e), \
            patch.object(uia, "_get") as get, patch.object(uia, "_integer") as integer, \
            patch.object(clipboard, "_user", create=True) as user, patch.object(clipboard, "_snapshot") as snapshot, \
            patch.object(clipboard, "_kernel", create=True), \
            patch.object(clipboard, "_send_copy", return_value=False) as send:
        user.GetAsyncKeyState.return_value = 0
        user.GetClipboardSequenceNumber.return_value = 42
        get.side_effect = lambda obj, slot, *args, **kw: element if slot == 8 else ctypes.c_int(args[0] == args[1])
        integer.side_effect = lambda obj, slot: 7 if slot == 20 else password

        def change(saved):
            nonlocal element, password
            if case == "missing":
                element = ()
            if case in ("new", "newPassword"):
                element = (7, 2)
            if case in ("password", "newPassword"):
                password = 1
            return True

        snapshot.side_effect = change
        for case in ("password", "newPassword", "new", "missing", "unchanged"):
            element, password = (7, 1), 0
            target = read()
            assert isinstance(target, uia.CopyTarget)
            send.reset_mock()
            clipboard.copy_selection(target, 100, lambda: False, lambda original: read() == original)
            assert send.call_count == int(case == "unchanged"), case


def check_clipboard(app):
    from selection import clipboard

    target = uia.CopyTarget(10, 11, frozenset({19}), (19, 1))
    original = {13: "原内容".encode("utf-16-le"), 0xc100: b"<b>HTML</b>", 15: b"files", 8: bytes(range(256))}
    memory = {}

    def allocate(value):
        handle = len(memory) + 1
        memory[handle] = ctypes.create_string_buffer(value)
        return handle

    with patch.object(ctypes, "set_last_error", create=True), \
            patch.object(ctypes, "get_last_error", return_value=0, create=True), \
            patch.object(clipboard, "_user", create=True) as user, \
            patch.object(clipboard, "_kernel", create=True) as kernel, \
            patch.object(clipboard, "_duplicate", create=True) as duplicate, \
            patch.object(clipboard, "sleep") as sleep, patch.object(clipboard, "monotonic", side_effect=lambda: now), \
            patch.object(uia, "_allowed", return_value=True), patch.object(uia, "foreground", return_value=10), \
            patch.object(uia, "focused_window", return_value=11) as focus, \
            patch.object(uia, "_allowed_image", side_effect=lambda pid, **kw: "editor" if pid == 19 else "other"), \
            patch.object(uia, "window_pid", side_effect=lambda h: 19 if h in (10, 11, 12) else 20):
        kernel.GetTickCount.return_value = 42
        kernel.GlobalSize.side_effect = lambda h: len(memory[h.value])
        user.GetClassNameW.side_effect = lambda hwnd, name, n: setattr(
            name, "value", "CLIPBRDWNDCLASS" if case in ("ole", "foreignOle", "render", "foreignRender") else "Edit") or 1
        def input_time(info):
            if case == "newBeforeSample" and sequence == 2:
                write()
                user_input.set()
            info._obj.time = last_input
            return 1

        user.GetLastInputInfo.side_effect = input_time
        kernel.GlobalLock.side_effect = lambda h: ctypes.addressof(memory[h.value])
        duplicate.side_effect = lambda h, fmt, flags: allocate(memory[h.value].raw[:-1])
        user.GetAsyncKeyState.return_value = 0
        user.GetClipboardFormatNameW.side_effect = lambda fmt, name, n: setattr(name, "value", "HTML Format")
        user.CountClipboardFormats.side_effect = lambda: len(data)
        user.EnumClipboardFormats.side_effect = lambda fmt: next(formats)
        user.GetClipboardSequenceNumber.side_effect = lambda: (
            0 if case == "noSequence" and sequence > 1 and now < 3 else sequence)
        user.GetClipboardOwner.side_effect = lambda: owner
        def open_clipboard(window):
            if case == "newAtLock" and sequence == 2:
                write()
                user_input.set()
            return sequence == 1 or now >= locked_until

        user.OpenClipboard.side_effect = open_clipboard

        def write():
            nonlocal sequence
            sequence += 1
            data.clear()
            if case != "nontext":
                data[13] = allocate(("选" * 3001 + "\0").encode("utf-16-le"))

        def send(n, events, size):
            nonlocal sequence, last_input
            assert n == 4
            assert all(event.keyboard.time == 0 for event in events)
            if case != "lateTick":
                last_input = 58 if case == "tick" else 42
            assert [(e.keyboard.key, e.keyboard.flags) for e in events] == [(17, 0), (67, 0), (67, 2), (17, 2)]
            if case not in ("late", "unchanged"):
                write()
                if case in ("newBeforeReturn", "newSameTick"):
                    write()
                    if case == "newBeforeReturn":
                        last_input = 74
                    else:
                        user_input.set()
                if case == "multi":
                    data[0xc100] = allocate(b"<p>text</p>")
                    sequence += 3
            return 4

        def tick(delay):
            nonlocal now, failing, last_input, sequence
            now += delay
            if case == "lockedMulti" and sequence == 2:
                data[0xc100] = allocate(b"<p>text</p>")
                sequence += 3
            if case == "lateTick":
                last_input = 58
            if case == "input":
                last_input = 43
            if delay == .04:
                if case in ("cancelBackoff", "cancelTransient", "newBackoff"):
                    ctrl.dismiss()
                if case == "cancelTransient":
                    failing = False
                if case == "inputBackoff":
                    last_input = 43
                if case == "newBackoff":
                    write()
            if (case == "late" and now >= .6 and sequence == 1) or (case == "same" and sequence == 2):
                write()

        def get(fmt):
            nonlocal sequence, owner
            if case in ("render", "foreignRender") and sequence == 2:
                sequence += 1
                if case == "foreignRender":
                    owner = 13
            if case == "during" and sequence == 2:
                write()
            if case == "error" and sequence == 2:
                raise OSError("读取失败")
            return data.get(fmt)

        def empty():
            nonlocal owner, sequence
            data.clear()
            owner = 100
            sequence += 1
            return True

        def restore(fmt, handle):
            nonlocal sequence
            if failing and (case not in ("failDIB", "retryChanged") or fmt == 8):
                return 0
            sequence += 1
            data[fmt] = handle.value
            return handle.value

        def recheck(original):
            nonlocal sequence
            if case == "changed":
                sequence += 1
            return case != "timeout"

        user.GetClipboardData.side_effect = get
        user.EmptyClipboard.side_effect = empty
        user.SetClipboardData.side_effect = restore
        user.SendInput.side_effect = send
        sleep.side_effect = tick
        for case in ("render", "foreignRender", "lateTick", "newBeforeReturn", "newSameTick",
                     "newBeforeSample", "newAtLock", "noSequence",
                     "normal", "ole", "foreignOle", "multi", "lockedMulti", "tick", "nontext",
                     "changed", "focus", "unknown", "cancel", "foreign", "empty",
                     "same", "during", "after", "otherWindow", "late", "busy", "failAll", "failDIB",
                     "locked", "retryChanged", "error", "timeout", "input", "unchanged"):
            data = {fmt: allocate(value) for fmt, value in original.items()}
            if case == "empty":
                data.clear()
            if case == "unknown":
                data[0x200] = allocate(b"private")
            formats = iter(data)
            now, sequence = 0, 1
            user_input = Event()
            last_input = 42 if case in ("normal", "tick", "lateTick") else 26
            locked_until = {"busy": 1.6, "locked": 4, "lockedMulti": .03}.get(case, 0)
            failing = case in ("failAll", "failDIB", "retryChanged")
            owner = {"foreign": 13, "foreignOle": 13, "ole": 12, "render": 12, "foreignRender": 12, "otherWindow": 12}.get(case, 11)
            user.reset_mock()
            kernel.reset_mock()
            focus.return_value = 99 if case == "focus" else 11

            def cancelled():
                return case == "cancel" or case == "after" and sequence > 1

            result = clipboard.copy_selection(target, 100, cancelled, recheck, lambda locked_at=None: user_input.is_set())
            if case in ("changed", "focus", "cancel", "timeout"):
                user.SendInput.assert_not_called()
                assert result is None
                continue
            user.SendInput.assert_called_once()
            if case in ("newBeforeReturn", "newSameTick", "newBeforeSample", "newAtLock", "input"):
                assert isinstance(result, clipboard.Recovery) and result.saved
                assert not result.retry()
                if case == "newAtLock":
                    write()
                    assert not result.retry(confirmed=True) and result.changed
                user.EmptyClipboard.assert_not_called()
                assert user.GetClipboardData.call_count == len(original)
                kernel.GlobalFree.assert_not_called()
                result.release()
                continue
            if case in ("foreign", "foreignOle", "foreignRender", "same", "during", "otherWindow", "unchanged"):
                user.EmptyClipboard.assert_not_called()
                assert result is None and 13 in data
                continue
            if case == "noSequence":
                assert isinstance(result, clipboard.Recovery) and result.saved
                assert not result.retry() and not result.retry(confirmed=True)
                now = 3
                assert not result.retry(confirmed=True)
                user.EmptyClipboard.assert_not_called()
                kernel.GlobalFree.assert_not_called()
                assert result.retry(confirmed=True)
                user.EmptyClipboard.assert_called_once()
            elif failing or case == "locked":
                assert isinstance(result, clipboard.Recovery) and result.saved
                kernel.GlobalFree.assert_not_called()
                assert user.OpenClipboard.call_count >= 5
                if case == "retryChanged":
                    write()
                    assert not result.retry() and result.changed and 13 in data
                    result.release()
                    kernel.GlobalFree.assert_called_once()
                    continue
                locked_until, failing = 0, False
                if case == "locked":
                    assert not result.retry()
                assert result.retry(confirmed=True) and not result.saved
                user.EmptyClipboard.assert_called_once()
            else:
                empty_result = case in ("nontext", "busy", "error", "after")
                assert result == (None if empty_result else uia.Selection("选" * 3000, None, True)), case
            if case == "empty":
                user.EmptyClipboard.assert_not_called()
                continue
            assert {fmt: memory[h].raw[:-1] for fmt, h in data.items()} == original

        # 模拟已清空且首次写回全部失败。覆盖工作线程退避与主线程接收之间的两处取消。
        def confirm(*args, **kwargs):
            nonlocal failing
            assert not data and user.SetClipboardData.call_count == 4 * len(original)
            kernel.GlobalFree.assert_not_called()
            with patch.object(ctrl, "prepare") as prepare:
                ctrl.trigger(hotkey=True)
                prepare.assert_not_called()
            failing = False
            return True

        for case in ("cancelBackoff", "cancelAtUI", "cancelTransient", "newBackoff", "quit", "inputBackoff", "blur"):
            ctrl = SelectionController(app)
            ctrl.hwnd = target.hwnd
            ctrl.cancel_copy = Event()
            ctrl.copy_job = Future()
            data = {fmt: allocate(value) for fmt, value in original.items()}
            formats = iter(data)
            now, sequence, owner, failing, last_input = 0, 1, 11, True, 42
            user.reset_mock()
            kernel.reset_mock()
            with patch("selection.controller.ask_confirmation", side_effect=confirm) as ask, \
                    patch("selection.controller.show_message") as warning, patch.object(ctrl, "_present") as present:
                result = clipboard.copy_selection(target, 100, ctrl.cancel_copy.is_set, recheck)
                ctrl.copy_job.set_result(result)
                if case == "cancelAtUI":
                    ctrl.dismiss()
                if case != "quit":
                    with patch.object(uia, "foreground", return_value=20 if case == "blur" else target.hwnd):
                        ctrl._check_copy()
                if case == "quit":
                    failing = False
                ctrl.shutdown()
                user.EmptyClipboard.assert_called_once()
                present.assert_not_called()
                if case == "newBackoff":
                    warning.assert_called_once()
                    ask.assert_not_called()
                    assert list(data) == [13] and user.SetClipboardData.call_count == len(original)
                    continue
                warning.assert_not_called()
                assert ask.call_count == int(case not in ("cancelTransient", "quit")), case
                kernel.GlobalFree.assert_not_called()
                assert {fmt: memory[h].raw[:-1] for fmt, h in data.items()} == original, case


def check_copy_queue(app, case):
    from selection import clipboard

    ctrl = SelectionController(app)
    ctrl.clipboard = True
    ctrl.worker = Mock()
    ctrl.worker.is_alive.return_value = False
    ctrl.pipe, child = Pipe()
    ctrl._recheck = lambda target: True
    ctrl._show = Mock()
    sent, locked = Event(), Event()
    sequence, tick, content = 101, 4000, "原文"
    delayed_input = case in ("sameTick", "nextTick", "onlyUser", "queuedQuit", "blockedUI", "blockedQuit")

    def snapshot(saved):
        saved[13] = 987
        return True

    def write(text):
        nonlocal content, sequence
        sequence += 4 if case in ("multiClickQuit", "multiSlowQuit") else 1
        content = text

    def send(*args):
        nonlocal tick, sequence
        tick = 4016
        if case in ("slowQuit", "multiSlowQuit"):
            Timer(.55, write, ("选区",)).start()
        elif case != "onlyUser":
            write("选区")
        if delayed_input:
            write("用户新复制")
            if case == "nextTick":
                tick += 16
            if case != "blockedUI":
                QTimer.singleShot(0, ctrl, lambda: ctrl.copy_guard.input("key", None, 0))
        if case == "multi":
            sequence += 3
        sent.set()
        return 4

    def unlock():
        if sequence != 101:
            locked.set()
        return True

    def restore(fmt, handle):
        assert handle.value == 987
        write("原文")
        return handle.value

    with child, patch.object(clipboard, "sys", SimpleNamespace(platform="win32")), \
            patch.object(clipboard, "_user", create=True) as user, \
            patch.object(clipboard, "_kernel", create=True) as kernel, \
            patch.object(clipboard, "_last_input", lambda: tick), patch.object(clipboard, "_snapshot", snapshot), \
            patch.object(clipboard, "_read_text", side_effect=lambda: uia.Selection(content)) as read, \
            patch.object(uia, "_allowed", return_value=True), patch.object(uia, "window_pid", return_value=19), \
            patch.object(uia, "foreground", return_value=10), patch.object(uia, "focused_window", return_value=11), \
            patch("selection.gesture.register", return_value=True), \
            patch("selection.controller.ask_confirmation", return_value=False) as ask:
        kernel.GetTickCount.return_value = 4016
        user.GetClipboardOwner.return_value = 11
        user.GetClipboardSequenceNumber.side_effect = lambda: sequence
        user.GetAsyncKeyState.return_value = 0
        user.SendInput.side_effect = send
        user.CloseClipboard.side_effect = unlock
        user.SetClipboardData.side_effect = restore
        ctrl.trigger(hotkey=True)
        child.recv()
        child.send(uia.CopyTarget(10, 11, frozenset({19}), (19, 1)))
        ctrl._poll()
        assert sent.wait(1)
        if case not in ("slowQuit", "multiSlowQuit"):
            assert locked.wait(1)
        if case in ("blockedUI", "blockedQuit", "blockedClean"):
            result = ctrl.copy_job.result(timeout=2)
            assert isinstance(result, clipboard.Recovery) and result.saved
            assert not result.retry()
            kernel.GlobalFree.assert_not_called()
            if case == "blockedUI":
                ctrl._check_copy()
            ctrl.shutdown()
        elif case in ("sameTick", "nextTick", "onlyUser", "multi"):
            # 输入通知已投递，但主线程尚未消费。后台不能根据经过的时间认领第二次复制。
            Event().wait(.08)
            read.assert_not_called()
            user.EmptyClipboard.assert_not_called()
            wait(app, lambda: not ctrl.copy_job, "等待剪贴板事务超时")
            ctrl.shutdown()
        else:
            if case == "newQuit":
                write("用户新复制")
            if case not in ("slowQuit", "multiSlowQuit", "queuedQuit"):
                tick += 16
                ctrl.copy_guard.input("down", (1, 2), 0)
            QTimer.singleShot(0, app.quit)
            app.exec()
        if delayed_input or case == "newQuit":
            assert content == "用户新复制"
            user.EmptyClipboard.assert_not_called()
            kernel.GlobalFree.assert_called_once()
        else:
            assert content == "原文"
            user.SetClipboardData.assert_called_once()
            kernel.GlobalFree.assert_not_called()
        assert read.call_count == ctrl._show.call_count == int(case == "multi")
        assert ask.call_count == int(delayed_input and case != "blockedQuit")


def check_quit_during_copy(app):
    from selection import clipboard

    ctrl = SelectionController(app)
    ctrl.copy_window = QWidget()
    ctrl.cancel_copy = Event()
    target = uia.CopyTarget(10, 11, frozenset({19}), (19, 1))
    locked = Event()

    def snapshot(saved):
        saved[13] = 987
        return True

    def after_lock(delay):
        assert delay == .02
        locked.set()
        assert ctrl.cancel_copy.wait(3)

    with patch.object(clipboard, "_user", create=True) as user, \
            patch.object(clipboard, "_kernel", create=True) as kernel, \
            patch.object(clipboard, "_last_input", return_value=42), \
            patch.object(clipboard, "_snapshot", snapshot), patch.object(clipboard, "sleep", after_lock), \
            patch.object(uia, "_allowed", return_value=True), patch.object(uia, "window_pid", return_value=19), \
            patch.object(uia, "foreground", return_value=10), patch.object(uia, "focused_window", return_value=11), \
            patch("selection.controller.ask_confirmation") as modal:
        kernel.GetTickCount.return_value = 42
        user.GetClipboardOwner.return_value = 11
        user.GetClipboardSequenceNumber.side_effect = lambda: 102 if user.SendInput.called else 101
        user.GetAsyncKeyState.return_value = 0
        user.SendInput.return_value = 4
        job = ctrl.copy_job = ctrl.executor.submit(
            clipboard.copy_selection, target, int(ctrl.copy_window.winId()), ctrl.cancel_copy.is_set,
            lambda target: True, lambda locked_at=None: ctrl.copy_input.is_set())
        assert locked.wait(2)
        QTimer.singleShot(0, app.quit)
        app.exec()
        assert job.result() is None and ctrl.copy_window is None
        user.GetClipboardData.assert_not_called()
        user.EmptyClipboard.assert_called_once()
        user.SetClipboardData.assert_called_once()
        assert user.SetClipboardData.call_args.args[1].value == 987
        kernel.GlobalFree.assert_not_called()
        modal.assert_not_called()


def check_badge(app):
    from selection import gesture

    stream = Stream()
    with test_controller(app) as (ctrl, _, _), patch.object(uia, "foreground", return_value=10), \
            patch.object(gesture, "register"), patch.object(gesture, "_external", return_value=None), \
            patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask.session().client, "translate", stream.translate):
        ctrl.configure(True, True)
        with patch.object(gesture, "_external", return_value=(10, 0, 0, 800, 800)):
            ctrl.monitor.input("down", (10, 10), 0)
            ctrl.monitor.input("up", (10, 10), 10)
            assert not ctrl.monitor.delay.isActive()
            ctrl.monitor.input("down", (10, 10), 90)
            ctrl.monitor.input("up", (10, 10), 100)
            assert ctrl.monitor.delay.isActive()
            ctrl.dismiss()
            assert not ctrl.monitor.delay.isActive()
            ctrl.monitor.input("down", (10, 10), 200)
            ctrl.monitor.input("wheel", (15, 220), 1100)
            ctrl.monitor.input("up", (80, 460), 3200)
            assert ctrl.monitor.delay.isActive()
            assert ctrl.monitor.delay.interval() > 100
            wait(app, lambda: ctrl.badge and ctrl.badge.isVisible(), "跨段拖选后未出圆标")
            assert ctrl.points == ((10, 10), (80, 460))
            ctrl.dismiss()
            ctrl.monitor.input("down", (80, 460), 3300)
            ctrl.monitor.input("up", (10, 10), 5200)
            assert ctrl.monitor.delay.isActive()
            ctrl.monitor.input("key", None, 5300)
            assert not ctrl.monitor.delay.isActive()
            ctrl.monitor.input("down", (10, 10), 5500)
            ctrl.monitor.input("up", (70, 10), 5600)
            wait(app, lambda: ctrl.badge and ctrl.badge.isVisible(), "拖选后未出圆标")
            ctrl.dismiss()
        def show():
            ctrl.probe(10, ((20, 20), (50, 20)))
            wait(app, lambda: ctrl.badge and ctrl.badge.isVisible(), "自动圆标没有出现")
            return ctrl.badge

        ctrl.update_hotkey("selection", "Alt+T")
        badge = show()
        assert badge.toolTip() == "划词翻译 (Alt+T)"
        ctrl.update_hotkey("selection", "F9")
        assert badge.toolTip() == "划词翻译 (F9)"
        ctrl.update_hotkey("selection", "")
        assert badge.toolTip() == "划词翻译"
        assert not ctrl.card and not stream.calls
        assert badge.windowFlags() & Qt.WindowDoesNotAcceptFocus
        assert badge.testAttribute(Qt.WA_ShowWithoutActivating)
        assert badge.size() == QSize(28, 28)
        ctrl.monitor.input("down", (badge.x() + 14, badge.y() + 14), 500)
        assert badge.selection
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            QTest.qWait(220)
            assert badge.grabFramebuffer().save(str(STAGE2 / f"badge-{mode}.png"))
        QTest.mouseClick(badge, Qt.LeftButton)
        wait(app, lambda: ctrl.card and ctrl.card.root.property("result") == "译", "点击后未开始翻译")
        assert not badge.isVisible() and stream.calls[0][0] == "Invoice 100"
        check_capture(app, ctrl)
        wait(app, lambda: not TranslationTask.session().active, "截图前未停止翻译")
        show()
        check_capture(app, ctrl)
        assert not badge.isVisible()
        for event in ("wheel", "key", "right", "middle", "down"):
            show()
            ctrl.monitor.input(event, (500, 500), 100)
            QTest.qWait(250)
            assert not badge.isVisible() and not badge.selection
        show()
        badge.timeout.timeout.emit()
        QTest.qWait(250)
        assert not badge.isVisible() and not badge.selection
        show()
        ctrl.configure(False, False)
        assert not badge.isVisible() and not ctrl.monitor
        ctrl.card.deleteLater()
        badge.deleteLater()


def check_windows_com():
    # 不读取 CI 桌面上的选区。实际验证 MTA、COM 虚表及释放顺序。
    from selection import clipboard, gesture
    wide = ctypes.sizeof(ctypes.c_void_p) == 8
    assert ctypes.sizeof(clipboard._Input) == (40 if wide else 28)
    assert ctypes.sizeof(gesture._Input) == (48 if wide else 40)
    assert ctypes.sizeof(uia._ThreadInfo) == (72 if wide else 48)
    with ExitStack() as stack:
        automation = uia._automation(stack)
        desktop = uia._interface(stack, uia._get(automation, 5))
        assert not uia._integer(desktop, 35)


def check_drag_badge(app, text):
    from selection import gesture

    ctrl = SelectionController(app)
    ctrl.worker = Mock()
    ctrl.worker.is_alive.return_value = False
    ctrl.pipe = Mock()

    def query(request):
        hwnd, deadline, options = request
        ctrl.pipe.recv.return_value = uia.read(hwnd, lambda: monotonic() >= deadline, **options)

    ctrl.pipe.send.side_effect = query
    ctrl.pipe.poll.return_value = True
    with patch.object(gesture, "register", return_value=True), \
            patch.object(gesture, "_external", return_value=(10, 0, 0, 800, 800)), \
            patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask, "start") as launch:
        ctrl.configure(True, True)
        app.clipboard().setText("保留剪贴板")
        for start, end, visible in (((303, 213), (311, 213), False),
                                    ((311, 213), (303, 213), False),
                                    ((150, 213), (311, 213), True)):
            ctrl.pipe.reset_mock()
            ctrl.monitor.input("down", start, 1000)
            ctrl.monitor.input("up", end, 1070)
            wait(app, lambda: ctrl.pipe.recv.called, "未收到拖选查询结果")
            ctrl.pipe.send.assert_called_once()
            assert ctrl.pipe.send.call_args.args[0][2]["clipboard"]
            assert bool(ctrl.badge and ctrl.badge.isVisible()) == visible, (start, end)
            assert app.clipboard().text() == "保留剪贴板"
            launch.assert_not_called()
        QTest.mouseClick(ctrl.badge, Qt.LeftButton)
        assert not ctrl.badge.isVisible() and ctrl.card.isVisible()
        assert ctrl.card.source == text and ctrl.card.task.texts == (text,)
        launch.assert_called_once()
        ctrl.pipe.send.assert_called_once()
        assert app.clipboard().text() == "保留剪贴板"
        ctrl.shutdown()
        ctrl.deleteLater()
        ctrl.card.deleteLater()
        ctrl.badge.deleteLater()


def check_paragraphs(app):
    # 同一选区含多个范围，每个范围有独立的可见行，段间空白不应命中。
    lines = [(100, 20, 200, 24, 100, 44, 60, 24), (100, 340, 180, 24, 100, 364, 75, 24)]
    parts = [ctypes.create_unicode_buffer(text) for text in ("第一段", "第二段")]
    ole = Mock()
    ole.SafeArrayGetDim.return_value = 1
    ole.SafeArrayGetElemsize.return_value = 8
    ole.SafeArrayGetVartype.side_effect = lambda a, v: setattr(v._obj, "value", 5)
    ole.SafeArrayGetUBound.side_effect = lambda a, d, v: setattr(v._obj, "value", len(lines[a.value - 1]) - 1)
    ole.SafeArrayGetElement.side_effect = lambda a, i, v: setattr(v._obj, "value", lines[a.value - 1][i._obj.value])
    ole.SysStringLen.side_effect = lambda ptr: len(ctypes.wstring_at(ptr))
    reads, bounds = [], []

    def get(item, slot, *args, kind=ctypes.c_void_p):
        if slot == 3 and args:  # CompareElements
            return kind(args[0] == args[1])
        if slot == 3:  # 单范围的副本用第二组几何，不能再对它取文。
            assert item == 0 and len(parts) == 1
            return 1
        if slot == 14:
            assert item == 1 and [arg.value for arg in args] == [0, 0, -1]
            return kind(-1)
        if slot == 5:
            endpoint, original, target = args
            assert item == 1 and original == 0 and endpoint.value == target.value
            return kind(offsets[endpoint.value])
        if slot == 4:
            return args[0].value
        if slot == 12:
            reads.append(item)
            return ctypes.c_void_p(ctypes.addressof(parts[item]))
        if slot == 10:
            bounds.append(item)
            return ctypes.c_void_p(item + 1)
        assert slot == 8
        return "focus"

    def check_focus(cut, row):
        # 同一顶层窗口切页时，旧控件可能仍能给出全部矩形。UIA 也可能为同一控件返回不同包装。
        def query(item, slot, *args, kind=ctypes.c_void_p):
            if slot == 8:
                positions.append(ole.SafeArrayGetElement.call_count)
                if positions[-1] < cut:
                    return "original"
                if case == "lost":
                    raise OSError("焦点已失效")
                return "current"
            if slot == 3 and args:
                assert args == ("original", "current")
                if case == "invalid":
                    raise OSError("无法比较元素")
                return kind(case != "changed")
            return get(item, slot, *args, kind=kind)

        def integer(item, slot):
            if item == "current":
                assert slot == 35
                if case == "unknown":
                    raise OSError("无法读取密码属性")
                if case == "cancel":
                    cancelled.set()
                return int(case == "password")
            return {20: 19, 35: 0, 3: 1}[slot]

        with patch.object(uia, "_get", query), patch.object(uia, "_integer", integer), \
                patch.object(uia, "focused_window") as copy_focus:
            for case in ("changed", "lost", "invalid", "password", "unknown", "cancel", "same"):
                positions, cancelled = [], Event()
                reads.clear()
                ole.SafeArrayGetElement.reset_mock()
                result = uia.read(10, cancelled.is_set, points=(top, end), clipboard=True)
                assert result == (uia.Selection(parts[0].value, row) if case == "same" else None), (cut, case)
                assert positions == [0, ole.SafeArrayGetElement.call_count] and positions[-1] >= cut
                assert reads == [0]
            copy_focus.assert_not_called()

    with patch.object(uia, "_ole", ole, create=True), patch.object(uia, "_arrays", ole, create=True), \
            patch.object(uia, "_ranges"), patch.object(uia, "_get", get), \
            patch.object(uia, "_interface", lambda stack, obj: obj), patch.object(uia, "_automation"), \
            patch.object(uia, "_integer", side_effect=lambda obj, slot: {20: 19, 35: 0, 3: len(parts)}[slot]), \
            patch.object(uia, "_allowed", return_value=True), patch.object(uia, "window_pid", return_value=19), \
            patch.object(uia, "foreground", return_value=10), patch.object(uia, "_client_area", return_value=True):
        for start, end, row in (((100, 25), (185, 374), (100, 364, 75, 24)),
                                ((170, 374), (110, 25), (100, 20, 200, 24)),
                                ((100, 25), (220, 355), (100, 340, 180, 24))):
            result = uia.read(10, lambda: False, points=(start, end))
            assert result == uia.Selection("第一段\n第二段", row), (end, result)
        for end in ((150, 160), (290, 380), (150, 440)):
            assert not uia.read(10, lambda: False, points=((100, 25), end))
        with patch.object(uia, "_client_area", side_effect=[True, False]):
            assert not uia.read(10, lambda: False, points=((100, 25), (170, 374)))
        parts[1] = ctypes.create_unicode_buffer("文" * 3000)
        result = uia.read(10, lambda: False, points=((100, 25), (170, 374)))
        assert result.truncated and len(result.text) == 3000 and result.rect == (100, 364, 75, 24)

        lines = [(100, 20 + i * 94, 200, 24, 100, 44 + i * 94, 75, 24) for i in range(5)]
        parts = [ctypes.create_unicode_buffer(str(i) * 800) for i in range(5)]
        text = "\n".join(part.value for part in parts)[:3000]
        top, bottom = (101, 35), (184, 434)
        for start, end, row in ((top, bottom, lines[-1][4:]), (bottom, top, lines[0][:4])):
            reads.clear()
            result = uia.read(10, lambda: False, points=(start, end))
            assert result == uia.Selection(text, row, True), end
            assert reads == [0, 1, 2, 3]

        parts = [ctypes.create_unicode_buffer(text)]
        assert uia.read(10, lambda: False) == uia.Selection(text, lines[0][4:])
        parts.extend([ctypes.create_unicode_buffer("后续")] * 4)
        reads.clear()
        assert uia.read(10, lambda: False, points=(top, bottom)) == uia.Selection(text, lines[-1][4:], True)
        assert reads == [0]

        # 截断后的矩形查找仍受段数和取消、超时限制。
        lines.extend((100, 20 + i * 94, 200, 24) for i in range(5, 33))
        parts.extend([parts[0]] * 28)
        outside = (top, (101, 35 + 32 * 94))
        for stop_at in (5, 33):
            reads.clear()
            bounds.clear()
            assert not uia.read(10, lambda: len(bounds) >= stop_at, points=outside)
            assert reads == [0] and bounds == list(range(min(stop_at, 32)))

        lines = lines[:5]
        parts = [ctypes.create_unicode_buffer(f"old{i}") for i in range(5)]
        text = "\n".join(part.value for part in parts)
        check_drag_badge(app, text)
        for point in ((311, 213), (150, 207)):
            assert not uia.read(10, lambda: False, points=(point, point)), point
        inside = (150, 213)
        assert uia.read(10, lambda: False, points=(inside, inside)) == uia.Selection(
            text, (100, 208, 200, 24))
        # 单行拖选松手也允许落在末字旁，不能按跨行与否区分双击。
        assert uia.read(10, lambda: False, points=(inside, (311, 213)))
        for points in (((97, 213), (89, 213)), ((501, 213), (311, 213)),
                       ((305, 209), (305, 217)), ((305, 206), (311, 212)),
                       ((305, 25), (305, 401)), ((305, 401), (305, 25)),
                       ((112, 203), (185, 203)), ((112, 264), (154, 264))):
            assert not uia.read(10, lambda: False, points=points), points
        for points in (((311, 213), inside), ((89, 213), (311, 213)),
                       ((510, 35), bottom), (bottom, top)):
            assert uia.read(10, lambda: False, points=points).text == text, points

        # 先遇到松手处的边缘，再读到拖选经过的下一段。打断时不能采用未确认的候选行。
        reverse = ((225, 410), (311, 213))
        bounds.clear()
        assert not uia.read(10, lambda: len(bounds) == 4, points=reverse)
        assert bounds == [0, 1, 2, 3]
        assert uia.read(10, lambda: False, points=reverse) == uia.Selection(text, lines[2][:4])

        lines = [(100, 208, 200, 24)]
        parts = parts[:1]
        for points in (((311, 213), (303, 213)), ((150, 232), (160, 232)),
                       ((285, 183), (309, 213))):
            assert not uia.read(10, lambda: False, points=points), points
        assert uia.read(10, lambda: False, points=((150, 200), (150, 239)))

        # 起点和尺寸的拆法不同，右界 303、下界 237 内外的同一像素应得到相同结果。
        for y, height in ((208.5, 28.5), (211.5, 25.5), (210, 27)):
            lines = [(105, y, 198, height)]
            assert uia.read(10, lambda: False, points=((106, 236), (302, 236))), lines
            assert not uia.read(10, lambda: False, points=((302, 237), (106, 237))), lines

        parts = [ctypes.create_unicode_buffer(f"old{i}") for i in range(3)]
        for x, width in ((100.5, 202.5), (103.5, 199.5), (102, 201)):
            lines = [(x, 118 + i * 90, width, 27) for i in range(3)]
            for ys in ((130, 310), (310, 130), (213, 213)):
                for px in (302, 303):
                    points = ((px, ys[0]), (px, ys[1]))
                    assert bool(uia.read(10, lambda: False, points=points)) == (px == 302), (lines, points)
        lines = [(103.5, 118 + i * 90, 199.5, 27) for i in range(3)]
        check_drag_badge(app, "\n".join(part.value for part in parts))

        # 负屏幕坐标，末行右界 -296.8、下界 -362.8。容差从实际边界算起。
        lines = [(-500, -450, 60, 20, -499.8, -387.2, 203, 24.4)]
        parts = parts[:1]
        for end, hit in (((-297, -363), True), ((-296, -363), False), ((-297, -362), False)):
            assert bool(uia.read(10, lambda: False, points=(end, end))) == hit, end
        for end, hit in (((-285, -375), True), ((-284, -375), False),
                         ((-310, -355), True), ((-310, -354), False)):
            assert bool(uia.read(10, lambda: False, points=((-400, -375), end))) == hit, end

        # 不足一像素的行可能包含一个整数点，也可能一个都没有。
        lines = [(100.8, 212.8, 0.4, 0.4)]
        result = uia.read(10, lambda: False, points=((101, 213), (101, 213)))
        assert result.rect == (101, 213, 1, 1) and all(isinstance(v, int) for v in result.rect)
        lines = [(100.2, 212.2, 0.4, 0.4)]
        assert not uia.read(10, lambda: False, points=((100, 212), (108, 212)))

        # QTextEdit 跨段选区只报前两行，收窄到末字的副本能给出第三行。
        top, end = (105, 30), (201, 112)
        lines = [(100, 20, 200, 24, 100, 50, 200, 24), (190, 100, 12, 24)]
        parts = [ctypes.create_unicode_buffer("甲" * 132 + "\n" + "乙" * 133)]
        offsets = (1, 0)
        reads.clear()
        bounds.clear()
        move = Mock(return_value=0)
        with patch.object(uia, "_method", return_value=move):
            result = uia.read(10, lambda: False, points=(top, end))
            assert result == uia.Selection(parts[0].value, lines[1]), result
            assert reads == [0] and bounds == [0, 1]
            move.assert_called_once_with(1, 0, 0, 1)
            check_focus(8, lines[1])
            check_focus(12, lines[1])
            for point in ((201, 127), (178, 112)):
                assert not uia.read(10, lambda: False, points=(top, point))
            for offsets in ((-1, 0), (1, 1)):
                bounds.clear()
                assert not uia.read(10, lambda: False, points=(top, end))
                assert bounds == [0]
            move.reset_mock()
            assert not uia.read(10, lambda: move.called, points=(top, end))
            move.assert_called_once()
            move.reset_mock()
            assert uia.read(10, lambda: False, points=(end, top)).rect == lines[0][:4]
            assert not uia.read(10, lambda: False, points=((304, 30), (304, 112)))
            assert not uia.read(10, lambda: False, points=(top, (340, 63)))
            lines[0] += (100, 100, 102, 24)
            check_focus(4, lines[0][-4:])
            parts = [ctypes.create_unicode_buffer("甲" * 308 + "\n" + "乙" * 309)]
            for point in (end, (201, 127)):
                result = uia.read(10, lambda: False, points=(top, point))
                assert result == uia.Selection(parts[0].value, lines[0][-4:])
            move.assert_not_called()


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
                patch.object(uia, "_ole", ole, create=True), patch.object(uia, "_arrays", ole, create=True):
            rect = uia._bounds(None, lambda: False)
            assert rect == ((4, 5, 6, 7) if count == 8 else None)
            assert ole.SafeArrayGetElement.call_count == (4 if count == 8 else 0)
            ole.SafeArrayDestroy.assert_called_once()


def _test_worker(ready, entered, pipe):
    ready.set()

    def read(hwnd, stopped, **options):
        if sys.platform == "win32":
            # 在真实子进程内验证，主进程的 DPI 模式不能保证 UIA 返回物理坐标。
            awareness = ctypes.c_int()
            assert ctypes.WinDLL("shcore").GetProcessDpiAwareness(None, ctypes.byref(awareness)) == 0
            assert awareness.value == 2  # PROCESS_PER_MONITOR_DPI_AWARE
        if options["points"] == ((10, 10), (80, 460)):
            Event().wait(.55)
        if hwnd == 1:
            entered.set()
            Event().wait()
        if hwnd == 3:
            return uia.CopyTarget(3, 4, frozenset({5}), (1, 2)) if options["clipboard"] else None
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


def check_late_poll(app):
    # 第一条在工作端完成时就已过期，不能混到后续及时答复中。
    parent, child = Pipe()
    with ThreadPoolExecutor(1) as pool, parent, patch.object(uia, "monotonic", return_value=2), \
            patch.object(uia, "read", side_effect=[uia.Selection("过期"), uia.Selection("及时")]):
        pool.submit(uia.serve, child)
        assert parent.poll(2) and parent.recv() == "ready"
        parent.send((10, 1, {}))
        parent.send((10, 3, {}))
        assert parent.poll(2) and parent.recv() == uia.Selection("及时")

    with patch.object(uia, "foreground", return_value=10) as foreground, \
            patch("selection.controller.show_toast") as toast:
        for case in ("ready", "timeout", "focus", "cancel"):
            ctrl = SelectionController(app)
            ctrl.worker = Mock()
            ctrl.worker.is_alive.return_value = False
            ctrl._show = Mock()
            ctrl.pipe, child = Pipe()
            with child:
                foreground.return_value = 10
                ctrl.trigger(hotkey=True)
                child.recv()
                if case != "timeout":
                    child.send(uia.Selection("及时答复"))
                    assert ctrl.pipe.poll() and monotonic() < ctrl.deadline
                if case == "focus":
                    foreground.return_value = 11
                if case == "cancel":
                    ctrl.dismiss()
                with patch("selection.controller.monotonic", return_value=ctrl.deadline + .03):
                    ctrl._poll()
                assert ctrl._show.call_count == int(case == "ready")
                assert toast.call_count == int(case == "timeout")
                toast.reset_mock()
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


def check_copy_interruption(app):
    from selection import clipboard

    started = Event()
    finish = Event()

    def delayed(target, window, cancelled, recheck, interrupted):
        started.set()
        assert finish.wait(3) and cancelled()
        return uia.Selection("迟到的选区")

    def verified(target, window, cancelled, recheck, interrupted):
        assert recheck(target)
        return uia.Selection("兼容取词")

    with test_controller(app) as (ctrl, _, _), patch.object(uia, "foreground", return_value=3), \
            patch.object(uia, "focused_window", return_value=4), \
            patch("selection.controller.show_toast") as toast, \
            patch("selection.clipboard.copy_selection", side_effect=verified) as copy, \
            patch("selection.gesture.register", return_value=True), \
            patch("selection.card.translation_installed", return_value=(False, "")):
        ctrl.trigger(hotkey=True)
        wait(app, lambda: not ctrl.timer.isActive(), "未结束普通取词")
        copy.assert_not_called()
        ctrl._present(None)
        toast.assert_called_once()
        assert "兼容更多应用" in toast.call_args.args[0]
        toast.reset_mock()
        ctrl._hint_until = 0
        ctrl.configure(True, True)
        ctrl.probe(3, ((20, 20), (50, 20)))
        wait(app, lambda: not ctrl.timer.isActive(), "自动取词未结束")
        assert ctrl.badge and isinstance(ctrl.badge.selection, uia.CopyTarget) and not ctrl.card
        copy.assert_not_called()
        ctrl.badge.root.translate.emit()
        wait(app, lambda: ctrl.card and ctrl.card.isVisible(), "点击圆标未兼容取词")
        copy.assert_called_once()
        assert ctrl.card.source == "兼容取词"
        ctrl.dismiss()
        copy.reset_mock()
        ctrl.configure(False, True)
        ctrl.trigger()
        wait(app, lambda: not ctrl.timer.isActive(), "托盘取词未结束")
        copy.assert_not_called()
        ctrl.trigger(hotkey=True)
        wait(app, lambda: ctrl.card and ctrl.card.isVisible(), "快捷键兼容取词未打开译文卡")
        assert ctrl.card.source == "兼容取词"
        toast.assert_not_called()
        ctrl.dismiss()
        copy.side_effect = delayed
        for physical_input in (True, False):
            started.clear()
            finish.clear()
            ctrl.trigger(hotkey=True)
            wait(app, started.is_set, "未开始复制")
            assert not ctrl.monitor and ctrl.copy_guard
            if physical_input:
                ctrl.copy_guard.input("key", None, 0)
            else:
                check_capture(app, ctrl)
            assert ctrl.copy_input.is_set() == physical_input and ctrl.cancel_copy.is_set()
            finish.set()
            wait(app, lambda: not ctrl.copy_job, "未完成剪贴板清理")
            assert not ctrl.card.isVisible() and not ctrl.copy_guard
            toast.assert_not_called()
        recovery = Mock(spec=clipboard.Recovery)
        recovery.emptied = True
        recovery.sequence = 102
        recovery.uncertain = False
        recovery.changed = False
        recovery.retry.return_value = True
        copy.side_effect = None
        copy.return_value = recovery
        with patch("selection.controller.ask_confirmation", return_value=True) as warning:
            ctrl.trigger(hotkey=True)
            wait(app, lambda: warning.called, "未提示恢复失败")
            recovery.retry.assert_called_once()
            recovery.release.assert_called_once()
        assert not ctrl.card.isVisible()
        with patch.object(ctrl, "pipe") as pipe:
            pipe.poll.return_value = False
            try:
                ctrl._recheck(uia.CopyTarget(3, 4, frozenset({5}), (1, 2)))
            except clipboard.RecheckFailed:
                pipe.recv.assert_not_called()
            else:
                raise AssertionError("超时后不能继续发送复制")
        ctrl.card.deleteLater()


def check_capture(app, ctrl):
    flow = ScreenshotFlow(app)
    flow.beforeCapture.connect(ctrl.dismiss)

    def grab():
        assert not ctrl.card.isVisible() and not ctrl.timer.isActive()
        assert not ctrl.badge or not ctrl.badge.isVisible()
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
    config.setValue("hotkey/document", "Alt+T")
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
        assert dialog._hotkey_texts() == HOTKEY_DEFAULTS and edit.property("sequence") == "Alt+T"
        click(dialog._view, edit)
        QTest.keyClick(dialog._view, Qt.Key_1, Qt.AltModifier | Qt.KeypadModifier)
        assert "相同的快捷键" in dialog._root.property("hotkeyError")
        register.assert_not_called()
        dialog._item("reset").click()
        assert dialog._hotkey_texts() == HOTKEY_DEFAULTS
        edit.setKeySequence("Alt+W")
        assert config.value("hotkey/selection") == "Alt+W"
        dialog.deleteLater()
        doc = SettingsDialog()
        assert not doc._hotkeys["selection"].isEnabled()
        doc._hotkeys["selection"].clear()
        assert config.value("hotkey/selection") == "Alt+W"
        doc.deleteLater()


def check_conflict(app, config):
    from main import _bind_hotkeys
    from tray import GlobalHotkey
    from tray.hotkey import MOD_ALT, MOD_NOREPEAT

    config.clear()
    config.setValue("theme", "light")
    manager = GlobalHotkey(app)
    with patch("tray.hotkey._user32") as user, patch("tray.hotkey.show_message") as conflict, \
            patch("settings.dialog.get_settings", return_value=config), \
            patch("settings.dialog._write_autostart"), patch("settings.dialog.show_message") as warning:
        user.RegisterHotKey.side_effect = lambda h, i, m, key: key not in (ord("T"), ord("W"))
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            apply, _ = _bind_hotkeys(manager, dict.fromkeys(HOTKEY_DEFAULTS), config, Mock())
        assert [call.args[2:] for call in user.RegisterHotKey.call_args_list] == [
            (MOD_ALT | MOD_NOREPEAT, ord(key)) for key in ("1", "T", "2", "4")
        ]
        detail = conflict.call_args.args[2]
        assert "Alt+T" in detail and "设置 → 快捷键" in detail and "托盘菜单" in detail and "热键" not in detail
        calls = user.RegisterHotKey.call_count
        dialog = SettingsDialog(apply_hotkeys=apply)
        assert "冲突未生效" in dialog._hotkeys["selection"].property("text")
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        assert config.value("theme") == "dark"
        assert user.RegisterHotKey.call_count == calls
        warning.assert_not_called()
        dialog.deleteLater()
        dialog = SettingsDialog(apply_hotkeys=apply)
        dialog._hotkeys["selection"].setKeySequence("Alt+W")
        assert not config.contains("hotkey/selection") and stored_hotkeys(config)["selection"] == "Alt+T"
        assert dialog._root.property("hotkeyField") == "selection" and "Alt+W" in dialog._root.property("hotkeyError")
        assert "冲突未生效" in dialog._hotkeys["selection"].property("text")
        warning.assert_not_called()
        dialog.deleteLater()
        user.RegisterHotKey.reset_mock()
        user.RegisterHotKey.side_effect = [False, True]
        with patch("tray.hotkey.sys") as system, patch.object(ctypes, "get_last_error", return_value=87, create=True):
            system.platform = "win32"
            assert manager.register("Alt+T", Mock(), no_repeat=True)
        assert [call.args[2:] for call in user.RegisterHotKey.call_args_list] == [
            (MOD_ALT | MOD_NOREPEAT, ord("T")), (MOD_ALT, ord("T"))
        ]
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


def release_at(card, screen_pos):
    QTest.mouseMove(card, card.mapFromGlobal(screen_pos))
    QTest.mouseRelease(card, Qt.LeftButton, Qt.NoModifier, card.mapFromGlobal(screen_pos))
    QTest.qWait(240)


def check_pointer_selection(app):
    from selection.card import SelectionCard

    card = SelectionCard()
    root = card.root
    output = root.findChild(QQuickItem, "output")
    screen = app.primaryScreen()
    area = screen.availableGeometry()

    def cursor(index):
        return output.mapToScene(output.positionToRectangle(index).center()).toPoint()

    with patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask, "start"), patch("selection.card._anchor") as anchor:
        for x, length, extra in ((area.right() - 4, 44, 1), (area.left() + 10, 42, 10)):
            anchor.return_value = screen, QRect(x, area.top() + 20, 3, 4)
            card.present(uia.Selection("Hello world"))
            text = ("甲乙丙丁戊己庚辛壬癸零一二三四五六七八九十" * 3)[:length]
            card.task.streamed.emit(0, text)
            QTest.qWait(230)
            # 左侧只改变换行，按字体实测第二行起点。
            line = output.positionToRectangle(0).height()
            start = 0 if extra == 1 else output.positionAt(1, line * 1.5)
            expected = text[start:start + 6]
            before = card.geometry()
            QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, cursor(start))
            end = cursor(start + 6)
            QTest.mouseMove(card, end)
            assert root.property("selected") == expected and len(expected) == 6
            dest = card.mapToGlobal(end) + QPoint(1, 0)
            card.task.streamed.emit(0, "续" * extra)
            QTest.qWait(95)
            assert card.geometry() == before and root.property("selected") == expected
            wait(app, lambda: root.property("result") == text + "续" * extra, "按住鼠标期间译文未排空")
            held = card.geometry()
            release_at(card, dest)
            app.clipboard().setText("原内容")
            QTest.keyClick(card, Qt.Key_C, Qt.ControlModifier)
            assert root.property("selected") == app.clipboard().text() == expected, (
                expected, root.property("selected"), app.clipboard().text())
            assert held == before and card.width() == root.property("preferredWidth")
            card.close()
        # 已开始扩宽时反向拖选，输出结束前后仍可主动改变选区终点。
        card.present(uia.Selection("Hello world"))
        task = card.task
        task.streamed.emit(0, text * 3)
        QTest.qWait(40)
        before = card.geometry()
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, cursor(8))
        QTest.mouseMove(card, cursor(2))
        assert root.property("selected") == text[2:8]
        task.streamed.emit(0, "续" * 2000)
        QTest.qWait(95)
        QTest.mouseMove(card, cursor(1))
        assert root.property("selected") == text[1:8]
        task.updated.emit(0, root.property("result") + "完", "", False)
        task.finished.emit("", True)
        assert card.geometry() == before
        wait(app, lambda: root.property("result").endswith("完"), "反向拖选期间未落定")
        assert card.geometry() == before
        release_at(card, card.mapToGlobal(cursor(3)))
        assert root.property("selected") == text[3:8] and card.size() == QSize(640, 540)

        # Esc 后在别处松开，不能让下次翻译沿用上次的按压状态。
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, cursor(0))
        QTest.keyClick(card, Qt.Key_Escape)
        assert not card.isVisible()
        other = QWidget()
        QTest.mouseRelease(other, Qt.LeftButton)
        card.present(uia.Selection("Next phrase"))
        card.task.streamed.emit(0, text)
        QTest.qWait(230)
        before = card.geometry()
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, cursor(0))
        QTest.mouseMove(card, cursor(6))
        dest = card.mapToGlobal(cursor(6)) + QPoint(1, 0)
        card.task.streamed.emit(0, "译" * 2000)
        QTest.qWait(95)
        assert card.geometry() == before
        release_at(card, dest)
        assert root.property("selected") == text[:6] and card.size() == QSize(640, 540)
        card.close()

        # 在还没拖出选区时收到最终译文，按下点仍是选区起点。
        card.present(uia.Selection("Hello world"))
        card.task.streamed.emit(0, text)
        QTest.qWait(230)
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, cursor(2))
        card.task.updated.emit(0, text + "完", "", False)
        card.task.finished.emit("", True)
        release_at(card, card.mapToGlobal(cursor(8)))
        assert root.property("selected") == text[2:8]
        card.close()
    card.deleteLater()


def check_direction_menu(app):
    from selection.card import SelectionCard

    card = SelectionCard()
    root = card.root
    combo = root.findChild(QQuickItem, "direction")
    screen = app.primaryScreen()
    area = screen.availableGeometry()

    def center(item):
        return item.mapToScene(item.boundingRect().center()).toPoint()

    def english_item():
        items = popup.property("contentItem").property("contentItem").childItems()
        item = next(item for item in items if item.property("index") == 1)
        assert item.property("contentItem").property("text") == "英 → 中"
        return item

    with patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask, "start") as launch, patch("selection.card._anchor") as anchor:
        for x, manual in ((area.left() + 10, False), (area.right() - 4, False), (area.right() - 4, True)):
            launch.reset_mock()
            anchor.return_value = screen, QRect(x, area.bottom() - 1, 2, 2)
            card.present(uia.Selection("Hello world"))
            old = card.task
            text = "abc\n行\n行\n" + "行" * 22
            old.streamed.emit(0, text)
            QTest.qWait(240)
            if manual:
                QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, QPoint(4, 4))
                release_at(card, card.mapToGlobal(QPoint(44, -36)))
                assert card.width() == 364
            before = card.geometry()
            click(card, combo)
            popup = next(child for child in combo.children() if "Popup" in child.metaObject().className())
            assert popup.property("visible")
            english = english_item()
            pos = center(english)
            original = card.mapToGlobal(pos)
            QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, pos)
            assert english.property("down")
            old.streamed.emit(0, "行")
            QTest.qWait(95)
            assert root.property("result") == text + "行"
            held = card.mapToGlobal(center(english))
            release_at(card, original + QPoint(1, 0))
            assert combo.property("currentIndex") == 1 and not popup.property("visible")
            assert original == held and old.cancel.is_set()
            new = card.task
            assert new is not old and new.direction == ("en", "zh") and launch.call_count == 2
            new.streamed.emit(0, "新译文")
            old.streamed.emit(0, "迟到")
            old.updated.emit(0, "旧译文", "", False)
            old.finished.emit("", True)
            assert card.task is new and "旧" not in root.property("result")
            wait(app, lambda: root.property("result") == "新译文", "换方向后旧流干扰新译文")
            assert card.task is new
            assert launch.call_count == 2 and not new.cancel.is_set()
            new.streamed.emit(0, "续" * 2000)
            wait(app, lambda: root.property("result") == "新译文" + "续" * 2000, "长译文未排空")
            QTest.qWait(240)
            if manual:
                assert card.geometry() == before
            else:
                assert card.size() == QSize(640, 540)
            card.close()

        card.present(uia.Selection("Hello world"))
        task = card.task
        task.streamed.emit(0, "行" * 100)
        QTest.qWait(40)
        before = card.geometry()
        pos = center(combo)
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, pos)
        task.streamed.emit(0, "续" * 2000)
        QTest.qWait(95)
        assert before == card.geometry()
        release_at(card, card.mapToGlobal(pos))
        assert popup.property("visible") and before == card.geometry()
        english = english_item()
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, center(english))
        outside = QPoint(230, 80)
        release_at(card, card.mapToGlobal(outside))
        assert combo.property("currentIndex") == 0 and card.task is task
        QTest.mouseClick(card, Qt.LeftButton, Qt.NoModifier, outside)
        QTest.qWait(240)
        assert not popup.property("visible") and card.task is task and not task.cancel.is_set()
        assert card.size() == QSize(640, 540)
        click(card, combo)
        QTest.keyClick(card, Qt.Key_Escape)
        assert not card.isVisible() and task.cancel.is_set() and not popup.property("visible")
        card.present(uia.Selection("Next phrase"))
        assert card.size() == QSize(404, 180) and combo.property("currentIndex") == 0
        card.close()
    card.deleteLater()


def press_stream_button(card, name, dx=1):
    button = card.root.findChild(QQuickItem, name)
    pos = button.mapToScene(button.boundingRect().center()).toPoint()
    # 以按下时的屏幕坐标为准，不跟着窗口或控件移动。
    end = card.mapToGlobal(pos) + QPoint(dx, 0)
    before = card.geometry()
    QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, pos)
    assert button.property("down")
    card.task.streamed.emit(0, "字" * 2000)
    QTest.qWait(95)
    assert card.geometry() == before
    if name == "copy" and dx == 1:
        wait(QApplication.instance(), lambda: card.root.property("result").endswith("字" * 2000), "按住复制未排空")
    held = card.geometry()
    release_at(card, end)
    assert held == before, (name, before, held)


def check_stream_buttons(app):
    from selection.card import SelectionCard

    card = SelectionCard()
    root = card.root
    screen = app.primaryScreen()
    with patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask, "start"), \
            patch("selection.card._anchor", return_value=(screen, QRect(20, 10, 4, 5))):
        for name in ("stop", "copy", "close"):
            card.present(uia.Selection("Hello world"))
            task = card.task
            # 首段与后续增量用不同字符，避免末尾 2000 字的等待条件提前满足。
            task.streamed.emit(0, "首" * 42)
            QTest.qWait(220)
            app.clipboard().setText("原有内容")
            press_stream_button(card, name)
            if name == "copy":
                assert app.clipboard().text() == "首" * 42 + "字" * 2000 and card.task is task
            else:
                assert task.cancel.is_set() and card.task is None
            assert card.isVisible() == (name != "close")
            if card.isVisible():
                assert card.size() == QSize(640, 540).boundedTo(screen.availableGeometry().size())
            card.close()
        # 动画已开始时按下，再移出按钮取消，不能误复制或卡在中间尺寸。
        card.present(uia.Selection("Hello world"))
        card.task.streamed.emit(0, "字" * 100)
        QTest.qWait(40)
        app.clipboard().setText("保留")
        press_stream_button(card, "copy", -80)
        assert app.clipboard().text() == "保留" and root.property("running")
        assert card.size() == QSize(640, 540).boundedTo(screen.availableGeometry().size())
        card.close()
    card.deleteLater()


def check_card_geometry(app):
    from selection.card import SelectionCard

    card = SelectionCard()
    root = card.root
    area = app.primaryScreen().availableGeometry()
    scroll = root.findChild(QQuickItem, "scroll")

    def drag(start, delta):
        end = card.mapToGlobal(start + delta)
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(card, start + delta)
        QTest.mouseRelease(card, Qt.LeftButton, Qt.NoModifier, card.mapFromGlobal(end))

    with patch("selection.card.translation_installed", return_value=(True, "")), \
            patch.object(TranslationTask, "start"):
        card.present(uia.Selection("Hello world"))
        root.appendChunk("短译文")
        QTest.qWait(220)
        small = card.size()
        root.appendChunk("第一段译文。第二段译文。\n" * 12)
        QTest.qWait(240)
        assert card.width() == small.width() and card.height() > small.height()
        root.finishOutput(("请在本月结束前核对发票编号 102，并将签字后的确认函发送给财务部门。" * 3 + "\n") * 12)
        QTest.qWait(240)
        assert small.width() < card.width() and small.height() < card.height()
        assert area.contains(card.geometry()) and scroll.property("contentHeight") > scroll.height()
        assert card.size() == QSize(640, 540).boundedTo(area.size())
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            QTest.qWait(220)
            assert card.grabFramebuffer().save(str(OUTPUT / f"{mode}-long.png"))
        pos = card.rect().center()
        bottom = scroll.property("contentHeight") - scroll.height()
        assert abs(scroll.property("contentY") - bottom) < 1
        wheel = QWheelEvent(pos, card.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        wheel.setTimestamp(int(monotonic() * 1000))
        app.sendEvent(card, wheel)
        QTest.qWait(250)
        top = scroll.property("contentY")
        assert wheel.isAccepted() and 0 < top < bottom
        root.appendChunk("续" * 300)
        QTest.qWait(100)
        assert scroll.property("contentY") == top
        root.finishOutput("短译文")
        QTest.qWait(240)
        assert card.size() == small
        card.move(area.topLeft() + QPoint(40, 40))
        for start, delta in ((QPoint(180, 26), QPoint(27, 23)),
                             (card.rect().bottomRight() - QPoint(4, 4), QPoint(42, 56)),
                             (QPoint(5, 5), QPoint(-18, -22))):
            before = card.geometry()
            drag(start, delta)
            if start.x() == 180:
                assert card.geometry() == before.translated(delta), (before, card.geometry())
            elif start.x() == 5:
                assert card.geometry() == before.adjusted(-18, -22, 0, 0), (before, card.geometry())
            else:
                assert card.geometry() == before.adjusted(0, 0, 42, 56), (before, card.geometry())
        manual = card.geometry()
        root.appendChunk("继续生成" * 600)
        QTest.qWait(240)
        assert card.geometry() == manual and scroll.property("contentHeight") > scroll.height()
        root.copyRequested.emit()
        assert app.clipboard().text() == root.property("result")
        press_stream_button(card, "copy")
        assert app.clipboard().text() == root.property("result")
        assert card.geometry() == manual
        card.present(uia.Selection("Next phrase"))
        QTest.qWait(220)
        assert card.size() == small
        root.appendChunk("译文" * 600)
        QTest.qWait(40)
        card.close()
        closed = card.geometry()
        QTest.qWait(220)
        assert card.geometry() == closed and not card.isVisible()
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

        def check_footer(status):
            QTest.qWait(80)
            footer = item("footer")
            assert card.width() == 404 and footer.isVisible()
            assert footer.property("text").splitlines() == ["仅翻译部分内容（限 3000 字）", status]
            assert footer.property("lineCount") == 2
            assert not item("footer").property("truncated"), item("footer").property("text")
            scroll = item("scroll")
            assert scroll.height() >= item("output").property("cursorRectangle").height()
            assert scroll.y() + scroll.height() < footer.y()
            assert footer.y() + footer.height() <= root.height()

        def copy(expected):
            assert item("copy").isEnabled()
            click(card, item("copy"))
            assert app.clipboard().text() == expected
            assert item("copy").property("glyph") == "check"

        assert app.clipboard().text() == "原有剪贴板内容"
        assert stream.calls[0][:3] == ("Invoice 100", "en", "zh")
        assert "仅翻译部分内容（限 3000 字）" in item("footer").property("text")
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
        app.clipboard().clear()
        QTest.keyClick(card, Qt.Key_C, Qt.ControlModifier)
        assert app.clipboard().text() == "译"
        output.deselect()
        QTest.keyClick(card, Qt.Key_C, Qt.ControlModifier)
        assert app.clipboard().text() == "译文"
        click(card, item("stop"))
        wait(app, lambda: not session.active, "未取消")
        assert root.property("status") == "已停止翻译"
        copy("译文")
        stream.finish.set()
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            stream.result = "请在本月结束前核对发票编号 102，并将签字后的确认函发送给财务部门。"
            card.present(selection)
            wait(app, lambda: not card.task, "翻译未完成")
            assert "编号" in root.property("status")
            check_footer("请核对数字、金额符号、日期或编号")
            assert card.grabFramebuffer().save(str(OUTPUT / f"{mode}.png"))
            copy(stream.result)
            for error in ("离线翻译服务连接中断，请重试。", "离线翻译响应超时，请重试。"):
                stream.result = TranslationError(error)
                card.present(uia.Selection("Invoice 100 " * 250, None, True))
                wait(app, lambda: not card.task, "断流或超时未结束")
                assert root.property("status") == "未完成 · " + error
                check_footer("未完成 · " + error)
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

    with patch("selection.card.translation_installed", return_value=(False, "")), \
            patch("settings.dialog.get_settings", return_value=config):
        card.present(uia.Selection("Hello world"))
        QTest.qWait(50)
        assert item("settings").isVisible()
        assert card.grabFramebuffer().save(str(OUTPUT / "install.png"))
        click(card, item("settings"))
        assert not card.isVisible()
        dialog = SettingsDialog._standalone
        assert dialog.isVisible() and not dialog.isModal() and dialog._root.property("page") == 5
        dialog.close()
        assert SettingsDialog._standalone is None
    card.deleteLater()


def check_dictionary(app):
    from selection.card import SelectionCard

    card = SelectionCard()
    root = card.root
    folder = ROOT / ".scratch" / "dict_card"
    folder.mkdir(parents=True, exist_ok=True)

    def item(name):
        return root.findChild(QQuickItem, name)

    with patch("selection.card.translation_installed", return_value=(False, "")) as installed, \
            patch.object(TranslationTask, "start") as launch:
        for word in ("invoices", "fair", "well-known", "running"):
            card.present(uia.Selection(word))
            QTest.qWait(250)
            assert not card.task and not card.timeout.isActive()
            assert not item("direction").isVisible() and not item("settings").isVisible()
            assert item("headword").property("text") == word
            assert item("sentence").isVisible() and item("copyDefinition").isVisible()
            assert item("sentence").height() == item("copyDefinition").height() == 32
            assert item("sentence").y() == item("copyDefinition").y()
            assert root.property("result") and not root.property("status")
            if word == "invoices":
                assert "原形 invoice" in item("phonetic").property("text")
                assert "发票" in root.property("result")
                assert any("invoiced" in (child.property("text") or "")
                           for child in item("forms").childItems())
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                QTest.qWait(180)
                scale = round(card.devicePixelRatioF() * 100)
                assert card.grabFramebuffer().save(str(folder / f"{word}-{mode}-{scale}.png"))
            click(card, item("copyDefinition"))
            assert app.clipboard().text() == root.property("result")
            app.clipboard().clear()
            QTest.keyClick(card, Qt.Key_C, Qt.ControlModifier)
            assert app.clipboard().text() == root.property("result")
        installed.assert_not_called()
        launch.assert_not_called()
        card.move(12, 12)
        start = QPoint(100, 24)
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(card, start + QPoint(16, 12))
        QTest.mouseRelease(card, Qt.LeftButton, Qt.NoModifier, start)
        assert card.pos() == QPoint(28, 24)
        start = card.rect().bottomRight() - QPoint(4, 4)
        QTest.mousePress(card, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(card, QPoint(290, 150))
        QTest.mouseRelease(card, Qt.LeftButton, Qt.NoModifier, QPoint(290, 150))
        QTest.qWait(200)
        assert card.size() == QSize(320, 180)
        scroll = item("scroll")
        assert scroll.property("contentHeight") > scroll.height() > 20
        assert item("sentence").mapToScene(QPoint()).y() > scroll.y() + scroll.height()
        assert card.grabFramebuffer().save(str(folder / f"narrow-dark-{scale}.png"))
        click(card, item("sentence"))
        assert item("settings").isVisible() and not root.property("result")
        click(card, item("backToDictionary"))
        assert "跑" in root.property("result") and not item("settings").isVisible()
        installed.return_value = (True, "")
        click(card, item("sentence"))
        old = card.task
        assert old.texts == ("running",)
        assert card.size() == QSize(320, 180)
        launch.assert_called_once()
        old.streamed.emit(0, "进行中")
        click(card, item("backToDictionary"))
        old.streamed.emit(0, "迟到")
        assert old.cancel.is_set() and "迟到" not in root.property("result")
        assert "跑" in root.property("result") and not card.timeout.isActive()
        for text in ("zzqxxxyyy", "two words", "你好"):
            card.present(uia.Selection(text))
            assert card.task.texts == (text,) and not item("backToDictionary").isVisible()
        pending = card.task
        card.present(uia.Selection("invoice"))
        assert pending.cancel.is_set() and "发票" in root.property("result")
        card.close()
        assert not root.property("result")
    card.deleteLater()


def check_selection_wakeup(app):
    import main as entry
    from selection import gesture
    from tools import check_translation_service as fixture
    from translation import TranslationService, host
    from translation.server import Server
    from ui.translation_preview import _Session

    with TemporaryDirectory() as folder, ExitStack() as stack:
        data = Path(folder)
        config = QSettings(str(data / "settings.ini"), QSettings.IniFormat)
        config.setValue("hint/tray_intro_shown", True)
        config.setValue("selection/auto", True)
        stack.enter_context(patch("settings.data_directory", return_value=data))
        stack.enter_context(patch("settings.dialog.get_settings", return_value=config))
        stack.enter_context(patch.object(gesture, "register", return_value=True))
        stack.enter_context(patch.object(uia, "foreground", return_value=10))
        stack.enter_context(patch.object(gesture, "_external", return_value=(10, 0, 0, 800, 800)))
        # 走托盘真实的可用性判断和 Alt+T 注册回调，替代系统注册、UIA 提供程序与事件循环入口。
        keys = Mock()
        with patch.multiple(entry, QApplication=Mock(return_value=app), get_settings=lambda: config,
                            GlobalHotkey=lambda app: keys, create_tray=Mock(), _ensure_single_instance=Mock(),
                            restore_pins=Mock(), save_pins=Mock(), sys=SimpleNamespace(argv=[], platform="win32")), \
                patch.object(app, "exec", return_value=0):
            entry.main()
        hotkey, = [call.args[1] for call in keys.register.call_args_list if call.args[0] == "Alt+T"]
        ctrl = app.apply_selection.__self__
        ctrl.worker = Mock()
        ctrl.worker.is_alive.return_value = False
        ctrl.pipe, child = Pipe()
        stack.callback(child.close)
        stack.callback(ctrl.deleteLater)
        stack.callback(ctrl.shutdown)
        monitor = ctrl.monitor

        def select(text, badge):
            if badge:
                monitor.input("down", (20, 20), 100)
                monitor.input("up", (90, 20), 200)
                monitor.delay.stop()
                monitor._probe()
            else:
                hotkey()
            assert child.poll(), "未发出取词请求"
            hwnd, _, options = child.recv()
            assert hwnd == 10 and bool(options["points"]) == badge
            child.send(uia.Selection(text))
            ctrl._poll()
            if badge:
                assert ctrl.badge.isVisible() and ctrl.badge.size() == QSize(28, 28)
                QTest.qWait(30)
                QTest.mouseClick(ctrl.badge.windowHandle(), Qt.LeftButton)
            assert ctrl.card and ctrl.card.isVisible()
            return ctrl.card.root

        prompt = "Please check the invoice."
        fixture.simulate(stack, fixture.sample(data))
        service = TranslationService(data)
        stack.callback(service.shutdown)
        pool = stack.enter_context(ThreadPoolExecutor(2))

        def connect(name, start, cancel):
            local, remote = Pipe()
            pool.submit(host._serve, remote, service)
            return local

        stack.enter_context(patch.object(host, "_endpoint", return_value="test"))
        stack.enter_context(patch.object(host, "_open_pipe", connect))
        # 不先打开设置、截图工具条或工作台，首次翻译由划词入口创建会话。
        assert app.findChild(_Session) is None
        assert "发票" in select("invoice", True).property("result")
        ctrl.dismiss()
        assert app.findChild(_Session) is None
        ready = Server.ready
        proceed = Event()

        def slow_start(server, request):
            assert proceed.wait(15)
            ready(server, request)

        def check_loading(root):
            wait(app, lambda: "正在启动离线翻译" in root.property("status"), "未显示启动进度")
            QTest.qWait(3000)
            assert not ctrl.timer.isActive() and ctrl.card.isVisible() and root.property("running")
            assert ctrl.card.timeout.isActive() and not ctrl.card.task.cancel.is_set()
            proceed.set()

        stack.enter_context(patch.object(Server, "ready", slow_start))
        stack.callback(proceed.set)
        root = select(prompt, False)
        session = TranslationTask.session()
        stack.callback(session.shutdown)
        check_loading(root)
        wait(app, lambda: not root.property("running"), "首次翻译未完成")
        assert root.property("result") == "译文"
        ctrl.dismiss()

        tray = SettingsDialog.open_from_tray(app.apply_hotkeys)
        assert not tray.isModal() and app.activeModalWidget() is None
        registered = {call.args[0]: call.args[1] for call in keys.register.call_args_list}
        tray._root.navigate(4)
        tray._hotkeys["screenshot"].forceActiveFocus()
        QTest.qWait(40)
        assert tray._hotkeys["screenshot"].hasActiveFocus()
        with patch.object(entry.ScreenshotFlow, "start") as capture, patch.object(app.record_flow, "start") as record, \
                patch.object(entry, "show_pin_from_clipboard") as pin:
            def fire(count):
                for key in ("Alt+1", "Alt+4", "Alt+2"):
                    registered[key]()
                assert capture.call_count == record.call_count == pin.call_count == count

            fire(0)
            hotkey()
            assert not child.poll()
            with patch.object(app, "activeWindow", return_value=None):
                fire(1)
            QTest.keyClick(tray._view, Qt.Key_Escape)
            fire(2)
            tray.showMaximized()
            tray.showMinimized()
            for badge in (True, False):
                assert "发票" in select("invoice", badge).property("result")
                ctrl.dismiss()
            assert SettingsDialog.open_from_tray(app.apply_hotkeys) is tray
            assert tray.isMaximized() and not tray.isMinimized()
            tray.close()
            assert SettingsDialog._standalone is None
            fire(3)

        owner = QWidget()
        stack.callback(owner.deleteLater)
        settings = SettingsDialog(owner, apply_hotkeys=app.apply_hotkeys)
        stack.callback(settings.deleteLater)
        stack.callback(settings.close)
        settings.show_translation()
        settings.setModal(True)
        settings.show()
        QTest.qWait(40)
        assert app.activeModalWidget() is settings
        stack.enter_context(patch.object(app, "activeWindow", return_value=None))
        for badge in (True, False):
            assert "发票" in select("invoice", badge).property("result")
            ctrl.dismiss()
            settings.showMinimized()
        settings.showNormal()
        from ui import MessageDialog
        confirmation = MessageDialog(settings, "提示", "测试")
        confirmation.setModal(True)
        confirmation.show()
        hotkey()
        ctrl.probe(10, ((20, 20), (90, 20)))
        assert not child.poll()
        confirmation.close()

        with patch("selection.card.translation_installed", return_value=(False, "")):
            assert select(prompt, True).property("missing")
        with patch.object(SettingsDialog, "exec") as nested:
            ctrl.card.root.openSettings.emit()
            nested.assert_not_called()
        label = ctrl.card.root.findChild(QQuickItem, "waitLabel")
        messages = []
        label.messageChanged.connect(lambda: messages.append(label.property("message")))
        assert session is settings._session
        assert session.idle.interval() == 300_000 and service.idle_seconds == 300
        settings.close()
        for state, badge in (("手动", True), ("空闲", False), ("手动", False), ("空闲", True)):
            if state == "手动":
                settings.show()
                settings._release.click()
                wait(app, lambda: session.active is None, "手动释放未完成")
                assert session.package_success and "已释放" in session.package_message
                settings.close()
            if state == "空闲":
                wait(app, lambda: service._server is None, "空闲服务未回收")
                session.idle.start(1)
                wait(app, lambda: session.client._pipe is None, "空闲连接未断开")
                session.idle.setInterval(300_000)
            assert not settings.isVisible() and app.activeModalWidget() is None
            assert ctrl.monitor is monitor and service._server is None
            assert "发票" in select("invoice", True).property("result")
            ctrl.dismiss()
            assert service._server is None
            # 只压缩空闲时钟。真实启动回环 SSE 子进程，检查加载期间浮卡和进度。
            service.idle_seconds = .2 if state == "手动" else 300
            messages.clear()
            if state == "手动" and badge:
                proceed.clear()
            root = select(prompt, badge)
            assert root.property("running") and not root.property("missing")
            assert label.isVisible()
            if not proceed.is_set():
                check_loading(root)
            wait(app, lambda: not root.property("running"), "冷启动未完成")
            assert any("正在启动离线翻译" in text for text in messages), messages
            assert root.property("result") == "译文", (state, root.property("status"))
            ctrl.dismiss()
        ctrl.card.deleteLater()
        ctrl.badge.deleteLater()
    print("PASS 首次翻译、手动释放和空闲回收后，词典、圆标与 Alt+T 可用")


def main():
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "light")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    STAGE2.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as folder:
        config = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        check_selection_wakeup(app)
        check_uia_ranges()
        check_paragraphs(app)
        check_gestures()
        check_copy_guard()
        check_copy_focus()
        for case in ("sameTick", "nextTick", "onlyUser", "multi", "clickQuit", "slowQuit", "newQuit",
                     "multiClickQuit", "multiSlowQuit", "queuedQuit", "blockedUI", "blockedQuit", "blockedClean"):
            check_copy_queue(app, case)
        check_quit_during_copy(app)
        check_clipboard(app)
        check_badge(app)
        check_copy_interruption(app)
        check_reader(app)
        check_late_poll(app)
        check_stream_selection()
        check_pointer_selection(app)
        check_direction_menu(app)
        check_stream_buttons(app)
        check_card_geometry(app)
        check_dictionary(app)
        check_parts()
        check_conflict(app, config)
        check_position()
        check_keys(config)
        try:
            with patch.object(uia, "foreground", return_value=10):
                check_card(app, config)
        finally:
            TranslationTask.session().shutdown()
    print("PASS 手势与非激活翻译图标、剪贴板保护与恢复、限长、密码拦截、挂起回收、快捷键、词典与整句切换、分段、断流复制、跨屏与截图")


if __name__ == "__main__":
    main()
