"""用失焦的框选窗口和延迟响应的无障碍提供程序复现 Teams 截图问题。"""
import threading
import time
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame, ScreenshotFlow, snap, teams
from tools.check_snap_hit import FakeAccessible, FakeUiaTree, FakeUser32, WINDOW

POINT = QPoint(115, 100)
BUTTON = QRect(100, 90, 35, 25)
PANEL = QRect(70, 60, 160, 80)


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    assert predicate()


@pytest.fixture
def capture(qapp, monkeypatch):
    pixmap = QPixmap(WINDOW.size())
    pixmap.fill(Qt.white)
    shot = DesktopCapture([ScreenFrame(qapp.primaryScreen(), WINDOW, pixmap, QPoint())])
    monkeypatch.setattr("capture.flow.capture_virtual_desktop", lambda: shot)
    monkeypatch.setattr(snap, "_IS_WIN", False)
    keys = Mock()
    keys.register_escape.return_value = 17
    flow = ScreenshotFlow(qapp, hotkeys=keys)
    try:
        flow.start()
        yield flow, keys
    finally:
        flow.cancel()
        flow.deleteLater()


def test_lost_focus_during_blocked_query(capture, monkeypatch):
    flow, keys = capture
    win = flow._win
    detector = win._snap
    detector._windows = [(7, WINDOW)]
    detector._window_api = FakeUser32
    detector._only_window = False
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()

    def blocked(*_):
        entered.set()
        release.wait(4)
        return [BUTTON]

    provider = Mock(hit_path=blocked, close=closed.set, one_off=False, cells=())
    monkeypatch.setattr(snap, "_try_init_msaa", lambda: provider)
    monkeypatch.setattr(win._manager, "cursor_sample", lambda: (POINT, POINT, win._windows[0].frame.screen))
    win._pointer_pos = QPoint(5, 5)
    win._windows[0].clearFocus()
    try:
        win._poll_pointer()
        wait_for(entered.is_set)
        assert win._snap_rect == WINDOW
        keys.register_escape.call_args.args[0]()
        assert flow.idle and not win._windows and detector._stopping
        assert not win._pointer_timer.isActive() and not detector._refresh_timer.isActive()
        keys.release.assert_called_once_with(17)
    finally:
        release.set()
    wait_for(closed.is_set)
    assert win._snap_rect == WINDOW


def test_escape_handoff(capture, monkeypatch):
    flow, keys = capture
    win = flow._win
    win._set_selection(QRect(10, 10, 240, 160))
    win._edit_size()
    keys.register_escape.call_args.args[0]()
    assert not win._size_editor.isVisible() and not flow.idle
    keys.release.assert_not_called()
    annotation = Mock()
    monkeypatch.setattr("capture.flow.AnnotationWindow", annotation)
    assert win.confirm()
    keys.release.assert_called_once_with(17)
    QTest.keyClick(win._windows[0], Qt.Key_Escape)
    annotation.return_value.trigger_action.assert_called_once_with("escape")
    flow.cancel()
    keys.release.assert_called_once_with(17)


def test_webview_nested_render_window():
    pane = QRect(0, 0, 600, 500)
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (pane, [])}, browsers={1})
    provider.processes[1] = "ms-teams.exe"
    provider.widgets = {1: [7, 8]}
    provider._user32.IsWindowVisible = lambda hwnd: hwnd == 8

    def bounds(hwnd, rc):
        rc._obj.right, rc._obj.bottom = 600, 500
        return True

    provider._user32.GetWindowRect = bounds
    tree = FakeUiaTree({"window": [("bridge", QRect())], "bridge": [("button", BUTTON)]},
                       {"bridge": 50033})
    provider._uia = tree
    tree._root = Mock(wraps=tree._root)
    assert provider.hit_path(1, POINT.x(), POINT.y())[-1] == BUTTON
    tree._root.assert_called_once_with(8)
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired)


