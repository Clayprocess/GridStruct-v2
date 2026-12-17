"""用真实管道和可控时钟区分启动等待、读取超时和兼容复制。"""

from multiprocessing import Pipe
import os
import sys
from unittest.mock import Mock

import pytest

from selection import clipboard, controller, gesture, uia


@pytest.mark.parametrize("image", ["MS-Teams", "Teams", "Zoom", "CptHost", "zWebView2Agent", "zCefAgent"])
def test_meeting_apps_skip_selection(monkeypatch, image):
    kernel = Mock()
    kernel.OpenProcess.return_value = 1
    monkeypatch.setattr(uia, "_security", Mock(), raising=False)

    def query_image(process, flags, path, size):
        path.value = rf"C:\Apps\{image}.EXE"
        return True

    kernel.QueryFullProcessImageNameW.side_effect = query_image
    monkeypatch.setattr(uia, "_kernel", kernel, raising=False)
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "window_pid", lambda hwnd: 41)
    automation = Mock()
    monkeypatch.setattr(uia, "_automation", automation)
    for points in (None, ((20, 10), (80, 10))):
        assert uia.read(10, lambda: False, points=points, clipboard=True) is None
    automation.assert_not_called()
    assert not uia._allowed(41, copying=True)


@pytest.mark.skipif(sys.platform != "win32", reason="验证 Windows 进程快照结构和父进程字段")
def test_windows_process_parent():
    assert uia._process_parents()[os.getpid()] == os.getppid()


@pytest.mark.parametrize("case", ["ready", "timeout", "exit", "cancel"])
def test_first_reader(qapp, monkeypatch, case):
    now = 10.
    monkeypatch.setattr(controller, "monotonic", lambda: now)
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: 11)
    monkeypatch.setattr(gesture, "register", lambda hwnd: True)
    toast = Mock()
    monkeypatch.setattr(controller, "show_toast", toast)
    context = Mock()
    parent, child = Pipe()
    context.Pipe.return_value = parent, Mock()
    monkeypatch.setattr(controller, "get_context", lambda method: context)
    ctrl = controller.SelectionController(qapp)
    ctrl._show = Mock()
    try:
        ctrl.trigger(hotkey=True)
        now += 1.8
        ctrl._poll()
        ctrl.worker.kill.assert_not_called()
        toast.assert_not_called()
        if case == "cancel":
            ctrl.dismiss()
            assert not ctrl.timer.isActive() and not child.poll()
            ctrl.worker.kill.assert_not_called()
            return
        if case == "ready":
            child.send("ready")
            ctrl._poll()
            hwnd, deadline, options = child.recv()
            assert hwnd == 10 and deadline == pytest.approx(now + .28)
            child.send(uia.Selection("首次取词"))
            ctrl._poll()
            ctrl._show.assert_called_once_with(uia.Selection("首次取词"))
            ctrl.trigger(hotkey=True)
            assert child.recv()[1] == pytest.approx(now + .28)
            now += .3
        elif case == "exit":
            child.close()
        else:
            now += 1
        ctrl._poll()
        ctrl.worker.kill.assert_called_once()
        toast.assert_called_once()
        assert "取词" in toast.call_args.args[0]
    finally:
        child.close()
        ctrl.shutdown()


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("event", ["down", "key", "focus", "foreground"])
def test_cold_input_cancels_before_request(qapp, monkeypatch, auto, event):
    foreground, focus = 10, 11
    monkeypatch.setattr(uia, "foreground", lambda: foreground)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: focus)
    monkeypatch.setattr(gesture, "register", lambda hwnd: True)
    monkeypatch.setattr(gesture, "_external", lambda point: (10, 0, 0, 80, 40))
    context = Mock()
    parent, child = Pipe()
    context.Pipe.return_value = parent, Mock()
    monkeypatch.setattr(controller, "get_context", lambda method: context)
    ctrl = controller.SelectionController(qapp)
    ctrl.configure(auto, True)
    try:
        ctrl.trigger(hotkey=True)
        if event in ("down", "key"):
            monitor = ctrl.monitor or ctrl.copy_guard
            assert monitor
            monitor.input(event, (15, 10), 1000)
        else:
            if event == "focus":
                focus = 12
            else:
                foreground = 20
            ctrl._poll()
        assert not ctrl.timer.isActive() and not ctrl.copy_guard
        child.send("ready")
        ctrl._poll()
        assert not child.poll() and not ctrl.copy_job
        ctrl.worker.kill.assert_not_called()
        ctrl.trigger(hotkey=True)
        ctrl._poll()
        assert child.poll() and child.recv()[0] == foreground
    finally:
        child.close()
        ctrl.shutdown()


