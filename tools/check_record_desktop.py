"""Windows 可见桌面专项。把录制 UI 移进测试图，逐帧核对排除效果。"""
import ctypes
from pathlib import Path
import sys
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import initialize_dpi_awareness

initialize_dpi_awareness()

from PIL import Image, ImageChops, ImageSequence
from PySide6.QtCore import QEvent, QEventLoop, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QHelpEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from capture import ScreenManager
from record import RecordFlow
from record.mf_writer import frames, SECOND
from styles import apply_theme, tokens as T
from tray import GlobalHotkey

OUT = Path(r"C:\Temp\gridstruct-record-qa")
TOP, BOTTOM, AFTER, PAUSED = (QColor(T.ANNOTATION_COLORS[i]) for i in (0, 3, 5, 4))


class Scene(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.color = TOP

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), BOTTOM)
            painter.fillRect(0, 0, self.width(), self.height() // 2, self.color)


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(condition):
    deadline = monotonic() + 45
    while not condition():
        assert monotonic() < deadline, "等待超时"
        wait(20)


def verify(frame, size):
    assert frame.size == size
    w, h = size
    rgb = frame.convert("RGB")
    # 避开两个色块交界处 8 像素，其余整片比对，边框或控件混入会出现明显离群像素。
    state = min((TOP, AFTER), key=lambda c: abs(rgb.getpixel((4, 4))[1] - c.green()))
    for y0, y1, color in ((0, h // 2 - 8, state), (h // 2 + 8, h, BOTTOM)):
        part = rgb.crop((0, y0, w, y1))
        diff = ImageChops.difference(part, Image.new("RGB", part.size, color.getRgb()[:3]))
        error = max(hi for lo, hi in diff.getextrema())
        assert error <= 25, (error, rgb.getpixel((4, y0)), color.getRgb())
    return int(state == AFTER)


def run(app, mode, raw, name):
    apply_theme(app, mode)
    manager = ScreenManager.instance()
    region = manager.physical_rect_to_logical(raw)
    scene = Scene()
    scene.setGeometry(region)
    scene.show()
    wait(300)
    keys = GlobalHotkey(app)
    flow = RecordFlow(app, keys)
    stem = OUT / name
    size = (raw.width() & ~1, raw.height() & ~1)
    try:
        with patch("record.flow.show_message", side_effect=lambda *a: print(a)):
            flow.start_region(region, raw)
            wait(180)
            bar = flow.bar
            assert bar and bar.clock.text() == "3"
            assert bar.grab().save(str(OUT / f"{name}-count.png"))
            if mode == "dark":
                bar.start.click()
            else:
                wait_until(lambda: flow.recorder)
            folder = flow.path.parent
            for window in (flow.bar, flow.border):
                flag = ctypes.c_uint()
                assert ctypes.windll.user32.GetWindowDisplayAffinity(
                    ctypes.c_void_p(int(window.winId())), ctypes.byref(flag))
                assert flag.value == 0x11
            bar.move(region.topLeft())
            flow.border.setGeometry(region.adjusted(6, 6, -6, -6))
            pos = bar.pause.rect().center()
            app.sendEvent(bar.pause, QHelpEvent(QEvent.ToolTip, pos, bar.pause.mapToGlobal(pos)))
            wait_until(lambda: flow.recorder and flow.recorder.duration >= 1.25)
            assert bar.grab().save(str(OUT / f"{name}-bar.png"))
            if mode == "light":
                QTest.keyClick(bar, Qt.Key_Space)
            else:
                bar.pause.click()
            assert flow.recorder.paused
            wait(120)
            before = flow.recorder.duration
            scene.color = PAUSED
            scene.update()
            wait(650)
            assert flow.recorder.duration == before
            assert bar.grab().save(str(OUT / f"{name}-paused.png"))
            scene.color = AFTER
            scene.update()
            wait(120)
            bar.pause.click()
            wait_until(lambda: flow.recorder.duration >= before + 1.2)
            if mode == "light":
                QTest.keyClick(bar, Qt.Key_Return)
            else:
                bar.stop.click()
            wait_until(lambda: flow.preview is not None)
            preview = flow.preview
            wait(400)
            assert preview.picture.pixmap() and not preview.picture.pixmap().isNull()
            assert preview.grab().save(str(OUT / f"{name}-preview.png"))
            first = preview.started
            wait_until(lambda: preview.started > first)
            for ext in (".mp4", ".gif"):
                if ext == ".gif":
                    preview.gif.click()
                with patch("record.preview.QFileDialog.getSaveFileName",
                           return_value=(str(stem.with_suffix(ext)), "")):
                    preview.save.click()
                    wait_until(lambda: not preview.job)
            preview.close()
            wait(100)
            assert not folder.exists() and flow.idle and not keys._callbacks
    finally:
        flow.cancel()
        keys.unregister()
        scene.close()
    times, states = [], []
    mp4, gif = stem.with_suffix(".mp4"), stem.with_suffix(".gif")
    for t, d, shape, data in frames(mp4):
        states.append(verify(Image.frombytes("RGB", shape, data, "raw", "BGRX"), size))
        times.append(t / SECOND)
    assert times[0] == 0 and states == sorted(states) and set(states) == {0, 1}
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) > 0 and max(gaps) < 0.45, gaps
    with Image.open(gif) as image:
        assert image.info["loop"] == 0
        gif_frames = [(verify(frame, size), frame.info["duration"]) for frame in ImageSequence.Iterator(image)]
    assert states == [state for state, _ in gif_frames]
    elapsed = times[-1] + d / SECOND
    gif_seconds = sum(ms for _, ms in gif_frames) / 1000
    print(name, raw.size().toTuple(), "->", size, len(times), "frames",
          "max gap", round(max(gaps), 4), "s", mp4.stat().st_size, gif.stat().st_size,
          "bytes", round(elapsed, 3), gif_seconds, "s", flush=True)
    assert abs(elapsed - gif_seconds) < 0.08


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True, parents=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    assert app.platformName() == "windows"
    screen = app.primaryScreen()
    print(sys.getwindowsversion(), screen.geometry(), screen.devicePixelRatio())
    run(app, "light", QRect(600, 480, 960, 540), "light")
    run(app, "dark", QRect(600, 480, 301, 203), "dark")
    if "--full" in sys.argv:
        run(app, "dark", ScreenManager.instance().logical_rect_to_physical(screen.geometry()), "full")
    print("PASS native MP4, GIF, pause, affinity, cleanup")
