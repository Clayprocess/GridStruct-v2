from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QPixmap

from capture.flow import ScreenshotFlow
from capture.screen import DesktopCapture, ScreenFrame
from settings import SettingsDialog


@pytest.mark.parametrize("entry", ["start", "start_longshot"])
def test_capture_waits_for_settings_to_close(qapp, monkeypatch, tmp_path, entry):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.dialog.get_settings", lambda: config)
    screen = qapp.primaryScreen()
    geometry = screen.geometry()
    frame = ScreenFrame(screen, geometry, QPixmap(geometry.size()), geometry.topLeft())
    capture = Mock(return_value=DesktopCapture([frame]))
    toast = Mock()
    monkeypatch.setattr("capture.flow.capture_virtual_desktop", capture)
    monkeypatch.setattr("capture.longshot.capture_virtual_desktop", capture)
    monkeypatch.setattr("capture.flow.show_toast", toast)
    flow = ScreenshotFlow(qapp)
    start = getattr(flow, entry)
    dialog = SettingsDialog()
    dialog.open()
    try:
        assert qapp.activeModalWidget() is dialog
        start()
        capture.assert_not_called()
        assert flow._win is None and flow._longshot is None
        toast.assert_called_once_with("请先关闭当前窗口后再截图")
        assert flow.idle

        dialog.reject()
        assert qapp.activeModalWidget() is None
        start()
        capture.assert_called_once_with()
        window = flow._win if entry == "start" else flow._longshot._win
        assert window._windows[0].isVisible()
        assert not flow.idle
        assert toast.call_count == 1
    finally:
        dialog.close()
        dialog.deleteLater()
        flow.cancel()
        flow.deleteLater()
