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
from PySide6.QtWidgets import QAbstractButton, QApplication, QComboBox
from capture.longshot import LongShotBar, LongShotFlow, MAX_STITCH_LENGTH
from capture.longshot_engine import EngineSnapshot, EngineState, TrackStatus
from capture.longshot_platform import pixmap_bgra, verify_scroll_target
from capture import DesktopCapture, ScreenFrame
from tests.longshot_support import Desktop, Replay, drain, image_of, observe, wait
from contextlib import contextmanager
from styles import apply_theme, tokens as T
from ui import AppButton, AppSegmented, tinted_icon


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
                stitch = Replay(horizontal)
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
    stitch = Replay()
    for y in [*range(0, MAX_STITCH_LENGTH-900, 350), MAX_STITCH_LENGTH-900, MAX_STITCH_LENGTH-500]:
        assert stitch.feed(tall.copy(0, y, 64, 700))
    assert stitch.height == MAX_STITCH_LENGTH
    assert pixels(stitch.result) == pixels(tall.copy(0, 0, 64, MAX_STITCH_LENGTH))
    print("PASS: 30 pixel/DPR/axis cases; recovery preserves history; normal reverse; length cap")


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
            stitch = Replay(horizontal)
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


def start_flow(pm=None, region=None, available=QRect(0, 0, 1920, 1080), masks=False):
    pm = pm or frame(0)
    region = region or pm.rect()
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    flow._manager = Desktop(region)
    flow._manager.screen_at = lambda _: SimpleNamespace(availableGeometry=lambda: available)
    if masks:
        flow._manager.screens = [app.primaryScreen()]
    flow._manager.capture_region = lambda r, area: pm.copy(area)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), pm.rect(), pm, QPoint())])
    flow.start_region(shot, region, region)
    flow.engine._timer.stop()
    drain(flow.engine)
    flush()
    return flow, delivered


@contextmanager
def scroll_platform():
    with patch('capture.longshot_engine.QCursor.setPos'), \
            patch('capture.longshot_platform._scroll_window', return_value=(None, 123)), \
            patch('capture.longshot_platform.focus_scroll_target', return_value=123) as focus, \
            patch('capture.longshot_platform.verify_scroll_target') as verify, \
            patch('capture.longshot_platform.send_scroll_step') as send:
        yield focus, verify, send


def saved(e):
    return pixels(image_of(e._worker.sequence.canvas))


