"""长截图离屏验收：像素、恢复状态、停止清理与明暗控制条；不读取桌面。"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QImage, QPixmap, QTransform, QFontDatabase, QPainter, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton
from capture.longshot import ImageStitcher, LongShotBar, LongShotFlow, MAX_STITCH_LENGTH
from styles import apply_theme, tokens as T


app = QApplication([])
app.setQuitOnLastWindowClosed(False)
if sys.platform == "win32":
    for font in ("arial.ttf", "msyh.ttc"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / font))
errors = []


def report_error(kind, value, tb):
    errors.append(f"{kind.__name__}: {value}")
    sys.__excepthook__(kind, value, tb)


sys.excepthook = report_error
out = Path(__file__).resolve().parents[1] / ".scratch/longshot21"
out.mkdir(parents=True, exist_ok=True)


def flush():
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not errors, errors


def texture(width, height):
    data = np.random.default_rng(903).integers(0, 256, (height, width, 3), dtype=np.uint8)
    return QPixmap.fromImage(QImage(data.data, width, height, data.strides[0], QImage.Format_RGB888).copy())


source = texture(160, 2600)


def frame(y, dpr=1, horizontal=False):
    pm = source.copy(0, y, 160, 400)
    if horizontal:
        pm = pm.transformed(QTransform().rotate(-90))
    pm.setDevicePixelRatio(dpr)
    return pm


def pixels(pm):
    image = pm.toImage()
    image.setDevicePixelRatio(1)
    return image


def check_pixels():
    for horizontal in (False, True):
        for dpr in (1, 1.25, 1.5, 2, 2.25):
            for positions in ((0, 137, 274), (0, 352, 704), (0, 137, 176)):
                stitch = ImageStitcher(horizontal)
                for y in positions:
                    assert stitch.feed(frame(y, dpr, horizontal)), (horizontal, dpr, y)
                expected = source.copy(0, 0, 160, positions[-1] + 400)
                if horizontal:
                    expected = expected.transformed(QTransform().rotate(-90))
                assert pixels(stitch.result) == pixels(expected), (horizontal, dpr, positions)
                assert stitch.result.devicePixelRatio() == dpr
                original = pixels(stitch.result)
                assert not stitch.feed(frame(1900, dpr, horizontal))
                assert pixels(stitch.result) == original
                assert stitch.relocate(frame(0, dpr, horizontal))
                assert stitch.viewport_start == 0
                assert pixels(stitch.result) == original
                assert stitch.feed(frame(100, dpr, horizontal), reverse=True)
                assert pixels(stitch.result) == original, "恢复回滚裁掉已有历史"
                for y in (positions[-1], positions[-1] + 123):
                    assert stitch.feed(frame(y, dpr, horizontal))
                expected = source.copy(0, 0, 160, positions[-1] + 523)
                if horizontal:
                    expected = expected.transformed(QTransform().rotate(-90))
                assert pixels(stitch.result) == pixels(expected)
                assert stitch.feed(frame(90, dpr, horizontal), reverse=True)
                assert stitch.height == 490, "普通反向滚动应保留既有裁尾语义"
    tall = texture(64, MAX_STITCH_LENGTH + 400)
    stitch = ImageStitcher()
    assert stitch.feed(tall.copy(0, 0, 64, MAX_STITCH_LENGTH - 200))
    assert stitch.feed(tall.copy(0, MAX_STITCH_LENGTH - 500, 64, 700))
    assert stitch.height == MAX_STITCH_LENGTH
    assert pixels(stitch.result) == pixels(tall.copy(0, 0, 64, MAX_STITCH_LENGTH))
    print("PASS: 30 pixel/DPR/axis cases; recovery preserves history; normal reverse; length cap")


class Hook:
    stopped = False
    def cancel_scroll(self): pass
    def stop(self): self.stopped = True


def sticky_frame(y, dpr=1, horizontal=False):
    pm = frame(y)
    with QPainter(pm) as painter:
        painter.fillRect(0, 0, 160, 30, QColor(T.LIGHT["primary"]))
        painter.fillRect(0, 380, 160, 20, QColor(T.LIGHT["secondary"]))
    if horizontal:
        pm = pm.transformed(QTransform().rotate(-90))
    pm.setDevicePixelRatio(dpr)
    return pm


def check_sticky_recovery():
    for horizontal in (False, True):
        for dpr in (1, 1.5, 2):
            make_frame = lambda y: sticky_frame(y, dpr, horizontal)
            stitch = ImageStitcher(horizontal)
            for y in (0, 137, 274):
                assert stitch.feed(make_frame(y))
            saved = pixels(stitch.result)
            unchanged = sticky_frame(274)
            with QPainter(unchanged) as painter:
                painter.fillRect(0, 380, 160, 20, QColor(T.LIGHT["primary"]))
            if horizontal:
                unchanged = unchanged.transformed(QTransform().rotate(-90))
            unchanged.setDevicePixelRatio(dpr)
            assert not stitch.feed(unchanged), "仅底栏变化不能算成滚动追加"
            assert pixels(stitch.result) == saved
            assert not stitch.feed(make_frame(1800))
            for y in (0, 100, 274):
                assert stitch.relocate(make_frame(y)), ("sticky relocation", horizontal, dpr, y)
                assert stitch.viewport_start == y
                assert pixels(stitch.result) == saved
            assert stitch.feed(make_frame(100), reverse=True)
            assert pixels(stitch.result) == saved, "恢复中的反向滚动不得裁掉历史"
            assert stitch.feed(make_frame(274))
            for y, reverse in ((411, False), (90, True)):
                assert stitch.feed(make_frame(y), reverse=reverse)
                expected = source.copy(0, 0, 160, y + 400)
                with QPainter(expected) as painter:
                    painter.fillRect(0, 0, 160, 30, QColor(T.LIGHT["primary"]))
                    painter.fillRect(0, y + 380, 160, 20, QColor(T.LIGHT["secondary"]))
                if horizontal:
                    expected = expected.transformed(QTransform().rotate(-90))
                assert pixels(stitch.result) == pixels(expected), "追加和反向裁尾必须保留一份底栏"
    print("PASS: sticky recovery, resume, reverse pixels across axes and DPR")


def test_screen():
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1920, 1080))
    return SimpleNamespace(cursor_position=lambda: QPoint(30, 30), screens=[], screen_at=lambda point: screen)


def setup_flow(automatic=False):
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    flow._manager = test_screen()
    flow._screen_region = flow._region = QRect(0, 0, 160, 400)
    flow._bar = LongShotBar()
    flow._bar.move(1000, 0)
    flow._bar.finished.connect(flow._finish)
    flow._bar.cancelled.connect(flow._cleanup)
    flow._bar.toggled.connect(flow._toggle_capture)
    flow._hook = Hook()
    flow._started = flow._running = flow._has_increment = True
    flow._bar.set_running(True)
    flow._bar.mode.setChecked(automatic)
    for y in (0, 137, 274):
        assert flow._stitcher.feed(frame(y))
    flow._last_frame = frame(274)
    return flow, delivered


def sample(flow, pm, delta=-120, expire=False):
    flow._queue_sample(delta)
    if expire:
        flow._sample_deadline = -1
    with patch.object(flow, "_grab", return_value=pm):
        flow._sample_frame()


def check_short_region():
    from capture import DesktopCapture, ScreenFrame

    width, height = 1242, 216

    def run(horizontal, automatic, positions, *, bars="none", fixed=100, gap=False, finish_on_gap=False):
        data = np.random.default_rng(104).integers(4, 251, (2100, width, 3), dtype=np.uint8)
        if bars == "duplicate":
            data[492:604] = data[368:480]
        elif bars == "inner":
            data[540:583] = data[389:432]
        elif bars == "tail":
            # 历史到 440，下一帧始于 432。用 35 行周期让两段相隔 35 的 43 行完全相同。
            data[432:475] = np.tile(data[397:432], (2, 1, 1))[:43]
            assert np.array_equal(data[397:440], data[432:475])
        elif bars == "period":
            data[216:632] = np.tile(data[216:324], (4, 1, 1))[:416]
        elif bars == "separator":
            data[389:432] = data[0, 0]
            data[400] = data[1]
        elif bars == "none":
            # 80% 步幅的 43 行交叠全部空白，只能用框外纹理确认位置。
            data[389:432] = QColor(T.LIGHT["background"]).getRgb()[:3]

        def image(rows):
            return QPixmap.fromImage(QImage(rows.data, width, len(rows), rows.strides[0], QImage.Format_RGB888).copy())

        page = image(data)
        orientation = QTransform().rotate(-90) if horizontal else QTransform()
        origin = QPoint(-1800, 25)
        dpr = 1.5
        screen_size = (648, width) if horizontal else (width, 648)
        physical = QRect(origin + (QPoint(216, 0) if horizontal else QPoint(0, 216)),
                         QSize(height, width) if horizontal else QSize(width, height))
        region = QRect(origin + (QPoint(144, 0) if horizontal else QPoint(0, 144)),
                       QSize(144, 828) if horizontal else QSize(828, 144))
        offset = 0
        grabs = []

        def capture_region(rect, pixels):
            grabs.append(QRect(pixels))
            local = pixels.translated(-origin)
            rows = data[offset:offset + 648].copy()
            if bars in ("duplicate", "inner", "separator"):
                rows[:fixed], rows[-fixed:] = data[0, 0], data[-1, 0]
            elif bars == "identical":
                rows[:60] = rows[-60:] = data[1550:1610]
            elif bars in ("upper", "period"):
                rows[:216] = data[0, 0]
            elif bars == "lower":
                rows[-216:] = data[-1, 0]
            pm = image(rows).transformed(orientation).copy(local)
            pm.setDevicePixelRatio(dpr)
            return pm

        screen = QRect(origin, QSize(*screen_size))
        initial = capture_region(region, screen)
        geometry = QRect(origin, screen.size() / dpr)
        shot = DesktopCapture([ScreenFrame(app.primaryScreen(), geometry, initial, origin)])
        delivered = []
        flow = LongShotFlow(app, delivered.append)
        flow._manager = test_screen()
        flow._manager.cursor_position = region.center
        flow._manager.capture_region = capture_region
        with patch("capture.wheelhook.WheelHook.start", return_value=True):
            flow.start_region(shot, region, physical)
        flush()
        if horizontal:
            flow._bar.direction.click()
        flow._bar.move(100, 100)
        if automatic:
            with patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._focus_scroll_target", return_value=123):
                flow._bar.mode.click()
            flow._sample_frame()
            flow._sample_frame()
            assert flow._auto_timer.isActive()

        def forward():
            if automatic:
                flow._auto_pending = True
                flow._on_injected_wheel(120 if horizontal else -120)
            elif horizontal:
                flow._on_horizontal_wheel(60)
            else:
                flow._on_wheel(-60)
            assert flow._sample_timer.isActive()

        for step in positions:
            forward()
            for offset in step:
                flow._sample_frame()
                if automatic and offset != step[-1]:
                    # 低帧率动画可能在两次采样间没有重绘。
                    flow._sample_frame()
                    assert flow._sample_timer.isActive(), "只停留一帧就漏掉了后续滚动"
            if gap and offset in (324, 600):
                flow._sample_deadline = -1
                flow._sample_frame()
                history = height + (8 if bars == "tail" else 0)
                expected = page.copy(0, 216, width, history).transformed(orientation)
                assert flow._recovering and pixels(flow._stitcher.result) == pixels(expected), (
                    bars, fixed, horizontal, automatic, flow._stitcher.height)
                assert not flow._auto_timer.isActive()
                if finish_on_gap:
                    break
                # 回到历史起点或半步处，未采到的行不能从框外借。
                offset = 0 if bars == "tail" else 162
                with patch("capture.longshot._check_scroll_target"):
                    flow._sample_frame()
                    if automatic:
                        flow._sample_frame()
                    if fixed == 168:
                        assert flow._recovering and not flow._auto_timer.isActive()
                        assert flow._stitcher.viewport_start == 0 and pixels(flow._stitcher.result) == pixels(expected)
                        offset = 81
                        flow._sample_frame()
                        if automatic:
                            flow._sample_frame()
                assert not flow._recovering and flow._auto_timer.isActive() == automatic
                assert flow._stitcher.viewport_start == offset
                expected = page.copy(0, 216, width, max(history, height + offset)).transformed(orientation)
                assert pixels(flow._stitcher.result) == pixels(expected)
                forward()
                for offset in ((162, 243, 324) if fixed == 168 else (216 if bars == "tail" else 324,)):
                    flow._sample_frame()
                    assert flow._stitcher.viewport_start == offset
                    assert pixels(flow._stitcher.result) == pixels(page.copy(0, 216, width, height + offset).transformed(orientation))
            if automatic:
                for _ in range(3):
                    flow._sample_frame()
                assert not flow._sample_timer.isActive()
            expected = page.copy(0, 216, width, height + offset).transformed(orientation)
            assert not flow._recovering
            assert pixels(flow._stitcher.result) == pixels(expected), (horizontal, automatic, step, flow._stitcher.height)
            assert flow._stitcher.result.devicePixelRatio() == dpr
        assert len(grabs) > 1 and all(rect == screen for rect in grabs[1:])
        flow._finish()
        flush()
        assert len(delivered) == 1 and pixels(delivered[0]) == pixels(expected)
        assert delivered[0].devicePixelRatio() == dpr
        flow.deleteLater()
        flush()

    for horizontal in (False, True):
        for automatic in (False, True):
            run(horizontal, automatic, [(173,), (381,), (597,), (797, 867), (1075, 1191)])
            for finish in (True, False):
                for bars, fixed in (("duplicate", 100), ("duplicate", 168), ("inner", 108)):
                    run(horizontal, automatic, [(324,)], bars=bars, fixed=fixed, gap=True, finish_on_gap=finish)
                run(horizontal, automatic, [(8,), (600,)], bars="tail", gap=True, finish_on_gap=finish)
            run(horizontal, automatic, [(162, 324)], bars="duplicate")
            run(horizontal, automatic, [(324,)], bars="inner", fixed=216, gap=True, finish_on_gap=True)
            run(horizontal, automatic, [(81,), (162,), (243,), (324,)], bars="inner", fixed=216)
            run(horizontal, automatic, [(173,)], bars="separator")
            run(horizontal, automatic, [(173,)], bars="identical")
            run(horizontal, automatic, [(100, 173)], bars="identical")
            run(horizontal, automatic, [(200,)], bars="period")
            run(horizontal, automatic, [(200,)], bars="upper")
            run(horizontal, automatic, [(216,)], bars="lower")
            run(horizontal, automatic, [(324,)], bars="upper", gap=True)
    run(False, False, [(324,)], gap=True)
    print("PASS: stationary bars, repeated blocks, gap delivery, rollback and exact resumption")
    print("PASS: short viewport, 80–150% wheel travel, automatic/manual, horizontal/vertical, gap recovery")


def check_sample_target():
    from capture import DesktopCapture, ScreenFrame

    for horizontal in (False, True):
        rotate = QTransform().rotate(-90) if horizontal else QTransform()
        page = texture(64, 960)
        first = page.copy(0, 0, 64, 648).transformed(rotate)
        area = QRect(216, 0, 216, 64) if horizontal else QRect(0, 216, 64, 216)
        shot = DesktopCapture([ScreenFrame(app.primaryScreen(), first.rect(), first, QPoint())])
        for automatic in (False, True):
            for target in ("other", "same", "controls", "covered", "resume"):
                delivered = []
                flow = LongShotFlow(app, delivered.append)
                flow._manager = test_screen()
                flow._manager.cursor_position = area.center
                with patch("capture.wheelhook.WheelHook.start", return_value=True):
                    flow.start_region(shot, area, area)
                flush()
                if horizontal:
                    flow._bar.direction.click()
                flow._bar.move(1000, 0)
                if target == "controls":
                    flow._bar.move(area.center())
                    flow._manager.screen_at = lambda point: app.primaryScreen()
                    flow._manager.logical_to_physical = lambda point, screen: point
                flow._scroll_target = active = owner = 101
                controls = int(flow._bar.winId())
                flow._bar.mode.setChecked(automatic)
                flow._begin_sampling(False)
                old = flow._reference
                user32 = Mock()
                user32.GetForegroundWindow.side_effect = lambda: active

                def window_at(api, x, y, ignored):
                    assert api is user32 and area.contains(x, y)
                    assert not flow._bar.geometry().contains(x, y)
                    return owner, False

                def grab(*args):
                    nonlocal active, owner
                    pm = page.copy(0, 96, 64, 648)
                    if target in ("other", "covered"):
                        owner = 202
                        active = 202 if target == "other" else controls
                    elif target == "controls":
                        active = controls
                    if owner != 101:
                        with QPainter(pm) as painter:
                            painter.fillRect(0, 336, 64, 96, QColor(T.LIGHT["foreground"]))
                    return pm.transformed(rotate)

                flow._manager.capture_region = Mock(side_effect=grab)
                with patch("capture.longshot._IS_WIN", True), patch("capture.longshot.QApplication") as platform, \
                        patch("ctypes.WinDLL", create=True, return_value=user32), \
                        patch("capture.snap._window_at", side_effect=window_at), \
                        patch.object(flow._bar, "set_preview", wraps=flow._bar.set_preview) as preview:
                    platform.platformName.return_value = "windows"
                    if target == "resume":
                        flow._enter_recovery()
                        active = owner = 202
                        flow._sample_frame()
                        assert not flow._running and flow._recovering
                        active = controls
                        toggle = flow._bar._toggle
                        flow._manager.cursor_position = lambda: toggle.mapToGlobal(toggle.rect().center())
                        for owner in (202, None):
                            QTest.mouseClick(toggle, Qt.LeftButton)
                            flow._sample_frame()
                            assert not flow._running and "请返回原窗口" in flow._bar._status.text()
                            assert flow._stitcher.height == 216 and flow._reference is old
                            assert flow._candidate is flow._attempted_frame is None
                            flow._manager.capture_region.assert_not_called()
                            preview.assert_not_called()
                        owner = 101
                        QTest.mouseClick(toggle, Qt.LeftButton)
                        if automatic:
                            flow._sample_frame()
                    flow._sample_frame()
                    user32.GetCursorPos.assert_not_called()
                    if target in ("other", "covered"):
                        assert not flow._running and "窗口已变化" in flow._bar._status.text()
                        assert flow._candidate is flow._attempted_frame is flow._witness is None
                        assert flow._reference is old and flow._samples == 0
                        preview.assert_not_called()
                    else:
                        assert flow._running == (target != "resume" or not automatic)
                        assert not flow._recovering and flow._stitcher.viewport_start == 96
                        preview.assert_called_once()
                flow._finish()
                flush()
                expected = page.copy(0, 216, 64, 216 if target in ("other", "covered") else 312)
                assert len(delivered) == 1 and pixels(delivered[0]) == pixels(expected.transformed(rotate))
                flow.deleteLater()
                flush()
    print("PASS: ordinary capture and resume reject foreign windows behind controls, original target resumes")


def check_auto_grab_interruption():
    from capture import DesktopCapture, ScreenFrame, ScreenManager

    for horizontal in (False, True):
        initial = texture(64, 648)
        if horizontal:
            initial = initial.transformed(QTransform().rotate(-90))
        area = QRect(216, 0, 216, 64) if horizontal else QRect(0, 216, 64, 216)
        shot = DesktopCapture([ScreenFrame(app.primaryScreen(), initial.rect(), initial, QPoint())])
        for case in ("cursor", "controls", "target", "layout", "pause", "finish", "cancel", "manual"):
            delivered = []
            flow = LongShotFlow(app, delivered.append)
            flow._manager = test_screen()
            flow._manager.cursor_position = area.center
            flow._manager.capture_region = lambda *args: initial
            switched = False

            def check_target(*args):
                if switched:
                    raise OSError("合成目标已切换")

            def grab():
                nonlocal switched
                if case == "cursor":
                    flow._manager.cursor_position = lambda: QPoint(-1, -1)
                elif case == "controls":
                    flow._bar.move(area.center())
                elif case == "target":
                    switched = True
                elif case == "layout":
                    ScreenManager.instance().changed.emit()
                elif case == "pause":
                    flow._bar._toggle.click()
                elif case == "finish":
                    flow._bar._finish_button.click()
                elif case == "cancel":
                    flow._bar._cancel.click()
                else:
                    flow._bar.mode.click()
                return initial

            with patch("capture.wheelhook.WheelHook.start", return_value=True), \
                    patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._focus_scroll_target", return_value=123), \
                    patch("capture.longshot._check_scroll_target", side_effect=check_target), \
                    patch("capture.longshot._send_scroll") as send:
                flow.start_region(shot, area, area)
                flush()
                if horizontal:
                    flow._bar.direction.click()
                flow._bar.move(1000, 0)
                flow._bar.mode.click()
                flow._sample_frame()
                flow._sample_frame()
                assert flow._auto_timer.isActive()
                hook = flow._hook
                with patch.object(flow, "_grab", side_effect=grab) as captured:
                    flow._auto_tick()
                captured.assert_called_once()
                assert not send.called, (case, horizontal)
                assert not flow._auto_pending and not flow._ack_timer.isActive()
                assert flow._running == (case == "manual")
                if case not in ("finish", "cancel"):
                    flow._bar._finish_button.click()
                hook.injectedWheel.emit(120 if horizontal else -120)
                flush()
                flow._auto_tick()
                flow._sample_frame()
                send.assert_not_called()
                assert len(delivered) == int(case != "cancel")
                if delivered:
                    assert pixels(delivered[0]) == pixels(initial.copy(area))
                assert not flow.is_active and flow._reference is flow._candidate is flow._witness is None
                flow.deleteLater()
                flush()
    print("PASS: capture interruption before injection on both axes, no send or late callbacks")


def check_short_timer():
    from time import monotonic
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QScrollBar, QStyle, QStyleOptionSlider
    from capture import DesktopCapture, ScreenFrame

    def wait_for(predicate):
        until = monotonic() + 5
        while not predicate() and monotonic() < until:
            QTest.qWait(5)
        assert predicate(), (case, sends, slider.value(), flow._stitcher.viewport_start, errors)

    def verify(viewport, height, count):
        assert len(sends) == count, (case, sends)
        assert flow._stitcher.viewport_start == viewport
        assert pixels(flow._stitcher.result) == pixels(page.copy(0, 216, 1242, height))

    def drag_home():
        opt = QStyleOptionSlider()
        slider.initStyleOption(opt)
        handle = slider.style().subControlRect(QStyle.CC_ScrollBar, opt, QStyle.SC_ScrollBarSlider, slider)
        QTest.mousePress(slider, Qt.LeftButton, Qt.NoModifier, handle.center())
        QTest.mouseMove(slider, QPoint(handle.center().x(), 1))
        QTest.mouseRelease(slider, Qt.LeftButton, Qt.NoModifier, QPoint(handle.center().x(), 1))
        assert slider.value() == 0

    def send(horizontal, multiplier, tag):
        sends.append((slider.value(), flow._stitcher.viewport_start))
        slider.setValue(destinations[min(len(sends), len(destinations)) - 1])
        QTimer.singleShot(0, slider, lambda: hook.injectedWheel.emit(-120))
        if case == "late" and len(sends) == 1:
            QTimer.singleShot(215, slider, lambda: slider.setValue(332))

    def display(y):
        nonlocal screen
        screen = page.copy(0, y, 1242, 648)

    data = np.random.default_rng(104).integers(4, 251, (2100, 1242, 3), dtype=np.uint8)
    data[548:772] = data[216:440]
    page = QPixmap.fromImage(QImage(data.data, 1242, len(data), data.strides[0], QImage.Format_RGB888).copy())
    for case in ("hold", "late", "cancel", "finish", "drag"):
        slider = QScrollBar(Qt.Vertical)
        slider.setRange(0, 900)
        slider.resize(20, 740)
        slider.show()
        slider.valueChanged.connect(display)
        screen = page.copy(0, 0, 1242, 648)
        shot = DesktopCapture([ScreenFrame(app.primaryScreen(), screen.rect(), screen, QPoint())])
        region = QRect(0, 216, 1242, 216)
        delivered, sends = [], []
        destinations = [8, 332, 333, 549] if case == "hold" else [8, 332, 216]
        flow = LongShotFlow(app, delivered.append)
        flow._manager = test_screen()
        flow._manager.capture_region = lambda *args: screen.copy()
        flow._manager.cursor_position = region.center
        with patch("capture.wheelhook.WheelHook.start", return_value=True), \
                patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._check_scroll_target"), \
                patch("capture.longshot._focus_scroll_target", return_value=123), \
                patch("capture.longshot._send_scroll", side_effect=send):
            flow.start_region(shot, region, region)
            flush()
            flow._bar.move(1400, 0)
            hook = flow._hook
            flow._bar.mode.click()
            wait_for(lambda: flow._stitcher.height == 224)
            verify(8, 224, 1)
            wait_for(lambda: slider.value() == 332)
            count = 1 if case == "late" else 2
            height = 224
            if case != "finish":
                wait_for(lambda: flow._recovering)
                verify(8, 224, count)
            if case == "hold":
                QTest.qWait(1350)
                verify(8, 224, 2)
                with QPainter(screen) as painter:
                    painter.fillRect(4, 30, 8, 4, QColor(T.LIGHT["background"]))
                QTest.qWait(100)
                slider.setValue(333)
                QTest.qWait(100)
                slider.setValue(332)
                flow._bar._toggle.click()
                flow._bar._toggle.click()
                QTest.qWait(1350)
                assert flow._recovering
                verify(8, 224, 2)
            if case in ("hold", "drag", "cancel"):
                drag_home()
                wait_for(lambda: not flow._recovering)
                verify(0, 224, 2)
                if case == "hold":
                    wait_for(lambda: flow._recovering)
                    QTest.qWait(1350)
                    verify(0, 224, 3)
                elif case == "drag":
                    wait_for(lambda: flow._stitcher.height == 432)
                    height = 432
                    verify(216, height, 3)
            before = len(sends)
            if case == "cancel":
                flow._bar._cancel.click()
            else:
                flow._bar._finish_button.click()
            hook.injectedWheel.emit(-120)
            QTest.qWait(80)
            flush()
            assert len(sends) == before and not flow.is_active and flow._hook is None
            assert not any(timer.isActive() for timer in (flow._auto_timer, flow._sample_timer, flow._ack_timer))
            assert len(delivered) == (0 if case == "cancel" else 1)
            if delivered:
                assert pixels(delivered[0]) == pixels(page.copy(0, 216, 1242, height))
        print("PASS: short timer", case, sends, flush=True)
        slider.close()
        slider.deleteLater()
        flow.deleteLater()
        flush()


def check_flow():
    with patch("capture.longshot.show_message", side_effect=AssertionError("unexpected modal")):
        flow, _ = setup_flow()
        flow._stitcher = ImageStitcher()
        for y in (0, 137, 274):
            assert flow._stitcher.feed(sticky_frame(y))
        flow._last_frame = sticky_frame(274)
        saved = pixels(flow._stitcher.result)
        sample(flow, sticky_frame(1800), expire=True)
        assert flow._recovering
        with patch.object(flow, "_grab", return_value=sticky_frame(137)):
            flow._sample_frame()
        assert not flow._recovering, "带固定栏回滚后必须退出恢复状态"
        assert pixels(flow._stitcher.result) == saved
        sample(flow, sticky_frame(274))
        sample(flow, sticky_frame(411))
        assert flow._stitcher.height == 811
        flow.cancel()
        flow.deleteLater()
        flush()

        flow, delivered = setup_flow()
        saved = pixels(flow._stitcher.result)
        sample(flow, frame(1800), expire=True)
        assert flow._recovering and flow._running
        assert not flow._auto_timer.isActive()
        assert "已保留当前内容" in flow._bar._status.text()
        sample(flow, frame(1800), expire=True)
        assert flow._recovering and pixels(flow._stitcher.result) == saved
        assert flow._sample_timer.isActive(), "恢复必须能观察滚动条拖动，不能只等待滚轮事件"
        QTest.mouseClick(flow._bar._toggle, Qt.LeftButton)
        assert not flow._running and flow._recovering
        QTest.mouseClick(flow._bar._toggle, Qt.LeftButton)
        assert flow._running and flow._recovering
        with patch.object(flow, "_grab", return_value=frame(137)):
            flow._sample_frame()
        assert not flow._recovering and flow._stitcher.viewport_start == 137
        assert pixels(flow._stitcher.result) == saved
        sample(flow, frame(274))
        assert pixels(flow._stitcher.result) == saved
        sample(flow, frame(411))
        assert pixels(flow._stitcher.result) == pixels(source.copy(0, 0, 160, 811))
        sample(flow, frame(1800), expire=True)
        hook = flow._hook
        QTest.mouseClick(flow._bar._finish_button, Qt.LeftButton)
        assert not delivered
        flush()
        assert len(delivered) == 1 and pixels(delivered[0]) == pixels(source.copy(0, 0, 160, 811))
        assert hook.stopped and flow._bar is None and flow._hook is None
        assert not any(t.isActive() for t in (flow._sample_timer, flow._auto_timer, flow._ack_timer))
        flow.deleteLater()
        flush()

        for outcome in ("continue", "cursor_left", "window_changed"):
            flow, _ = setup_flow(automatic=True)
            flow._enter_recovery()
            with patch("capture.longshot._send_scroll", side_effect=AssertionError("wheel during recovery")):
                flow._auto_tick()
            if outcome == "cursor_left":
                flow._manager.cursor_position = lambda: QPoint(-100, -100)
            error = OSError("changed") if outcome == "window_changed" else None
            with patch("capture.longshot._check_scroll_target", side_effect=error):
                assert flow._recover_frame(frame(137))
            assert flow._auto_timer.isActive() == (outcome == "continue")
            assert flow._running == (outcome == "continue")
            assert flow._stitcher.height == 674
            hook = flow._hook
            flow.cancel()
            assert hook.stopped and not flow.is_active
            flow.deleteLater()
            flush()

        flow, _ = setup_flow()
        sample(flow, flow._last_frame, expire=True)
        assert not flow._recovering, "不变帧不应进入恢复"
        sample(flow, frame(1800))
        assert not flow._recovering and flow._saw_change
        flow._sample_deadline = -1
        with patch.object(flow, "_grab", return_value=flow._last_frame):
            flow._sample_frame()
        assert not flow._recovering and not flow._saw_change, "瞬态回到确认视口仍误报失配"
        saved = pixels(flow._stitcher.result)
        flow._scroll_target = 123
        with patch("capture.longshot.QApplication.platformName", return_value="windows"), \
                patch("capture.longshot._IS_WIN", True), \
                patch("capture.longshot._check_capture_target", side_effect=OSError("window changed")), \
                patch.object(flow, "_grab", side_effect=AssertionError("captured changed target")):
            flow._sample_frame()
        assert not flow._running and pixels(flow._stitcher.result) == saved
        flow._running = True
        flow._enter_recovery()
        flow._screens_changed()
        assert flow._layout_changed and not flow._running and not flow._bar._toggle.isEnabled()
        hook = flow._hook
        flow._bar.close()
        assert hook.stopped and not flow.is_active
        flow.deleteLater()
        flush()
    print("PASS: loss/rollback/resume; automatic resume guards; pause/finish/cancel; layout change; no modal")


def check_geometry(bar, narrow=False):
    assert not bar.findChildren(QComboBox)
    buttons = sorted(bar.findChildren(QPushButton), key=lambda b: (b.y(), b.x()))
    assert len(buttons) == 5
    assert [b.text() for b in buttons if b.property("class") == "primary"] == ["完成"]
    assert len({b.geometry().center().y() for b in buttons}) == (2 if narrow else 1)
    assert bar.direction.width() == 32 and "向" in bar.direction.toolTip()
    for i, button in enumerate(buttons):
        assert button.isVisible() and button.height() == 32
        assert button.iconSize().width() == 16 and not button.icon().isNull()
        assert bar.rect().contains(button.geometry())
        assert not any(button.geometry().intersects(b.geometry()) for b in buttons[:i])
        if button.text():
            assert button.width() == 2 * 14 + 16 + 6 + button.fontMetrics().horizontalAdvance(button.text())
        key = {"暂停": "Space", "继续": "Space", "取消": "Esc", "完成": "Enter"}.get(button.text())
        if key:
            assert key in button.toolTip() and button.text() in button.toolTip()
    if bar._size.isVisible():
        assert bar._size.fontMetrics().horizontalAdvance(bar._size.text()) <= bar._size.width()
    assert not bar._status.wordWrap()
    assert bar._status.fontMetrics().horizontalAdvance(bar._status.text()) <= bar._status.width()


def start_flow():
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    flow._manager = test_screen()
    with patch("capture.wheelhook.WheelHook.start", return_value=True):
        flow.start_region(SimpleNamespace(crop=lambda *args: frame(0), _parts=lambda *args: []), QRect(0, 0, 160, 400))
    flush()
    assert flow._running and not flow._horizontal and not flow._bar.mode.isChecked()
    return flow, delivered


def check_switches():
    flow, delivered = start_flow()
    bar = flow._bar
    check_geometry(bar)
    assert bar.mode.text() == "自动滚动" and bar._toggle.text() == "暂停"
    assert "29000" not in bar._status.text()
    QTest.mouseClick(bar.direction, Qt.LeftButton)
    assert flow._horizontal and flow._stitcher.height == 160
    QTest.mouseClick(bar.direction, Qt.LeftButton)
    assert not flow._horizontal and flow._stitcher.height == 400
    flow._on_wheel(-120)
    assert flow._sample_timer.isActive()
    with patch.object(flow, "_grab", return_value=frame(137)):
        flow._sample_frame()
    assert flow._stitcher.height == 537 and not bar.direction.isEnabled()
    with patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._focus_scroll_target", return_value=123):
        QTest.mouseClick(bar.mode, Qt.LeftButton)
    assert bar.mode.text() == "手动滚动" and flow._auto_timer.isActive()
    assert flow._stitcher.height == 537
    QTest.mouseClick(bar.mode, Qt.LeftButton)
    assert flow._running and not flow._auto_timer.isActive() and not flow._ack_timer.isActive()
    sample(flow, frame(90), delta=120)
    assert flow._stitcher.height == 490
    bar._finish_button.setFocus()
    QTest.keyClick(bar._finish_button, Qt.Key_Space)
    assert not flow._running and bar._toggle.text() == "继续" and not delivered
    check_geometry(bar)
    QTest.keyClick(bar.mode, Qt.Key_Space)
    assert flow._running and bar._toggle.text() == "暂停" and not bar.mode.isChecked()
    with patch("capture.longshot.MAX_STITCH_LENGTH", 500), \
            patch("capture.longshot.show_message", side_effect=AssertionError("unexpected modal")):
        sample(flow, frame(137))
        assert flow._stitcher.height == 500 and not flow._running
        assert not any(button.isEnabled() for button in (bar._toggle, bar.mode, bar.direction))
        assert "500" in bar._status.text() and bar._finish_button.isEnabled()
        QTest.keyClick(bar._finish_button, Qt.Key_Space)
        assert not flow._running
        QTest.keyClick(bar._finish_button, Qt.Key_Enter)
        flush()
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(source.copy(0, 0, 160, 500))
    flow.deleteLater()
    flush()
    print("PASS: default manual, direction, mode, reverse, Space, limit and Enter delivery")


def check_pending_scroll():
    flow, delivered = start_flow()
    flow._scroll_target = 123
    flow._on_wheel(-120)
    with patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._focus_scroll_target", return_value=123):
        QTest.mouseClick(flow._bar.mode, Qt.LeftButton)
    assert flow._sample_timer.isActive()
    with patch.object(flow, "_grab", return_value=frame(137)):
        flow._sample_frame()
        flow._sample_frame()
    assert flow._auto_timer.isActive() and flow._stitcher.height == 537
    QTest.keyClick(flow._bar.mode, Qt.Key_Return)
    flush()
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(source.copy(0, 0, 160, 537))
    flow.deleteLater()
    flush()
    print("PASS: switching to automatic during first manual sample preserves the first frame")


def check_interrupted_scroll():
    for case in ("pause-auto", "auto-pause-resume", "auto-manual-auto", "partial", "lost"):
        flow, delivered = start_flow()
        bar = flow._bar
        viewport = frame(1800 if case == "lost" else 137)
        with patch("capture.longshot.QCursor.setPos"), \
                patch("capture.longshot._focus_scroll_target", return_value=123), \
                patch.object(flow, "_grab", return_value=viewport):
            flow._hook.wheel.emit(-60 if case == "partial" else -120)
            flush()
            assert flow._sample_timer.isActive() == (case != "partial")
            if case in ("pause-auto", "lost"):
                QTest.keyClick(bar.mode, Qt.Key_Space)
                assert not flow._running and not flow._sample_timer.isActive()
            QTest.mouseClick(bar.mode, Qt.LeftButton)
            if case == "auto-pause-resume":
                QTest.keyClick(bar.mode, Qt.Key_Space)
                QTest.keyClick(bar.mode, Qt.Key_Space)
            elif case == "auto-manual-auto":
                QTest.mouseClick(bar.mode, Qt.LeftButton)
                QTest.mouseClick(bar.mode, Qt.LeftButton)
            # 走实际排队信号和定时采样，不能用直接调用拼接器代替暂停恢复。
            QTest.qWait(180)
            assert flow._recovering == (case == "lost"), case
            assert flow._auto_timer.isActive() == (case != "lost"), case
            QTest.keyClick(bar.mode, Qt.Key_Return)
            flush()
        expected = frame(0) if case == "lost" else source.copy(0, 0, 160, 537)
        assert len(delivered) == 1, case
        assert pixels(delivered[0]) == pixels(expected), (case, delivered[0].height())
        assert not flow.is_active and flow._hook is None
        assert not any(t.isActive() for t in (flow._sample_timer, flow._auto_timer, flow._ack_timer))
        flow.deleteLater()
        flush()
    print("PASS: pause, repeated mode switches and partial wheel preserve the first frame; loss recovers")


def check_settled_geometry():
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for width, height, selection_width in ((683, 384, 343), (683, 384, 401),
                                                (300, 320, 300), (240, 640, 240)):
            screen = QRect(0, 0, width, height)
            region = QRect(0, 90, selection_width, height - 90)
            flow = LongShotFlow(app, lambda pm: None)
            flow._manager = test_screen()
            flow._manager.screen_at = lambda point: SimpleNamespace(availableGeometry=lambda: screen)
            with patch("capture.wheelhook.WheelHook.start", return_value=True):
                flow.start_region(SimpleNamespace(crop=lambda *args: frame(0), _parts=lambda *args: []), region)
            QTest.qWait(350)
            bar = flow._bar
            for button in bar.findChildren(QPushButton):
                rect = QRect(button.mapToGlobal(QPoint()), button.size())
                assert button.isEnabled() and screen.contains(rect), (mode, screen, button.text(), rect)
                assert bar.childAt(bar.mapFromGlobal(rect.center())) is button
            assert screen.contains(bar.geometry()), (screen, bar.geometry())
            check_geometry(bar, narrow=True)
            assert not bar._preview.geometry().intersects(bar._status.geometry())
            flow._enter_recovery()
            flow._sample_timer.stop()
            flush()
            check_geometry(bar, narrow=True)
            assert "待对齐" in bar._status.text() and "已保留" in bar._status.text() and "往回慢滚" in bar._status.text()
            assert "滚动条" in bar._status.toolTip()
            flow._screens_changed()
            assert not bar._status.toolTip()
            flush()
            assert screen.contains(bar.geometry())
            check_geometry(bar, narrow=True)
            QTest.mouseClick(bar._cancel, Qt.LeftButton)
            assert not flow.is_active
            flow.deleteLater()
            flush()
    print("PASS: settled narrow cards and all button hit areas fit the available desktop")


def check_recovery_controls():
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for horizontal in (False, True):
            for width in (240, 300, 640):
                flow, delivered = start_flow()
                bar = flow._bar
                if horizontal:
                    bar.direction.click()
                bar.place_near(QRect(8, 10, width - 16, 400), QRect(0, 0, width, 640))
                flow._enter_recovery()
                for automatic in (False, True):
                    if automatic:
                        bar.mode.click()
                    flush()
                    check_geometry(bar, narrow=width < bar._wide_width)
                    assert flow._running and flow._sample_timer.isActive() and not flow._auto_timer.isActive()
                    assert bar._toggle.text() == "暂停" and bar._toggle.isEnabled()
                    assert "待对齐" in bar._status.text() and "往回慢滚" in bar._status.text()
                    hint = bar._status.toolTip()
                    assert "已保留" in hint and "滚动条" in hint and "小步滚动" in hint and "扩大选区" in hint
                    assert ("自动续滚" in bar._status.text()) == automatic
                    assert ("自动续滚" in hint) == automatic
                    assert bar.grab().save(str(out / f"recover-{mode}-{horizontal}-{bar.width()}-{automatic}.png"))
                    QTest.mouseClick(bar._toggle, Qt.LeftButton)
                    assert not flow._running and not flow._sample_timer.isActive()
                    assert bar._status.text() == "已暂停" and bar._toggle.text() == "继续"
                    assert not bar._status.toolTip()
                    QTest.keyClick(bar, Qt.Key_Space)
                    assert flow._recovering and flow._sample_timer.isActive() and "待对齐" in bar._status.text()
                bar._finish_button.click()
                flush()
                assert len(delivered) == 1 and pixels(delivered[0]) == pixels(frame(0))
                flow.deleteLater()
                flush()
    print("PASS: waiting, real pause and automatic recovery on both axes in light and dark")


def check_limit_controls():
    page = texture(128, MAX_STITCH_LENGTH)
    capture = SimpleNamespace(crop=lambda *args: page, _parts=lambda *args: [])
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for width in (640, 300, 240):
            available = QRect(0, 0, width, 640)
            delivered = []
            flow = LongShotFlow(app, delivered.append)
            flow._manager = test_screen()
            flow._manager.screen_at = lambda point: SimpleNamespace(availableGeometry=lambda: available)
            with patch("capture.wheelhook.WheelHook.start", return_value=True):
                flow.start_region(capture, QRect(8, 10, width - 16, 400))
            flush()
            bar = flow._bar
            assert bar.grab().save(str(out / f"limit-{mode}-{bar.width()}.png"))
            assert available.contains(bar.geometry())
            check_geometry(bar, narrow=width < bar._wide_width)
            assert bar._status.text() == f"已达 {MAX_STITCH_LENGTH} px 上限，请完成"
            assert not any(button.isEnabled() for button in (bar._toggle, bar.mode, bar.direction))
            assert bar._toggle.text() == "已停" and "Space" not in bar._toggle.toolTip()
            assert bar._cancel.isEnabled() and bar._finish_button.isEnabled()
            assert bar._size.text() == bar._preview.toolTip() == f"128 × {MAX_STITCH_LENGTH} px"
            QTest.keyClick(bar, Qt.Key_Space)
            assert not flow._running
            QTest.mouseClick(bar._finish_button, Qt.LeftButton)
            flush()
            assert len(delivered) == 1 and pixels(delivered[0]) == pixels(page)
            flow.deleteLater()
            flush()
    print("PASS: limit status and delivery in narrow and wide light/dark controls")


def check_interrupted_start():
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    flow._manager = test_screen()
    capture = SimpleNamespace(crop=lambda *args: frame(0), _parts=lambda *args: [])
    with patch("capture.wheelhook.WheelHook.start", return_value=True):
        flow.start_region(capture, QRect(0, 0, 160, 400))
        flow.cancel()
        flow.start_region(capture, QRect(0, 0, 160, 400))
        flow._screens_changed()
        flush()
    assert not flow._running and not flow._bar.mode.isEnabled()
    QTest.keyClick(flow._bar._finish_button, Qt.Key_Return)
    flush()
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(frame(0))
    flow.deleteLater()
    flush()
    print("PASS: immediate cancel and display change before the first event loop")


def render():
    from longshot_matching_smoke import make_page

    for mode in ("light", "dark"):
        apply_theme(app, mode)
        flow, _ = start_flow()
        bar = flow._bar
        page = make_page(900)
        bar.set_preview(page, page)
        check_geometry(bar)
        assert bar.grab().save(str(out / f"manual-{mode}.png"))
        with patch("capture.longshot.QCursor.setPos"), patch("capture.longshot._focus_scroll_target", return_value=123):
            QTest.mouseClick(bar.mode, Qt.LeftButton)
        assert flow._preparing_base
        with patch.object(flow, "_grab", return_value=frame(0)):
            flow._sample_frame()
            flow._sample_frame()
        assert flow._auto_timer.isActive() and not flow._preparing_base
        bar.set_preview(make_page(1750), page)
        check_geometry(bar)
        assert bar.grab().save(str(out / f"automatic-{mode}.png"))
        QTest.mouseClick(bar.mode, Qt.LeftButton)
        bar.direction.setEnabled(False)
        flow._enter_recovery()
        flow._sample_timer.stop()
        flush()
        check_geometry(bar)
        assert bar.grab().save(str(out / f"recovery-{mode}.png"))
        flow._toggle_capture()
        flush()
        check_geometry(bar)
        assert bar.grab().save(str(out / f"paused-{mode}.png"))
        flow.cancel()
        flow.deleteLater()
        flush()
    print(f"PASS: light/dark controls rendered to {out}")


def check_controls():
    for state in ("ready", "running", "paused", "recovering"):
        flow, _ = start_flow() if state == "ready" else setup_flow()
        closed = []
        flow.closed.connect(lambda: closed.append(True))
        if state == "paused":
            flow._pause("测试暂停")
        elif state == "recovering":
            flow._enter_recovery()
        flow._bar.show()
        flush()
        check_geometry(flow._bar)
        primary = flow._bar._finish_button
        assert primary.isEnabled() and primary.text() == "完成"
        cancel = next(b for b in flow._bar.findChildren(QPushButton) if b.text() == "取消")
        assert cancel.y() == primary.y() and cancel.x() < primary.x()
        control = flow._bar._toggle if state in ("running", "recovering") else flow._bar.mode
        control.setFocus()
        hook = flow._hook
        QTest.keyClick(control, Qt.Key_Escape)
        assert not flow.is_active and closed == [True], state
        assert not hook.isRunning() if state == "ready" else hook.stopped
        assert not any(timer.isActive() for timer in (flow._sample_timer, flow._auto_timer, flow._ack_timer))
        flow.cancel()
        assert closed == [True], "结束信号只能通知一次"
        flow.deleteLater()
        flush()

    flow, delivered = start_flow()
    QTest.keyClick(flow._bar.mode, Qt.Key_Return)
    flush()
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(frame(0))
    flow.deleteLater()
    flush()

    bar = LongShotBar()
    bar.show()
    flush()
    available = QRect(0, 0, 1920, 1080)
    for region in (QRect(400, 200, 800, 600), QRect(1400, 120, 500, 840),
                   QRect(0, 450, 1900, 600), QRect(0, 0, 1900, 500)):
        bar.place_near(region, available)
        assert available.contains(bar.geometry()) and not bar.geometry().intersects(region), region
    strip = QRect(0, 0, 1580, 1000)
    bar.place_near(strip, available)
    flush()
    assert not bar.geometry().intersects(strip)
    check_geometry(bar, narrow=True)
    bar.place_near(available, available)
    assert available.contains(bar.geometry()), "全屏区域也要保持控制条可操作"
    narrow = QRect(0, 0, 300, 640)
    bar.place_near(narrow, narrow)
    wide = texture(800, 200)
    bar.set_preview(wide, wide, horizontal=True)
    flush()
    assert narrow.contains(bar.geometry())
    check_geometry(bar, narrow=True)
    assert bar._preview.pixmap().deviceIndependentSize().width() <= bar._preview.width() + 0.5 < 320
    bar.close()
    flush()

    flow, _ = setup_flow(automatic=True)
    flow._scroll_target = 123
    flow._bar.show()
    flush()
    flow._manager.cursor_position = lambda: flow._bar.geometry().center()
    with patch("capture.longshot._send_scroll", side_effect=AssertionError("scroll over controls")):
        flow._auto_tick()
    assert not flow._running and "已暂停" in flow._bar._status.text()
    assert flow._scroll_target == 123 and flow._bar._toggle.text() == "继续"
    with patch("capture.longshot.QCursor.setPos"), \
            patch("capture.longshot._focus_scroll_target", return_value=123) as focus:
        flow._toggle_capture()
    assert focus.call_args.args[1] == 123 and flow._running and flow._auto_timer.isActive()
    flow.cancel()
    flow.deleteLater()
    flush()
    print("PASS: one primary per stage, narrow preview, Esc at all control states, no dropdowns, placement and resume")


check_recovery_controls()
check_sample_target()
check_auto_grab_interruption()
check_short_timer()
check_short_region()
check_pixels()
check_sticky_recovery()
check_flow()
check_switches()
check_pending_scroll()
check_interrupted_scroll()
check_interrupted_start()
check_controls()
check_settled_geometry()
check_limit_controls()
render()