def test_busy_clipboard_hint(qapp, monkeypatch):
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    toast = Mock()
    monkeypatch.setattr(controller, "show_toast", toast)
    ctrl = controller.SelectionController(qapp)
    ctrl.hwnd = 10
    ctrl.manual = True
    ctrl._present(clipboard.CLIPBOARD_UNAVAILABLE)
    toast.assert_called_once()
    message = toast.call_args.args[0]
    assert "剪贴板" in message and "打开" in message and "重试" in message
    ctrl.shutdown()


@pytest.mark.parametrize("points", [((20, 20), (20, 20)), ((20, 20), (50, 20))])
def test_badge_fallback_requires_safe_focus(monkeypatch, points):
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "window_pid", lambda hwnd: {10: 101, 11: 102}[hwnd])
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: 11)
    monkeypatch.setattr(uia, "_allowed", lambda pid, **kwargs: pid != denied)
    monkeypatch.setattr(uia, "_automation", lambda stack: None)
    monkeypatch.setattr(uia, "_client_area", lambda *args: True)
    monkeypatch.setattr(uia, "_interface", lambda stack, obj: obj)
    monkeypatch.setattr(uia, "_get", lambda *args, **kwargs: Mock(value=True))
    monkeypatch.setattr(uia, "_integer", lambda obj, slot: 103 if slot == 20 else password)
    monkeypatch.setattr(uia, "_runtime_id", lambda *args: (1,))
    monkeypatch.setattr(uia, "_ranges", lambda *args: None)
    for denied, password in [(None, False), (101, False), (102, False), (103, False), (None, True)]:
        result = uia.read(10, lambda: False, points=points, clipboard=True)
        expected = uia.CopyTarget(10, 11, frozenset({101, 102, 103}), (1,))
        assert result == (None if denied or password else expected)
        assert uia.read(10, lambda: False, points=points) is None


@pytest.mark.parametrize("badge", [True, False])
def test_slow_uia_initialization_before_ready(qapp, monkeypatch, badge):
    from threading import Thread, get_ident
    from types import SimpleNamespace

    now = 10.
    calls = []

    def automation(stack):
        nonlocal now
        now += .7
        calls.append(get_ident())
        stack.callback(lambda: calls.append(get_ident()))
        return object()

    monkeypatch.setattr(uia, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(uia, "_user", Mock(), raising=False)
    monkeypatch.setattr(uia, "_automation", automation)
    monkeypatch.setattr(uia, "monotonic", lambda: now)
    monkeypatch.setattr(controller, "monotonic", lambda: now)
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: 11)
    monkeypatch.setattr(uia, "window_pid", lambda hwnd: 20)
    monkeypatch.setattr(uia, "_allowed", lambda pid: True)
    monkeypatch.setattr(uia, "_client_area", lambda *args: True)
    monkeypatch.setattr(uia, "_interface", lambda stack, obj: obj)
    monkeypatch.setattr(uia, "_integer", lambda obj, slot: 20 if slot == 20 else 0)
    monkeypatch.setattr(uia, "_get", lambda *args, **kwargs: Mock(value=True))
    monkeypatch.setattr(uia, "_selected", lambda *args: uia.Selection("invoice", (20, 10, 70, 20)))
    monkeypatch.setattr(gesture, "register", lambda hwnd: True)
    ctrl = controller.SelectionController(qapp)
    ctrl.configure(True, False)
    ctrl._present = Mock()
    ctrl.worker = Mock()
    ctrl.worker.is_alive.return_value = False
    ctrl.waiting_ready = True
    ctrl.pipe, child = Pipe()
    reader = Thread(target=uia.serve, args=(child,))
    reader.start()
    try:
        for auto in (badge, not badge):
            if auto:
                ctrl.probe(10, ((20, 20), (90, 20)))
            else:
                ctrl.trigger(hotkey=True)
            if ctrl.waiting_ready:
                assert ctrl.pipe.poll(2)
                ctrl._poll()
            assert ctrl.pipe.poll(1), "初始化占用了实际取词时限"
            ctrl._poll()
            ctrl._present.assert_called_once_with(uia.Selection("invoice", (20, 10, 70, 20)))
            ctrl._present.reset_mock()
        assert len(calls) == 1 and calls[0] != get_ident()
    finally:
        ctrl.shutdown()
        reader.join(2)
    assert not reader.is_alive() and calls == [calls[0]] * 2


