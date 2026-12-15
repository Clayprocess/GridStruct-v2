from struct import unpack
from unittest.mock import Mock

from PySide6.QtCore import QRect, QSettings
from PySide6.QtWidgets import QDialog, QMenu
import pytest

from capture import ScreenManager
from main import _bind_hotkeys
from record import RecordFlow
from record.capture import Recorder, aligned_region, capture_regions
from record.preview import file_mime, save_file
from tray import HOTKEY_DEFAULTS, parse_hotkey


def test_crop_odd_physical_size():
    assert aligned_region(QRect(-131, 11, 301, 203)) == QRect(-131, 11, 300, 202)


@pytest.mark.parametrize("pixels", [None, QRect(-300, 600, 600, 600)])
def test_mixed_dpi_never_captures_bounding_box(qapp, monkeypatch, pixels):
    manager = ScreenManager.instance()
    left, right = Mock(), Mock()
    left.geometry.return_value = QRect(-1200, 0, 800, 960)
    right.geometry.return_value = QRect(0, 0, 1200, 1440)
    monkeypatch.setattr(manager, "screens", (left, right))
    monkeypatch.setattr(manager, "_records", {
        left: (left.geometry(), QRect(-1200, 0, 1200, 1440), 1.5),
        right: (right.geometry(), right.geometry(), 1.0),
    })
    bounds, parts = capture_regions(manager, QRect(-600, 600, 900, 200), pixels)
    assert bounds == QRect(-300, 600, 600, 600)
    assert parts == [QRect(-300, 900, 300, 300), QRect(0, 600, 300, 200)]


def test_record_toolbar_start_pause_stop(qapp, monkeypatch):
    keys = Mock()
    flow = RecordFlow(qapp, keys)
    monkeypatch.setattr("record.flow.exclude", lambda _: None)
    start, stop = Mock(), Mock()
    monkeypatch.setattr(Recorder, "start", start)
    monkeypatch.setattr(Recorder, "stop", stop)
    try:
        flow.start_region(QRect(40, 40, 320, 200))
        bar = flow.bar
        assert bar.start.isVisible() and bar.start.icon_name == "record"
        bar.start.click()
        start.assert_called_once()
        assert not bar.start.isVisible() and bar.stop.isVisible() and bar.pause.isVisible()
        bar.pause.click()
        assert flow.recorder.paused and bar.pause.text() == "继续"
        bar.pause.click()
        assert not flow.recorder.paused and bar.pause.text() == "暂停"
        bar.stop.click()
        stop.assert_called_once()
        assert flow.bar is None and not flow.timer.isActive()
        keys.release.assert_called_once_with(keys.register_escape.return_value)
        flow.recorder.finished.emit()
        assert flow.idle and flow.folder is None
    finally:
        flow.cancel()


def test_record_esc_dismisses_popup_then_modal_then_cancels(qapp, monkeypatch):
    keys = Mock()
    flow = RecordFlow(qapp, keys)
    monkeypatch.setattr("record.flow.exclude", lambda _: None)
    dialog = QDialog()
    menu = QMenu()
    menu.addAction("设置")
    try:
        flow.start_region(QRect(40, 40, 320, 200))
        escape = keys.register_escape.call_args.args[0]
        dialog.open()
        menu.popup(dialog.pos())
        escape()
        assert not menu.isVisible() and dialog.isVisible() and not flow.idle
        escape()
        assert not dialog.isVisible() and not flow.idle
        escape()
        assert flow.idle
        keys.release.assert_called_once_with(keys.register_escape.return_value)
    finally:
        menu.close()
        dialog.close()
        flow.cancel()


@pytest.mark.parametrize("old", ["Alt+4", "Alt+Num+4"])
def test_record_defers_to_existing_shortcut_and_rollback(tmp_path, old):
    settings = QSettings(str(tmp_path / "keys.ini"), QSettings.IniFormat)
    settings.setValue("hotkey/pin", old)
    manager, tray = Mock(), Mock()
    shortcuts = {}
    callbacks = {key: Mock() for key in (*HOTKEY_DEFAULTS, "record")}

    def register(text, callback, **kwargs):
        key = parse_hotkey(text)
        assert key not in shortcuts
        shortcuts[key] = callback
        return key

    manager.register.side_effect = register
    manager.set_callback.side_effect = shortcuts.__setitem__
    manager.release.side_effect = shortcuts.pop
    apply, _ = _bind_hotkeys(manager, callbacks, settings, tray)
    key = parse_hotkey("Alt+4")
    assert shortcuts[key] is callbacks["pin"]
    tray.set_hotkey.assert_any_call("record", "")
    rollback = apply.snapshot()
    assert not apply(HOTKEY_DEFAULTS)
    assert shortcuts[key] is callbacks["record"]
    tray.set_hotkey.assert_any_call("record", "Alt+4")
    assert not rollback()
    assert shortcuts[key] is callbacks["pin"]
    assert settings.value("hotkey/pin") == old


def test_virtual_file_survives_close(tmp_path):
    source = tmp_path / "录制.mp4"
    source.write_bytes(b"video")
    mime = file_mime(source)
    source.unlink()
    descriptor = mime.data('application/x-qt-windows-mime;value="FileGroupDescriptorW"')
    count, length, name = unpack("<I68xI520s", descriptor.data())
    assert (count, length, name.decode("utf-16-le").rstrip("\0")) == (1, 5, source.name)
    assert mime.data('application/x-qt-windows-mime;value="FileContents"').data() == b"video"


def test_save_failure_preserves_existing_file(tmp_path):
    target = tmp_path / "existing.mp4"
    target.write_bytes(b"keep")
    with pytest.raises(OSError):
        save_file(tmp_path / "missing.mp4", target)
    assert target.read_bytes() == b"keep"
