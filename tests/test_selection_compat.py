"""用真实管道和可控时钟区分启动等待、读取超时和兼容复制。"""

from multiprocessing import Pipe
import os
import sys
from unittest.mock import Mock

import pytest

from selection import clipboard, controller, gesture, uia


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