def sample(e, pm, delta=-120):
    e._wheel(delta)
    observe(e, pixmap_bgra(pm))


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
        flow._manager = Desktop(region)
        flow._manager.capture_region = capture_region
        flow.start_region(shot, region, physical)
        e = flow.engine
        if horizontal:
            flow._bar.direction.click()
        # 此处由 tick 逐帧推进。切回手动会重启定时器，不能在 drain 中插入额外帧。
        e._timer.timeout.disconnect(e._on_timer)
        e._timer.stop()
        drain(e)
        flow._bar.move(100, 100)

        def tick():
            e.capture_tick()
            drain(e)

        def check(viewport, length):
            assert e.snapshot.viewport_range[0] == viewport, (bars, fixed, offset, e.snapshot)
            assert saved(e) == pixels(page.copy(0, 216, width, length).transformed(orientation))
            assert image_of(e._worker.sequence.canvas).devicePixelRatio() == dpr

        if automatic:
            flow._bar.mode.click()
            drain(e)
            e._timer.stop()
            tick()
            assert e.snapshot.automatic
        for step in positions:
            if e.snapshot.automatic:
                assert e._step and not e._step.received
                e.receipt(round((120 if horizontal else -120)*e._step.notches))
            elif horizontal:
                e._horizontal_wheel(60)
            else:
                e._wheel(-60)
            for offset in step:
                tick()
                if automatic and offset != step[-1]:
                    tick()
                    assert e._step.received, '单帧相同不能结束惯性滚动'
            if gap and offset in (324, 600):
                history = height + (8 if bars == 'tail' else 0)
                check(history-height, history)
                assert e.snapshot.track != TrackStatus.LOCKED
                if e.snapshot.automatic:
                    # 此处模拟用户接手滚轮；回执补偿另在慢帧回归验证。
                    e._user_scroll(60)
                assert not e.snapshot.automatic
                if finish_on_gap:
                    break
                offset = 0 if bars == 'tail' else 162
                tick()
                if fixed == 168:
                    assert e.snapshot.track != TrackStatus.LOCKED
                    check(0, history)
                    offset = 81
                    tick()
                assert e.snapshot.track == TrackStatus.LOCKED and not e.snapshot.automatic
                check(offset, max(history, height+offset))
                for offset in ((162, 243, 324) if fixed == 168 else (216 if bars == 'tail' else 324,)):
                    tick()
                    check(offset, height+offset)
            elif automatic:
                tick()
                e._step.last_move -= .11
                tick()
                assert e.snapshot.automatic and not e._step.received
            assert e.snapshot.track == TrackStatus.LOCKED
            history = height + offset
            check(offset, history)
        assert len(grabs) > 1 and all(rect == screen for rect in grabs[1:])
        e.finish()
        wait(lambda: delivered)
        expected = page.copy(0, 216, width, history).transformed(orientation)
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
    for horizontal in (False, True):
        rotate = QTransform().rotate(-90) if horizontal else QTransform()
        page = texture(64, 960)
        first = page.copy(0, 0, 64, 648).transformed(rotate)
        area = QRect(216, 0, 216, 64) if horizontal else QRect(0, 216, 64, 216)
        for automatic in (False, True):
            for target in ('other', 'same', 'controls', 'covered', 'resume'):
                flow, delivered = start_flow(first, area)
                e = flow.engine
                e.set_direction(horizontal)
                flow._bar.move(1000, 0)
                if automatic:
                    e.set_mode(True)
                drain(e)
                e._timer.stop()
                if target == 'controls':
                    flow._bar.move(area.center())
                    e.manager.logical_to_physical = lambda point, screen: point
                e._target = active = owner = 101
                controls = int(flow._bar.winId())
                old = e._worker.sequence.anchor
                user = Mock()
                user.GetForegroundWindow.side_effect = lambda: active

                def window(probe):
                    if probe.pixel is not None:
                        assert area.contains(probe.pixel) and not flow._bar.geometry().contains(probe.pixel)
                    return user, owner

                def grab():
                    nonlocal active, owner
                    if target in ('other', 'covered'):
                        owner = 202
                        active = 202 if target == 'other' else controls
                    elif target == 'controls':
                        active = controls
                    return pixmap_bgra(page.copy(0, 96, 64, 648).transformed(rotate))

                with patch('capture.longshot.exclude_window_from_capture', return_value=True), \
                        patch('capture.longshot_platform.native_windows', return_value=True), \
                        patch('capture.longshot_platform._scroll_window', side_effect=window), \
                        patch.object(e._grabber, 'grab_bgra', side_effect=grab) as capture, \
                        patch.object(flow._bar, 'set_preview_image', wraps=flow._bar.set_preview_image) as preview:
                    if target in ('controls', 'resume') and automatic:
                        e.set_mode(False)
                        e._timer.stop()
                    if target == 'resume':
                        observe(e, pixmap_bgra(page.copy(0, 300, 64, 648).transformed(rotate)))
                        active = owner = 202
                        e.capture_tick()
                        assert e.snapshot.state == EngineState.PAUSED and e.snapshot.track != TrackStatus.LOCKED
                        active = controls
                        toggle = flow._bar._toggle
                        e.manager.cursor_position = lambda: toggle.mapToGlobal(toggle.rect().center())
                        for owner in (202, None):
                            QTest.mouseClick(toggle, Qt.LeftButton)
                            e.capture_tick()
                            assert e.snapshot.state == EngineState.PAUSED and '窗口已变化' in e.snapshot.status_text
                            assert e.snapshot.size_px[int(not horizontal)] == 216 and e._worker.sequence.anchor is old
                            capture.assert_not_called()
                            preview.assert_not_called()
                        owner = 101
                        QTest.mouseClick(toggle, Qt.LeftButton)
                    e.capture_tick()
                    drain(e)
                    user.GetCursorPos.assert_not_called()
                    if target in ('other', 'covered'):
                        assert e.snapshot.state == EngineState.PAUSED and '窗口已变化' in e.snapshot.status_text
                        assert e._worker.sequence.anchor is old and not e._worker.queue
                        preview.assert_not_called()
                    else:
                        assert e.snapshot.state == EngineState.CAPTURING
                        assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.viewport_range[0] == 96
                        preview.assert_called_once()
                e.finish()
                wait(lambda: delivered)
                expected = page.copy(0, 216, 64, 216 if target in ('other', 'covered') else 312)
                assert len(delivered) == 1 and pixels(delivered[0]) == pixels(expected.transformed(rotate))
                flow.deleteLater()
                flush()
    print('PASS: foreground, controls, covered selection, resume and post-grab change')