@pytest.mark.parametrize("phase", [
    "starting", "ready", "probe", "reaping", "other_key", "later_input", "change_focus",
    "reap_timeout", "restart_failure",
])
def test_windows_hotkey_and_raw_input(qapp, monkeypatch, phase):
    import ctypes as C
    from ctypes import wintypes as W
    from types import SimpleNamespace
    from tray import hotkey

    user = Mock()
    user.GetDoubleClickTime.return_value = 500
    user.GetMessageTime.return_value = 1000
    monkeypatch.setattr(gesture, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(gesture, "_user", user, raising=False)
    monkeypatch.setattr(hotkey, "_user32", user)
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: 11)
    ctrl = controller.SelectionController(qapp)
    ctrl.configure(True, True)
    ctrl._show = Mock()
    keys = hotkey.GlobalHotkey(qapp)
    hid = keys.register("Alt+T", lambda: ctrl.trigger(hotkey=True), no_repeat=True)
    ctrl.update_hotkey("selection", "Alt+T")
    ctrl.pipe, old = Pipe()
    ctrl.worker = Mock()
    ctrl.worker.is_alive.return_value = False
    ctrl.waiting_ready = phase == "starting"
    hint = Mock()
    monkeypatch.setattr(controller, "show_toast", hint)
    context = Mock()
    parent, child = Pipe()
    context.Pipe.return_value = parent, Mock()
    context.Process.return_value.is_alive.return_value = False
    monkeypatch.setattr(controller, "get_context", lambda method: context)

    def raw_key(vk):
        def get_data(handle, command, data, size, header):
            data._obj.header.kind = 1
            C.c_ushort.from_address(C.addressof(data._obj) + header + 6).value = vk
            return size._obj.value
        user.GetRawInputData.side_effect = get_data
        event = W.MSG(message=0xff, lParam=42)
        ctrl.monitor.nativeEvent(b"windows_generic_MSG", C.addressof(event))

    try:
        replacing = phase in ("probe", "reaping", "change_focus", "reap_timeout", "restart_failure")
        if replacing:
            ctrl.probe(10, ((20, 20), (90, 20)))
            assert old.recv()[2]["points"]
            if phase == "reaping":
                raw_key(18)
                assert ctrl.reaper.isActive()
        event = W.MSG(message=hotkey.WM_HOTKEY, wParam=hid, lParam=(ord("T") << 16) | 1, time=1000)
        assert keys._filter.nativeEventFilter(b"windows_dispatcher_MSG", C.addressof(event))[0]
        assert ctrl.timer.isActive(), "热键被在途自动取词或进程回收吞掉"
        if phase == "later_input":
            user.GetMessageTime.return_value += 1
        raw_key(ord("X" if phase == "other_key" else "T"))
        if phase in ("other_key", "later_input"):
            assert not ctrl.timer.isActive()
            return
        assert ctrl.timer.isActive(), "同一次快捷键的 WM_INPUT 不应取消取词"
        if phase == "starting":
            assert not old.poll()
            old.send("ready")
            ctrl._poll()
        if replacing:
            if phase == "change_focus":
                monkeypatch.setattr(uia, "focused_window", lambda hwnd: 12)
            if phase == "reap_timeout":
                monkeypatch.setattr(controller, "monotonic", lambda: ctrl.deadline + 1)
            if phase == "restart_failure":
                context.Process.return_value.start.side_effect = OSError
            ctrl._poll()
            ctrl._reap()
            if phase in ("reap_timeout", "restart_failure"):
                hint.assert_called_once()
                assert not ctrl.timer.isActive() and not ctrl.copy_job
                return
            child.send("ready")
            ctrl._poll()
            if phase == "change_focus":
                assert not child.poll() and not ctrl.timer.isActive()
                return
        target = child if replacing else old
        assert target.poll() and target.recv()[2]["points"] is None
        target.send(uia.Selection("invoice"))
        ctrl._poll()
        ctrl._show.assert_called_once_with(uia.Selection("invoice"))
    finally:
        keys.unregister()
        ctrl.shutdown()
        old.close()
        parent.close()
        child.close()


