"""合成屏幕只提供坐标映射，实际裁边、弹层按键和录制清理由生产代码执行。"""

from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtWidgets import QDialog, QWidget

from capture import ScreenManager
from capture.screen import _source_pixels
from record import RecordFlow
from record.capture import Recorder, aligned_region, capture_regions


class Screen:
    def __init__(self, x, y, width, height, scale):
        self.native = QRect(x, y, width, height)
        self.scale = scale

    def geometry(self):
        return QRect(self.native.topLeft(), self.native.size() / self.scale)


class FakeScreenManager:
    logical_to_physical = ScreenManager.logical_to_physical
    logical_rect_to_physical = ScreenManager.logical_rect_to_physical

    def __init__(self, screens):
        self.screens = screens
        self._records = {s: (s.geometry(), s.native, s.scale) for s in screens}


@st.composite
def desktops(draw):
    count = draw(st.integers(1, 3))
    widths = draw(st.lists(st.integers(640, 3840), min_size=count, max_size=count))
    x = -sum(widths[:draw(st.integers(0, count - 1))])
    screens = []
    for width in widths:
        screens.append((x, draw(st.integers(-800, 800)), width, draw(st.integers(480, 2160)),
                        draw(st.sampled_from([1, 1.25, 1.5, 1.75, 2]))))
        x += width
    left = draw(st.integers(screens[0][0] - 50, x - 1))
    region = left, draw(st.integers(-900, 1900)), draw(st.integers(1, x - left + 50)), draw(st.integers(1, 2200))
    return screens, region


MIXED = [(0, 0, 3840, 2160, 1.5), (3840, 0, 1920, 1080, 1)]


@given(desktops(), st.one_of(st.none(), st.integers(0, 100)))
@example((MIXED, (2360, 600, 1780, 200)), None)
@example((MIXED, (2360, 600, 1780, 200)), 0)
@example(([(-1601, -80, 1601, 901, 1.75)], (-1601, -80, 915, 515)), 1)
def test_only_selected_pixels_are_recorded(desktop, inset):
    specs, selection = desktop
    manager = FakeScreenManager([Screen(*spec) for spec in specs])
    region = QRect(*selection)
    expected = []
    for screen in manager.screens:
        # 普通截图独立逐屏裁图，录制同一选区只允许因编码对齐而少采右下边缘。
        local = _source_pixels(region, None, screen.geometry(), screen.native, screen.scale)
        if not local.isEmpty():
            expected.append(local.translated(screen.native.topLeft()))
    if desktop == (MIXED, (2360, 600, 1780, 200)):
        assert expected == [QRect(3540, 900, 300, 300), QRect(3840, 600, 300, 200)]
    pixels = None
    if inset is not None and expected:
        pixels = QRect()
        for part in expected:
            pixels |= part
        pixels.setTopLeft(pixels.topLeft() + QPoint(min(inset, pixels.width() - 1),
                                                     min(inset, pixels.height() - 1)))
        expected = [p & pixels for p in expected if p.intersects(pixels)]
    raw = QRect()
    for part in expected:
        raw |= part
    bounds, parts = capture_regions(manager, region, pixels)
    assert bounds == aligned_region(raw)
    assert bounds.topLeft() == raw.topLeft()
    for size, original in ((bounds.width(), raw.width()), (bounds.height(), raw.height())):
        assert size % 2 == 0 and original - size in (0, 1)
    assert parts == [p & bounds for p in expected if p.intersects(bounds)]
    if any(s.geometry().contains(region) for s in manager.screens):
        assert len(parts) <= 1
    for part in parts:
        assert bounds.contains(part)
        assert any(s.native.contains(part) for s in manager.screens)
        assert pixels is None or pixels.contains(part)


class Focus(QWidget):
    def keyPressEvent(self, event):
        self.keys.append(event.key())
        event.accept()


@settings(max_examples=20)
@given(st.sampled_from(["countdown", "recording", "paused"]),
       st.lists(st.sampled_from(["popup", "modal", "both"]), max_size=4))
@example("countdown", ["modal", "popup"])
@example("recording", ["both", "modal"])
@example("paused", ["popup", "modal"])
def test_escape_protects_active_recording(qapp, stage, layers):
    keys = Mock()
    flow = RecordFlow(qapp, keys)
    dialog, popup = QDialog(), QWidget(None, Qt.Popup)
    modal_focus, popup_focus = Focus(dialog), Focus(popup)
    try:
        with patch("record.flow.exclude"), patch.object(Recorder, "start"), patch.object(Recorder, "stop") as stop:
            flow.start_region(QRect(40, 40, 320, 200))
            escape = keys.register_escape.call_args.args[0]
            if stage != "countdown":
                flow.begin()
                flow.path.write_bytes(b"recording")
                if stage == "paused":
                    flow.toggle()
            recorder = flow.recorder
            for layer in layers:
                if layer != "popup":
                    dialog.open()
                    modal_focus.setFocus()
                if layer != "modal":
                    popup.show()
                    popup_focus.setFocus()
                modal_focus.keys, popup_focus.keys = [], []
                escape()
                assert popup_focus.keys == ([] if layer == "modal" else [Qt.Key_Escape])
                assert modal_focus.keys == ([Qt.Key_Escape] if layer == "modal" else [])
                assert not flow.idle and flow.timer.isActive() and flow.recorder is recorder
                assert flow.escape is keys.register_escape.return_value
                keys.release.assert_not_called()
                stop.assert_not_called()
                if recorder:
                    assert recorder.paused == (stage == "paused")
                    assert flow.folder and flow.path.read_bytes() == b"recording"
                popup.close()
                dialog.close()
            escape()
            assert flow.idle and flow.escape is None and flow.folder is None
            assert not flow.timer.isActive()
            keys.release.assert_called_once_with(keys.register_escape.return_value)
            if recorder:
                stop.assert_called_once()
                assert not flow.path.parent.exists()
    finally:
        flow.cancel()
        for window in (popup, dialog):
            window.close()
            window.deleteLater()
        flow.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