def check_auto_grab_interruption():
    for horizontal in (False, True):
        initial = texture(64, 648)
        if horizontal:
            initial = initial.transformed(QTransform().rotate(-90))
        area = QRect(216, 0, 216, 64) if horizontal else QRect(0, 216, 64, 216)
        for case in ('cursor', 'controls', 'target', 'layout', 'pause', 'finish', 'cancel', 'manual'):
            flow, delivered = start_flow(initial, area)
            e = flow.engine
            with scroll_platform() as (_, verify, send):
                def grab():
                    if case == 'cursor':
                        e.manager.cursor_position = lambda: QPoint(-1, -1)
                    elif case == 'controls':
                        flow._bar.move(area.center())
                    elif case == 'target':
                        verify.side_effect = OSError('窗口已变化')
                    elif case == 'layout':
                        flow._screens_changed()
                    elif case == 'pause':
                        flow._bar._toggle.click()
                    elif case == 'finish':
                        flow._bar._finish_button.click()
                    elif case == 'cancel':
                        flow._bar._cancel.click()
                    else:
                        flow._bar.manual.click()
                    return pixmap_bgra(initial)

                e.set_direction(horizontal)
                flow._bar.move(1000, 0)
                flow._bar.mode.click()
                drain(e)
                assert e._timer.isActive()
                hook = e._hook
                with patch.object(e._grabber, 'grab_bgra', side_effect=grab) as captured:
                    e.capture_tick()
                captured.assert_called_once()
                assert not send.called and not e._step, (case, horizontal)
                assert (e.snapshot.state == EngineState.CAPTURING) == (case == 'manual')
                if case not in ('finish', 'cancel'):
                    flow._bar._finish_button.click()
                hook.injectedWheel.emit(120 if horizontal else -120)
                wait(lambda: not flow.is_active)
                e.capture_tick()
                send.assert_not_called()
                assert len(delivered) == int(case != 'cancel')
                if delivered:
                    assert pixels(delivered[0]) == pixels(initial.copy(area))
                assert e._worker is None and not e._seeds
                flow.deleteLater()
                flush()
    print('PASS: capture interruption before injection on both axes, no send or late callbacks')


def check_short_timer():
    from time import monotonic
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QScrollBar, QStyle, QStyleOptionSlider
    from capture import DesktopCapture, ScreenFrame

    def wait_for(predicate):
        until = monotonic() + 5
        while not predicate() and monotonic() < until:
            QTest.qWait(5)
        assert predicate(), (case, sends, slider.value(), e.snapshot.viewport_range[0], errors)

    def verify(viewport, height, count):
        assert len(sends) == count, (case, sends)
        assert e.snapshot.viewport_range[0] == viewport
        wait(lambda: e._worker.sequence.canvas.viewport_start == viewport)
        assert saved(e) == pixels(page.copy(0, 216, 1242, height))

    def drag_home():
        opt = QStyleOptionSlider()
        slider.initStyleOption(opt)
        handle = slider.style().subControlRect(QStyle.CC_ScrollBar, opt, QStyle.SC_ScrollBarSlider, slider)
        QTest.mousePress(slider, Qt.LeftButton, Qt.NoModifier, handle.center())
        QTest.mouseMove(slider, QPoint(handle.center().x(), 1))
        QTest.mouseRelease(slider, Qt.LeftButton, Qt.NoModifier, QPoint(handle.center().x(), 1))
        assert slider.value() == 0

    def send(horizontal, multiplier, tag):
        sends.append((slider.value(), e.snapshot.viewport_range[0]))
        slider.setValue(destinations[min(len(sends), len(destinations)) - 1])
        QTimer.singleShot(0, slider, lambda: e.receipt(round(-120*multiplier)))
        if case == "late" and len(sends) == 1:
            QTimer.singleShot(80, slider, lambda: slider.setValue(332))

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
        flow._manager = Desktop(region)
        flow._manager.capture_region = lambda *args: screen.copy()
        with scroll_platform() as (_, _, inject):
            inject.side_effect = send
            flow.start_region(shot, region, region)
            flow._bar.move(1400, 0)
            e = flow.engine
            flow._bar.mode.click()
            wait_for(lambda: e.snapshot.size_px[1] == 224)
            verify(8, 224, 1)
            wait_for(lambda: slider.value() == 332)
            count = 1 if case == "late" else 2
            height = 224
            if case != "finish":
                wait_for(lambda: (e.snapshot.track != TrackStatus.LOCKED))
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
                assert (e.snapshot.track != TrackStatus.LOCKED)
                verify(8, 224, 2)
            if case in ("hold", "drag", "cancel"):
                drag_home()
                wait_for(lambda: not (e.snapshot.track != TrackStatus.LOCKED))
                verify(0, 224, 2)
                assert not e.snapshot.automatic
                if case != "cancel":
                    flow._bar.mode.click()
                if case == "hold":
                    wait_for(lambda: (e.snapshot.track != TrackStatus.LOCKED))
                    QTest.qWait(1350)
                    verify(0, 224, 3)
                elif case == "drag":
                    wait_for(lambda: e.snapshot.size_px[1] == 432)
                    height = 432
                    verify(216, height, 3)
            before = len(sends)
            if case == "cancel":
                flow._bar._cancel.click()
            else:
                flow._bar._finish_button.click()
            e.receipt(-120)
            wait(lambda: not flow.is_active)
            flush()
            assert len(sends) == before and not flow.is_active and flow.engine._hook is None
            assert not e._timer.isActive()
            assert len(delivered) == (0 if case == "cancel" else 1)
            if delivered:
                assert pixels(delivered[0]) == pixels(page.copy(0, 216, 1242, height))
        print("PASS: short timer", case, sends, flush=True)
        slider.close()
        slider.deleteLater()
        flow.deleteLater()
        flush()


