"""Windows 真桌面：录制时的 Esc 分发及混合缩放跨屏的采集边界。"""
import ctypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from check_record_desktop import BOTTOM, OUT, PAUSED, TOP, Scene, wait, wait_until

from PIL import Image, ImageChops, ImageSequence
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from capture import ScreenManager
from record import RecordFlow
from record.gif_writer import export_gif
from record.mf_writer import frames
from settings import SettingsDialog
from styles import apply_theme, tokens as T
from tray import GlobalHotkey


def escape(flow):
    assert flow.escape is not None
    assert ctypes.windll.user32.PostThreadMessageW(
        ctypes.windll.kernel32.GetCurrentThreadId(), 0x312, flow.escape, 0)
    wait(120)


def check_escape(app, flow):
    scene = Scene()
    scene.setGeometry(40, 60, 320, 200)
    scene.show()
    wait(150)
    dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    menu = QMenu()
    menu.addAction("设置")
    try:
        flow.start_region(scene.geometry())
        flow.begin()
        worker = flow.recorder
        wait_until(lambda: worker.duration > 0.5)
        path = flow.path
        assert path.exists()
        dialog.open()
        dialog._root.navigate(4)
        wait(180)
        assert app.activeModalWidget() is dialog
        edit = dialog._hotkeys["screenshot"]
        previous = edit.property("sequence")
        edit.forceActiveFocus()
        QTest.keyClick(dialog._view, Qt.Key_F3)
        assert edit.hasActiveFocus() and edit.property("sequence") == "F3"
        escape(flow)
        assert flow.recorder is worker and path.exists(), "快捷键录入 Esc 删除了录制"
        assert dialog.isVisible() and not edit.hasActiveFocus()
        assert previous != "F3" and edit.property("sequence") == dialog._s.value("hotkey/screenshot") == "F3"
        elapsed = worker.duration
        wait_until(lambda: worker.duration > elapsed)
        flow.toggle()
        paused = worker.duration
        menu.popup(dialog.geometry().center())
        wait(100)
        assert app.activePopupWidget() is menu
        escape(flow)
        assert not menu.isVisible() and dialog.isVisible()
        assert flow.recorder is worker and worker.paused and path.exists()
        escape(flow)
        assert not dialog.isVisible() and worker.paused and worker.duration == paused
        assert flow.recorder is worker and path.exists()
        flow.toggle()
        wait_until(lambda: worker.duration > paused + 0.4)
        flow.stop()
        wait_until(lambda: flow.preview)
        target = OUT / "after-escape.mp4"
        with patch("record.preview.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            flow.preview.save.click()
        flow.preview.close()
        assert flow.idle and not path.parent.exists()
        assert sum(1 for _ in frames(target)) > 8
        flow.start_region(scene.geometry())
        flow.begin()
        wait_until(lambda: flow.recorder.duration > 0.3)
        escape(flow)
        assert flow.idle and not flow.path.parent.exists()
        print("PASS Esc: shortcut edit, popup, modal, resume/save, plain cancel")
    finally:
        menu.close()
        dialog.close()
        flow.cancel()
        scene.close()


class MixedScene(Scene):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.scale(1 / self.devicePixelRatioF(), 1 / self.devicePixelRatioF())
            painter.fillRect(0, 0, 600, 600, PAUSED)
            painter.fillRect(0, 300, 300, 300, TOP)
            painter.fillRect(300, 0, 300, 200, BOTTOM)


def verify_mixed(frame):
    assert frame.size == (600, 600)
    rgb = frame.convert("RGB")
    red, green, blue = rgb.split()
    marker = ImageChops.subtract(green, ImageChops.lighter(red, blue))
    count = sum(marker.histogram()[50:])
    assert count == 0, f"成片包含 {count} 个未选中的绿色像素"
    for box, color in (((4, 304, 296, 596), TOP), ((304, 4, 596, 196), BOTTOM),
                       ((4, 4, 296, 296), None), ((304, 204, 596, 596), None)):
        part = rgb.crop(box)
        expected = color.getRgb()[:3] if color else T.CAPTURE_BACKGROUND
        diff = ImageChops.difference(part, Image.new("RGB", part.size, expected))
        assert max(hi for _, hi in diff.getextrema()) <= 25


def check_mixed(app, flow):
    # 在单块 4K 实屏上模拟两个显示器的几何，BitBlt、编码及逐帧解码都走原生路径。
    scene = MixedScene()
    scene.setGeometry(600, 400, 400, 400)
    scene.show()
    wait(200)
    manager = ScreenManager.instance()
    left, right = Mock(), Mock()
    records = {left: (QRect(0, 0, 800, 960), QRect(0, 0, 1200, 1440), 1.5),
               right: (QRect(1200, 0, 1200, 1440), QRect(1200, 0, 1200, 1440), 1.0)}
    for screen, (logical, _, scale) in records.items():
        screen.geometry.return_value = logical
        screen.availableGeometry.return_value = logical
        screen.devicePixelRatio.return_value = scale
    target = OUT / "mixed.mp4"
    try:
        # screens 是没有 deleter 的属性，成对替换并恢复同一份屏幕快照。
        with patch.multiple(manager, _records=records, _screens=tuple(records)):
            flow.start_region(QRect(600, 600, 900, 200))
            assert flow.rect == QRect(900, 600, 600, 600)
            flow.begin()
            wait_until(lambda: flow.recorder.duration > 0.8)
            flow.stop()
            wait_until(lambda: flow.preview)
            with patch("record.preview.QFileDialog.getSaveFileName", return_value=(str(target), "")):
                flow.preview.save.click()
            flow.preview.close()
            assert flow.idle and not flow.path.parent.exists()
    finally:
        flow.cancel()
        scene.close()
    count = 0
    for _, _, size, data in frames(target):
        verify_mixed(Image.frombytes("RGB", size, data, "raw", "BGRX"))
        count += 1
    gif = target.with_suffix(".gif")
    export_gif(target, gif, lambda: False)
    with Image.open(gif) as image:
        assert image.n_frames == count > 1
        for frame in ImageSequence.Iterator(image):
            verify_mixed(frame)
    print(f"PASS 150% + 100%: {count} MP4/GIF frames, selected 150000, masked 210000, marker 0")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    assert app.platformName() == "windows" and app.primaryScreen().devicePixelRatio() == 1.5
    apply_theme(app, "light")
    keys = GlobalHotkey(app)
    flow = RecordFlow(app, keys)
    try:
        with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
            (Path(folder) / "settings.ini").touch()
            if "--mixed" not in sys.argv:
                check_escape(app, flow)
            if "--escape" not in sys.argv:
                check_mixed(app, flow)
    finally:
        keys.unregister()