@pytest.mark.parametrize("badge", [True, False])
@pytest.mark.parametrize("case", ["cold", "warm", "focus", "password", "denied", "cancel", "empty", "copy"])
def test_chromium_selection_before_screenshot(qapp, monkeypatch, badge, case):
    """模拟 UIA 客户端已就绪，但前台网页仍只有窗口外壳。"""
    from types import SimpleNamespace

    now = 10.
    focus = 11
    user = Mock()
    user.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", "Chrome_RenderWidgetHostHWND") or 1
    monkeypatch.setattr(uia, "_user", user, raising=False)
    monkeypatch.setattr(uia, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(uia, "foreground", lambda: 10)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: focus)
    monkeypatch.setattr(uia, "window_pid", lambda hwnd: 20)
    monkeypatch.setattr(uia, "_allowed", lambda pid, **kwargs: case != "denied")
    monkeypatch.setattr(uia, "_client_area", lambda *args: True)
    monkeypatch.setattr(uia, "_interface", lambda stack, obj: obj)
    monkeypatch.setattr(uia, "_integer", lambda obj, slot: 20 if slot == 20 else int(case == "password"))
    monkeypatch.setattr(gesture, "register", lambda hwnd: True)
    monkeypatch.setattr(controller, "monotonic", lambda: now)
    monkeypatch.setattr(controller, "show_toast", Mock())
    ctrl = controller.SelectionController(qapp)
    ctrl.configure(True, case == "copy")
    ctrl.worker = Mock()
    ctrl.worker.is_alive.return_value = False
    ctrl.pipe, child = Pipe()
    ctrl._present = Mock()
    selection = uia.Selection("invoice", (20, 10, 70, 20))
    renderer = Mock(value=True)
    target = uia.CopyTarget(10, 11, frozenset({20}), (1,))
    queries = []

    def get(obj, slot, *args, **kwargs):
        nonlocal now, focus
        if slot == 6:  # ElementFromHandle，只有渲染子窗口能唤醒网页
            assert args[0].value == 11
            queries.append("renderer")
            return renderer
        if slot == 14:
            assert obj is renderer and args[0].value == 10014
            queries.append("pattern")
            now += .65
            if case == "focus":
                focus = 12
        return Mock(value=True)

    def selected(stack, element, stopped, fallback, points):
        queries.append("selection")
        if case == "warm" or "pattern" in queries and case == "cold":
            return selection
        if fallback:
            assert "pattern" in queries
            return fallback()

    monkeypatch.setattr(uia, "_get", get)
    monkeypatch.setattr(uia, "_selected", selected)
    monkeypatch.setattr(uia, "_runtime_id", lambda stack, element: (1,))
    monkeypatch.setattr(uia, "sleep", lambda delay: None)
    try:
        if badge:
            ctrl.probe(10, ((20, 20), (90, 20)))
        else:
            ctrl.trigger(hotkey=True)
        hwnd, deadline, options = child.recv()
        result = uia.read(hwnd, lambda: now >= deadline or case == "cancel" and "renderer" in queries,
                          automation=object(), **options)
        if case in ("warm", "cold"):
            assert result == selection
            assert now < deadline
            child.send(result)
            ctrl._poll()
            ctrl._present.assert_called_once_with(selection)
        elif case == "copy":
            assert result == target
        else:
            assert result is None
        assert queries.count("renderer") == int(case not in ("warm", "denied", "password"))
        assert queries.count("selection") <= (2 if case in ("cold", "empty", "copy") else 1)
    finally:
        child.close()
        ctrl.shutdown()