def check_flow():
    for make in (sticky_frame, frame):
        flow, delivered = start_flow(make(0))
        e = flow.engine
        for y in (137, 274, 274):
            sample(e, make(y))
        assert e.snapshot.track == TrackStatus.LOCKED
        original = saved(e)
        sample(e, make(1800))
        assert e.snapshot.track != TrackStatus.LOCKED and not e.snapshot.automatic
        assert '已保留' in flow._bar._status.toolTip() and saved(e) == original
        flow._bar._toggle.click()
        assert e.snapshot.state == EngineState.PAUSED and not e._timer.isActive()
        flow._bar._toggle.click()
        assert e._timer.isActive() and e.snapshot.track != TrackStatus.LOCKED
        e._timer.stop()
        for y in (137, 274):
            sample(e, make(y))
            assert e.snapshot.track == TrackStatus.LOCKED and e.snapshot.viewport_range[0] == y
            assert saved(e) == original
        sample(e, make(411))
        assert e.snapshot.size_px == (160, 811)
        original = saved(e)
        if make is frame:
            assert original == pixels(source.copy(0, 0, 160, 811))
        for y in (1800, 411, 1800):
            sample(e, make(y))
            assert (e.snapshot.track == TrackStatus.LOCKED) == (y == 411)
            assert saved(e) == original
        flow._bar._finish_button.click()
        assert not delivered
        wait(lambda: delivered)
        assert len(delivered) == 1 and pixels(delivered[0]) == original
        assert not flow.is_active and not e._timer.isActive() and e._hook is None
        flow.deleteLater()
        flush()
    print('PASS: loss/rollback/resume, transient loss and final delivery')