@pytest.mark.parametrize("failure", ["slow", "timeout", "error"])
def test_stationary_query_recovers(qapp, monkeypatch, failure):
    monkeypatch.setattr(snap, "_IS_WIN", True)
    monkeypatch.setattr(snap, "_win32_api", FakeUser32)
    monkeypatch.setattr(snap, "_snapshot_windows", lambda ignored: [(7, WINDOW)])
    monkeypatch.setattr(snap, "_hung_hwnds", {})
    monkeypatch.setattr(snap, "_HUNG_S", .12)
    monkeypatch.setattr(snap, "_SLOW_POINT_MS", 20)
    monkeypatch.setattr(snap, "_HIT_REUSE_S", .06)
    monkeypatch.setattr(snap, "_HUNG_COOLDOWN_S", .1)
    release = threading.Event()
    calls = []

    def query(*_):
        calls.append(1)
        if len(calls) == 1:
            if failure == "timeout":
                release.wait(4)
            elif failure == "slow":
                time.sleep(.04)
            else:
                raise OSError("UIA unavailable")
            return []
        return [BUTTON]

    monkeypatch.setattr(snap, "_try_init_msaa", lambda: Mock(
        hit_path=query, one_off=False, cells=(), ancestors=Mock(return_value=None)))
    detector = snap.RegionDetector(only_window=False)
    try:
        detector.detect(POINT)
        wait_for(lambda: detector._last_rect == BUTTON)
        assert len(calls) >= 2
    finally:
        release.set()
        detector.shutdown()


def blocked_server(pipe):
    def hit(hwnd, x, y):
        if x == 120:
            time.sleep(10)
        return [BUTTON]

    def parents(_interrupted, first):
        first([PANEL, BUTTON])
        return [WINDOW, PANEL, BUTTON]

    provider = Mock(hit_path=hit, control=BUTTON, weak=False, siblings=(BUTTON, WINDOW), has_parents=True,
                    warm=Mock(return_value=None), ancestors=parents)
    with patch.object(snap, "_Accessibility", return_value=provider):
        teams._serve(pipe)


def test_teams_process_released_on_cancel_and_timeout(monkeypatch):
    from multiprocessing import active_children

    monkeypatch.setattr(teams, "_serve", blocked_server)
    stopped = threading.Event()
    probe = teams.TeamsProbe(stopped.is_set)
    try:
        for cancel in (True, False):
            stopped.clear()
            probe.warm(7, (110, 100))
            assert probe.hit_path(7, 110, 100) == [BUTTON]
            assert probe.control == BUTTON and probe.siblings == (BUTTON, WINDOW)
            received = []
            assert probe.ancestors(stopped.is_set, received.append) == [WINDOW, PANEL, BUTTON]
            assert received == [[PANEL, BUTTON]]
            pid = probe._process.pid
            if cancel:
                stopped.set()
            assert probe.hit_path(7, 120, 100) == []
            assert probe.control is None and not probe.siblings
            assert pid not in {child.pid for child in active_children()}
    finally:
        probe.close()


def test_occupied_escape_keeps_local_fallback(capture, monkeypatch):
    from PySide6.QtWidgets import QApplication

    flow, keys = capture
    flow.cancel()
    keys.reset_mock()
    monkeypatch.setattr(QApplication, "platformName", lambda: "windows")
    monkeypatch.setattr(QApplication, "activeWindow", lambda: None)
    monkeypatch.setattr("capture.overlay._escape_pressed", Mock(side_effect=[True, True, False, True]))
    keys.register_escape.return_value = None
    flow.start()
    win = flow._win
    assert win._snap._last == win._pointer_pos
    win._poll_pointer()
    win._poll_pointer()
    assert not flow.idle
    win._poll_pointer()
    assert flow.idle and not win._pointer_timer.isActive()
    keys.release.assert_not_called()


def test_webview_rebuild_drops_stale_uia(monkeypatch):
    provider = FakeAccessible({1: (WINDOW, [])}, browsers={1})
    provider.processes[1] = "teams.exe"
    stale = provider._uia
    stale.path = Mock(side_effect=OSError("UIA_E_ELEMENTNOTAVAILABLE"))
    provider._ole32 = Mock()
    rebuilt = FakeUiaTree({"window": [("button", BUTTON)]})
    monkeypatch.setattr(snap, "_UiaTree", Mock(return_value=rebuilt))
    assert provider.hit_path(1, 115, 100) == []
    assert stale.closed
    assert provider.hit_path(1, 115, 100) == [BUTTON]
    provider.close()
    assert rebuilt.closed
