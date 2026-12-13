"""4K、150% 离屏平移。区分鼠标派发与含 Qt 绘制的帧耗时。"""
import os
import sys
from pathlib import Path
from time import perf_counter
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "1.5")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from styles import apply_theme
from tools.check_table_clipboard import merged_dialog
from tools.check_recognition_workbench import close, flush, ready_dialog, wait


def measure(app, dialog):
    dialog.resize(2560, 1440)
    flush(app)
    space = dialog.space
    assert space.devicePixelRatioF() == 1.5
    space.reset()
    flush(app)
    assert space.testAttribute(Qt.WA_OpaquePaintEvent)
    tile = space._dots.texture().cacheKey()
    initial = space.grab().toImage()
    point = QPoint(12, 980)
    before = space.cards["result"].topLeft()
    times = []
    with patch.object(space, "_place", wraps=space._place) as place:
        QTest.mousePress(space, Qt.MiddleButton, pos=point)
        start = perf_counter()
        for i in range(1, 401):
            pos = point - QPoint(0, i)
            app.sendEvent(space, QMouseEvent(QEvent.MouseMove, pos, space.mapToGlobal(pos),
                                             Qt.NoButton, Qt.MiddleButton, Qt.NoModifier))
        QTest.mouseRelease(space, Qt.MiddleButton, pos=point - QPoint(0, 400))
        burst = (perf_counter() - start) * 1000
        flush(app)
        assert space.cards["result"].topLeft() == before - QPoint(0, 400)
        for _ in range(120):
            start = perf_counter()
            space.pan(QPoint(0, -8))
            flush(app)
            times.append(1000 * (perf_counter() - start))
        print(f"{dialog.mode} DPR {space.devicePixelRatioF()} 400 moves {burst:.1f} ms, "
              f"layout {place.call_count}, frame median {sorted(times)[60]:.1f} ms, "
              f"p95 {sorted(times)[113]:.1f} ms", flush=True)
        assert not place.call_count and burst < 400 and sorted(times)[60] < 16.7
        assert space._dots.texture().cacheKey() == tile
        space.pan(QPoint(0, 400 + 8 * len(times)))
        flush(app)
        assert initial == space.grab().toImage(), "平移返回原位后有残影"
        QTest.mousePress(space, Qt.MiddleButton, pos=point)
        times.clear()
        for i in range(1, 122):
            pos = point + QPoint(5 * i, -3 * i)
            start = perf_counter()
            app.sendEvent(space, QMouseEvent(QEvent.MouseMove, pos, space.mapToGlobal(pos),
                                             Qt.NoButton, Qt.MiddleButton, Qt.NoModifier))
            space._frame.stop()
            space._flush_pan()
            flush(app)
            times.append(1000 * (perf_counter() - start))
            delta = space.cards["result"].topLeft() - before
            assert delta.x() % 2 == delta.y() % 2 == 0
            assert (delta - (pos - point)).manhattanLength() <= 2
        QTest.mouseRelease(space, Qt.MiddleButton, pos=pos)
        assert space.cards["result"].topLeft() == before + pos - point
        assert not place.call_count
        print(f"{dialog.mode} diagonal median {sorted(times)[60]:.1f} ms, p95 {sorted(times)[114]:.1f} ms")
        space.pan(point - pos)
        flush(app)
        start = perf_counter()
        for _ in range(8):
            wheel = QWheelEvent(point, space.mapToGlobal(point), QPoint(), QPoint(0, 15),
                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            app.sendEvent(space, wheel)
        assert not place.call_count
        wait(app, lambda: not space.zoom.state().value, "滚轮缩放未完成")
        flush(app)
        assert abs(space.scale - 1.08) < .001 and place.call_count < 8, (space.scale, place.call_count)
        print(f"8 wheel events, layout {place.call_count}, settled within {(perf_counter() - start) * 1000:.0f} ms")
    QTest.mousePress(space, Qt.MiddleButton, pos=point)
    QTest.mouseMove(space, point + QPoint(0, 80))
    QTest.keyClick(dialog, Qt.Key_Escape)
    stopped = space.offset
    QTest.qWait(40)
    assert space.offset == stopped and not space._press
    close(app, dialog)


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "dark")
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings), patch("ui.motion.motion_enabled", return_value=True):
            measure(app, merged_dialog(app, [(str(i), "项目", "金额", "123.00") for i in range(500)], ()))
            dialog = ready_dialog(app)
            dialog.set_mode("text")
            dialog.text_pane._text.insertPlainText("工作台长文档，核对拖动与缩放。\n" * 1000)
            measure(app, dialog)