def check_geometry(bar):
    assert not bar.findChildren(QComboBox)
    buttons = [b for b in bar.findChildren(QAbstractButton) if b is not bar.undo]
    assert not bar.undo.isVisible()
    assert len(buttons) == 7
    assert all(isinstance(b, AppButton) for b in buttons)
    assert [b.text() for b in buttons if b.kind == "primary"] == ["完成"]
    assert bar._toggle.property("class") == bar.overview.property("class") == "outline"
    assert isinstance(bar.mode.parentWidget(), AppSegmented)
    assert bar.manual.parentWidget() is bar.mode.parentWidget()
    assert bar.manual.size() == bar.manual.sizeHint() == bar.mode.size()
    assert bar.direction.width() == 32 and bar.direction.kind == bar._cancel.kind == "icon"
    overflow = False
    if bar._image is not None:
        w, h = bar._snapshot.size_px
        preview = bar._preview
        overflow = not bar._snapshot.horizontal and 0 < preview.height() < round(preview.width()*h/w)
    assert bar.overview.isVisible() == overflow
    if not overflow:
        buttons.remove(bar.overview)
    rects = [QRect(b.mapTo(bar, QPoint()), b.size()) for b in buttons]
    assert len({rect.center().y() for rect in rects}) == (3 if overflow else 2)
    assert bar._cancel.width() == 32 and bar.direction.text() in ("纵向", "横向") and "向" in bar.direction.toolTip()
    for i, button in enumerate(buttons):
        assert button.isVisible() and button.height() == 32
        if button in (bar.manual, bar.mode):
            assert button.text() in ("手动", "自动")
        else:
            assert T.GEMINI_METRICS["iconSize"] == 16 and button._symbol
            assert not tinted_icon(button._symbol, T.LIGHT["foreground"]).isNull()
        assert bar.rect().contains(rects[i])
        assert not any(rects[i].intersects(rect) for rect in rects[:i])
        assert button.width() >= button.sizeHint().width()
        if button.kind != "icon" and button._symbol:
            assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 2 * 14 + 16 + 6
    assert "取消 (Esc)" == bar._cancel.toolTip()
    for button in buttons:
        key = {"暂停": "Space", "继续": "Space", "取消": "Esc", "完成": "Enter"}.get(button.text())
        if key:
            assert key in button.toolTip() and button.text() in button.toolTip()
    if not overflow and bar._toggle.text() != '已停':
        assert abs(bar._status.geometry().center().y() - bar._size.geometry().center().y()) <= 1
        assert bar._status.geometry().right() < bar._size.x()
    if bar._size.isVisible():
        assert bar._size.fontMetrics().horizontalAdvance(bar._size.text()) <= bar._size.width()
    assert not bar._status.wordWrap()
    assert bar._status.fontMetrics().horizontalAdvance(bar._status.text()) <= bar._status.width()


def check_switches():
    flow, delivered = start_flow()
    bar = flow._bar
    check_geometry(bar)
    assert bar.mode.text() == "自动" and bar.manual.isChecked() and not bar.mode.isChecked() and bar._toggle.text() == "暂停"
    assert bar._toggle._symbol == "pause" and bar.direction._symbol == "arrow-down"
    assert "29000" not in bar._status.text()
    QTest.mouseClick(bar.direction, Qt.LeftButton)
    e = flow.engine
    assert e.snapshot.horizontal and e._span == 160 and bar.direction._symbol == "arrow-right"
    bar.direction.click()
    assert not e.snapshot.horizontal and e._span == 400
    e._timer.stop()
    sample(e, frame(137))
    assert e.snapshot.size_px[1] == 537 and not bar.direction.isEnabled()
    bar.mode.click()
    drain(e)
    assert bar.manual.text() == '手动' and bar.mode.isChecked() and not bar.manual.isChecked() and e._timer.isActive()
    assert e.snapshot.size_px[1] == 537
    bar.manual.click()
    assert e.snapshot.state == EngineState.CAPTURING and not e.snapshot.automatic and not e._step
    e._timer.stop()
    sample(e, frame(90), 120)
    assert e.snapshot.size_px[1] == 490
    QTest.keyClick(bar._finish_button, Qt.Key_Space)
    assert not e._timer.isActive() and bar._toggle.text() == '继续' and not delivered
    assert bar._toggle._symbol == 'play'
    check_geometry(bar)
    QTest.keyClick(bar.mode, Qt.Key_Space)
    assert e._timer.isActive() and bar._toggle.text() == '暂停' and not bar.mode.isChecked()
    e._timer.stop()
    with patch('capture.longshot_canvas.MAX_STITCH_LENGTH', 500), patch('capture.longshot_engine.MAX_STITCH_LENGTH', 500):
        sample(e, frame(137))
        assert e.snapshot.size_px[1] == 500 and not e._timer.isActive()
        assert not any(button.isEnabled() for button in (bar._toggle, bar.mode, bar.manual, bar.direction))
        assert '500' in bar._status.text() and bar._finish_button.isEnabled()
        QTest.keyClick(bar._finish_button, Qt.Key_Space)
        assert not e._timer.isActive()
        QTest.keyClick(bar._finish_button, Qt.Key_Enter)
        wait(lambda: delivered)
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(source.copy(0, 0, 160, 500))
    flow.deleteLater()
    flush()
    print('PASS: default manual, direction, mode, reverse, Space, limit and Enter delivery')


