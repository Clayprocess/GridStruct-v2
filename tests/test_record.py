from struct import unpack
from unittest.mock import Mock

from PySide6.QtCore import QRect, QSettings
import pytest

from main import _bind_hotkeys
from record.capture import aligned_region
from record.preview import file_mime, save_file
from tray import HOTKEY_DEFAULTS, parse_hotkey


def test_crop_odd_physical_size():
    assert aligned_region(QRect(-131, 11, 301, 203)) == QRect(-131, 11, 300, 202)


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