def check_interrupted_scroll():
    for case in ("pending", "pause-auto", "auto-pause-resume", "auto-manual-auto", "partial", "lost"):
        flow, delivered = start_flow()
        bar = flow._bar
        viewport = frame(1800 if case == "lost" else 137)
        e = flow.engine
        e.manager.capture_region = lambda *args: viewport
        e._hook.wheel.connect(e._wheel, Qt.QueuedConnection)
        e._timer.start(16)
        e._hook.wheel.emit(-60 if case == 'partial' else -120)
        flush()
        assert e._timer.isActive()
        if case in ('pause-auto', 'lost'):
            QTest.keyClick(bar.mode, Qt.Key_Space)
            assert not e._timer.isActive()
        QTest.mouseClick(bar.mode, Qt.LeftButton)
        if case == 'auto-pause-resume':
            QTest.keyClick(bar.mode, Qt.Key_Space)
            QTest.keyClick(bar.mode, Qt.Key_Space)
        elif case == 'auto-manual-auto':
            QTest.mouseClick(bar.manual, Qt.LeftButton)
            QTest.mouseClick(bar.mode, Qt.LeftButton)
        wait(lambda: e.snapshot.track != TrackStatus.LOCKED or e.snapshot.size_px[1] == 537)
        assert (e.snapshot.track != TrackStatus.LOCKED) == (case == 'lost')
        assert e.snapshot.automatic == (case != 'lost')
        QTest.keyClick(bar.mode, Qt.Key_Return)
        wait(lambda: delivered)
        expected = frame(0) if case == "lost" else source.copy(0, 0, 160, 537)
        assert len(delivered) == 1, case
        assert pixels(delivered[0]) == pixels(expected), (case, delivered[0].height())
        assert not flow.is_active and flow.engine._hook is None
        assert not e._timer.isActive() and not e._step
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
            flow, _ = start_flow(texture(region.width(), region.height()), available=screen)
            e = flow.engine
            QTest.qWait(100)
            bar = flow._bar
            for button in bar.findChildren(QAbstractButton):
                if button is bar.undo:
                    assert not button.isVisible()
                    continue
                if button is bar.overview and not button.isVisible():
                    continue
                rect = QRect(button.mapToGlobal(QPoint()), button.size())
                assert button.isEnabled() and screen.contains(rect), (mode, screen, button.text(), rect)
                assert bar.childAt(bar.mapFromGlobal(rect.center())) is button
            assert screen.contains(bar.geometry()), (screen, bar.geometry())
            check_geometry(bar)
            assert not bar._preview.geometry().intersects(bar._status.geometry())
            sample(e, texture(region.width(), region.height()).transformed(QTransform().rotate(180)))
            flush()
            check_geometry(bar)
            assert "跳帧" in bar._status.text() and "已保留" in bar._status.toolTip() and "往回慢滚" in bar._status.toolTip()
            assert "滚动条" in bar._status.toolTip()
            flow._screens_changed()
            assert "屏幕已变" in bar._status.toolTip()
            flush()
            assert screen.contains(bar.geometry())
            check_geometry(bar)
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
                e = flow.engine
                e._timer.stop()
                # 此处模拟已经停稳的缺口，避免新滚轮触发暂停时的惯性收尾。
                observe(e, pixmap_bgra(frame(1800)))
                for automatic in (False, True):
                    if automatic:
                        bar.mode.click()
                    flush()
                    check_geometry(bar)
                    assert e.snapshot.state == EngineState.CAPTURING and not e.snapshot.automatic
                    assert bar._toggle.text() == '暂停' and bar._toggle.isEnabled()
                    assert '跳帧' in bar._status.text()
                    hint = bar._status.toolTip()
                    assert '已保留' in hint and '滚动条' in hint and '小步滚动' in hint and '扩大选区' in hint
                    assert '自动续滚' not in hint and not bar.mode.isChecked()
                    assert bar.grab().save(str(out / f'recover-{mode}-{horizontal}-{bar.width()}-{automatic}.png'))
                    QTest.mouseClick(bar._toggle, Qt.LeftButton)
                    assert not e._timer.isActive() and bar._status.text() == '已暂停，需继续对齐' and bar._toggle.text() == '继续'
                    QTest.keyClick(bar, Qt.Key_Space)
                    assert e.snapshot.track != TrackStatus.LOCKED and e._timer.isActive() and '跳帧' in bar._status.text()
                bar._finish_button.click()
                wait(lambda: delivered)
                assert len(delivered) == 1 and pixels(delivered[0]) == pixels(frame(0))
                flow.deleteLater()
                flush()
    print("PASS: waiting, real pause and automatic recovery on both axes in light and dark")


def check_limit_controls():
    page = texture(128, MAX_STITCH_LENGTH)
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for width in (640, 300, 240):
            available = QRect(0, 0, width, 640)
            flow, delivered = start_flow(page, available=available)
            e = flow.engine
            bar = flow._bar
            assert bar.grab().save(str(out / f"limit-{mode}-{bar.width()}.png"))
            assert available.contains(bar.geometry())
            check_geometry(bar)
            assert bar._status.text() == f"已达 {MAX_STITCH_LENGTH} px 上限，请完成"
            assert not any(button.isEnabled() for button in (bar._toggle, bar.mode, bar.manual, bar.direction))
            assert bar._toggle.text() == "已停" and "Space" not in bar._toggle.toolTip()
            assert bar._cancel.isEnabled() and bar._finish_button.isEnabled()
            assert bar._size.text() == bar._preview.toolTip() == f"128 × {MAX_STITCH_LENGTH} px"
            QTest.keyClick(bar, Qt.Key_Space)
            assert not e._timer.isActive()
            QTest.mouseClick(bar._finish_button, Qt.LeftButton)
            wait(lambda: delivered)
            assert len(delivered) == 1 and pixels(delivered[0]) == pixels(page)
            flow.deleteLater()
            flush()
    print("PASS: limit status and delivery in narrow and wide light/dark controls")


def check_interrupted_start():
    delivered = []
    flow = LongShotFlow(app, delivered.append)
    pm = frame(0)
    flow._manager = Desktop(pm.rect())
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), pm.rect(), pm, QPoint())])
    flow.start_region(shot, pm.rect())
    flow.cancel()
    flow.start_region(shot, pm.rect())
    flow._screens_changed()
    flush()
    assert not flow.engine._timer.isActive() and not flow._bar.mode.isEnabled()
    QTest.keyClick(flow._bar._finish_button, Qt.Key_Return)
    wait(lambda: delivered)
    assert len(delivered) == 1 and pixels(delivered[0]) == pixels(frame(0))
    flow.deleteLater()
    flush()
    print("PASS: immediate cancel and display change before the first event loop")


def render():
    from longshot_smoke import make_page

    for mode in ("light", "dark"):
        apply_theme(app, mode)
        page = make_page(2200)
        flow, _ = start_flow(page, QRect(0, 0, 1200, 900), masks=True)
        bar, e = flow._bar, flow.engine
        for name in ('manual', 'automatic', 'recovery', 'paused'):
            if name == 'automatic':
                bar.mode.click()
                drain(e)
                e._timer.stop()
                assert e.snapshot.automatic
                for y in (211, 422, 633, 850):
                    observe(e, pixmap_bgra(page.copy(0, y, 1200, 900)))
            elif name == 'recovery':
                bar.manual.click()
                e._timer.stop()
                sample(e, texture(1200, 900))
            elif name == 'paused':
                observe(e, pixmap_bgra(page.copy(0, 850, 1200, 900)))
                e.pause()
                assert flow._handle.grab().save(str(out / f'handle-{mode}.png'))
                assert flow._masks[0].grab().save(str(out / f'mask-{mode}.png'))
            flush()
            check_geometry(bar)
            assert bar.grab().save(str(out / f'{name}-{mode}.png'))
        flow.cancel()
        flow.deleteLater()
        flush()
    print(f"PASS: light/dark controls rendered to {out}")


def check_growth():
    flow, _ = start_flow(texture(1200, 600))
    bar = flow._bar
    anchor = bar._toggle.mapToGlobal(QPoint())
    initial = bar.height()
    assert not bar.overview.isVisible()
    for length in (2200, 12000):
        bar.apply_snapshot(EngineSnapshot(EngineState.CAPTURING, size_px=(1200, length),
                                          viewport_range=(length-600, length)))
        bar.set_preview_image(texture(240, length//5).toImage())
        flush()
        assert bar.width() == T.LONGSHOT_PANEL_WIDTH and initial < bar.height() <= 810
        assert bar._toggle.mapToGlobal(QPoint()) == anchor
        check_geometry(bar)
    assert bar.height() == 810
    width = bar._preview.pixmap().width()
    assert bar.overview.text() == "全图" and bar.overview._symbol == "maximize"
    assert bar._preview.pixmap().toImage().pixelColor(0, 0).alpha() == 0
    bar.overview.click()
    assert bar.overview.text() == "跟随" and bar.overview._symbol == "longshot"
    assert bar._preview.pixmap().width() < width
    bar.overview.click()
    assert bar._preview.pixmap().width() == width
    bar.overview.click()
    # 等高时两种预览相同，再增长一行才需要切换。回滚时也不能挪动操作区。
    limit = bar._max_height
    assert bar._preview.height() < limit
    for length in (limit, limit+1, limit-1, limit+1):
        bar.apply_snapshot(EngineSnapshot(EngineState.CAPTURING, size_px=(bar._preview.width(), length),
                                          viewport_range=(length-100, length)))
        bar.set_preview_image(texture(bar._preview.width(), length).toImage())
        flush()
        assert bar.overview.isVisible() == (length > limit)
        assert (bar._preview.height() < length) == (length > limit)
        assert not bar.overview.isChecked() and bar.overview.text() == "全图"
        assert bar._toggle.mapToGlobal(QPoint()) == anchor
        assert bar.height() == 810 + min(0, length-limit)
    flow.cancel()
    flow, _ = start_flow()
    for y in range(150, 901, 150):
        sample(flow.engine, frame(y))
    with patch('capture.longshot.ask_confirmation', side_effect=[False, True]) as ask:
        flow._bar._cancel.click()
        assert flow.is_active and flow.engine.snapshot.state == EngineState.PAUSED
        QTest.keyClick(flow._bar, Qt.Key_Escape)
        assert not flow.is_active and ask.call_count == 2


def check_controls():
    for state in ("ready", "running", "paused", "recovering"):
        flow, _ = start_flow()
        e = flow.engine
        if state != 'ready':
            sample(e, frame(137))
        closed = []
        flow.closed.connect(lambda: closed.append(True))
        if state == "paused":
            e.pause("测试暂停")
        elif state == "recovering":
            sample(e, frame(1800))
        flow._bar.show()
        flush()
        check_geometry(flow._bar)
        primary = flow._bar._finish_button
        assert primary.isEnabled() and primary.text() == "完成"
        cancel = flow._bar._cancel
        assert cancel.y() < primary.y() and cancel.x() > primary.x()
        assert cancel.accessibleName() == "取消"
        control = flow._bar._toggle if state in ("running", "recovering") else flow._bar.mode
        control.setFocus()
        hook = flow.engine._hook
        QTest.keyClick(control, Qt.Key_Escape)
        assert not flow.is_active and closed == [True], state
        assert not hook.isRunning() and e._worker is None
        assert not e._timer.isActive() and not e._step
        flow.cancel()
        assert closed == [True], "结束信号只能通知一次"
        flow.deleteLater()
        flush()

    flow, delivered = start_flow()
    QTest.keyClick(flow._bar.mode, Qt.Key_Return)
    wait(lambda: delivered)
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
    check_geometry(bar)
    bar.place_near(available, available)
    assert available.contains(bar.geometry()), "全屏区域也要保持控制条可操作"
    narrow = QRect(0, 0, 300, 640)
    bar.place_near(narrow, narrow)
    wide = texture(800, 200)
    bar.apply_snapshot(EngineSnapshot(EngineState.CAPTURING, horizontal=True, size_px=(800, 200), viewport_range=(0, 800)))
    bar.set_preview_image(wide.toImage().scaled(*bar.preview_size()[:2], Qt.KeepAspectRatio))
    flush()
    assert narrow.contains(bar.geometry())
    check_geometry(bar)
    assert bar._preview.pixmap().deviceIndependentSize().width() <= bar._preview.width() + 0.5 < 320
    bar.close()
    flush()

    flow, _ = start_flow()
    e = flow.engine
    with scroll_platform() as (focus, verify, send):
        e.set_mode(True)
        drain(e)
        e.manager.cursor_position = lambda: flow._bar.geometry().center()
        e.capture_tick()
        assert e.snapshot.state == EngineState.PAUSED and not send.called
        assert e._target == 123 and flow._bar._toggle.text() == '继续'
        e.manager.cursor_position = e.region.center
        flow._toggle()
        drain(e)
        assert focus.call_args.args[1] == 123 and e.snapshot.automatic and e._timer.isActive()
    flow.cancel()
    flow.deleteLater()
    flush()
    print("PASS: one primary per stage, narrow preview, Esc at all control states, no dropdowns, placement and resume")


with scroll_platform(), patch('capture.longshot.show_message', side_effect=AssertionError('unexpected modal')):
    check_pixels()
    check_sticky_recovery()
    check_flow()
    check_switches()
    check_interrupted_scroll()
    check_interrupted_start()
    check_controls()
    check_growth()
    check_settled_geometry()
    check_limit_controls()
    check_recovery_controls()
    with patch('capture.longshot_platform.verify_scroll_target', side_effect=verify_scroll_target):
        check_sample_target()
    check_auto_grab_interruption()
    check_short_timer()
    check_short_region()
    render()
