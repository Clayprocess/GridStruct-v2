"""真实 Windows 长截图验收；只采集本进程合成窗口，不写入用户桌面图像。"""
import ctypes
import json
import math
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QTransform
from PySide6.QtWidgets import QApplication, QScrollBar, QStyle, QStyleOptionSlider, QWidget
from PySide6.QtTest import QTest
import numpy as np

from capture import DesktopCapture, LongShotFlow, ScreenFrame, ScreenManager
import capture.longshot_engine as engine
import capture.longshot_platform as native
from capture.longshot_engine import EngineState, TrackStatus
from capture.longshot_ui import LongShotBar
from capture.longshot_platform import focus_scroll_target, verify_scroll_target, send_scroll_step
from styles import apply_theme, tokens as T


class ScrollPage(QWidget):
    """以原生像素移动页面，避免分数 DPR 下重绘字体产生不同抗锯齿。"""

    def __init__(self, app, horizontal=False):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("GridStruct synthetic longshot acceptance")
        self.setGeometry(app.primaryScreen().availableGeometry().x() + 80,
                         app.primaryScreen().availableGeometry().y() + 100, 824, 624)
        self.horizontal = horizontal
        self.offset = 0
        self.next_offset = None
        self.step = 137
        self.wheels = []
        self.smooth_steps = 0
        self.dpr = app.primaryScreen().devicePixelRatio()
        self.build_page()

    def build_page(self):
        horizontal = self.horizontal
        self.region_local = QRect(12, 12, 800, 600)
        self.pixel_width = round(800 * self.dpr)
        self.pixel_height = round(600 * self.dpr)
        width = self.pixel_height if horizontal else self.pixel_width
        self.page = QImage(width, 7200, QImage.Format_RGB32)
        self.page.fill(QColor(T.LIGHT["background"]))
        with QPainter(self.page) as painter:
            painter.setFont(QFont("Arial", 14))
            for row, y in enumerate(range(0, 7200, 25)):
                painter.setPen(QColor(T.LIGHT["foreground"]))
                painter.drawText(12, y + 19, f"ROW {row:04d}  order {row * 7919:09d}  amount {row * 13.17:.2f}")
                painter.fillRect(width // 2 + (row * 17) % 70, y + 4,
                                 25 + (row * 29) % 130, 15, QColor(T.ANNOTATION_COLORS[row % 5]))
                # 每行独立指纹使 48px 重叠有唯一证据，同时仍保留常见白底表格结构。
                for bit in range(10):
                    if row & (1 << bit):
                        painter.fillRect(width - 140 + bit * 12, y + 3, 7, 17,
                                         QColor(T.LIGHT["foreground"]))
        if horizontal:
            self.page = self.page.transformed(QTransform().rotate(-90))
        self.limit = (self.page.width() - self.pixel_width if horizontal
                      else self.page.height() - self.pixel_height)

    @property
    def region(self):
        return QRect(self.mapToGlobal(self.region_local.topLeft()), self.region_local.size())

    @property
    def span(self):
        return self.pixel_width if self.horizontal else self.pixel_height

    def expected(self, end):
        return self.page.copy(0, 0, end if self.horizontal else self.pixel_width,
                              self.pixel_height if self.horizontal else end)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor(T.LIGHT["background"]))
            painter.setClipRect(self.region_local)
            painter.scale(1 / self.dpr, 1 / self.dpr)
            x = round(self.region_local.x() * self.dpr) - (self.offset if self.horizontal else 0)
            y = round(self.region_local.y() * self.dpr) - (0 if self.horizontal else self.offset)
            painter.drawImage(x, y, self.page)

    def set_offset(self, offset):
        self.offset = min(self.limit, max(0, offset))
        self.update()

    def wheelEvent(self, event):
        delta = event.angleDelta().x() if self.horizontal else event.angleDelta().y()
        self.wheels.append(delta)
        # Qt 将 WM_MOUSEHWHEEL 的原生正向转换成负 angleDelta.x()。
        forward = delta < 0
        destination = (self.next_offset if self.next_offset is not None
                       else self.offset + (self.step if forward else -self.step))
        self.next_offset = None
        if self.smooth_steps:
            origin = self.offset
            for index in range(1, self.smooth_steps + 1):
                position = round(origin + (destination - origin) * index / self.smooth_steps)
                QTimer.singleShot(index * 16, self, lambda value=position: self.set_offset(value))
        else:
            self.set_offset(destination)
        event.accept()


class ShortPage(ScrollPage):
    """选区和两端定位带都在自建窗口内，滑块在采样区外。"""

    def build_page(self):
        self.pixel_width, self.pixel_height = (648, 1242) if self.horizontal else (1242, 648)
        w, h = math.ceil(self.pixel_width / self.dpr), math.ceil(self.pixel_height / self.dpr)
        self.region_local = QRect(12, 12, w, h)
        self.resize(w + 60, h + 24)
        self.limit = 1500
        self.slider = QScrollBar(Qt.Vertical, self)
        self.slider.setGeometry(w + 24, 12, 22, h)
        self.slider.setRange(0, self.limit)
        self.slider.sliderMoved.connect(self.set_offset)
        self.source = np.random.default_rng(104).integers(4, 251, (2200, 1242, 3), dtype=np.uint8)
        self.reset("plain")

    def reset(self, case, top=0, bottom=0):
        self.case, self.top, self.bottom = case, top, bottom
        self.data = p = self.source.copy()
        if case == "history":
            p[548:772] = p[216:440]
        elif case == "tail":
            p[432:475] = np.tile(p[397:432], (2, 1, 1))[:43]
        elif case == "alias200":
            p[492:604] = p[368:480]
        elif case == "alias173":
            p[540:583] = p[389:432]
        elif case == "bridge":
            p[492:631] = p[341:480]
        elif case.startswith("pair-"):
            p[492:642] = p[330:480]
            p[654:793] = p[341:480]
            if case == "pair-a":
                p[330:804] = p[492:966].copy()
        elif case == "known-a":
            p[458:682] = p[682:906]
        elif case == "known-b":
            p[514:682] = p[290:458]
        elif case in ("four-a", "four-b", "six-copy"):
            p[280:692] = np.tile(p[280:474], (3, 1, 1))[:412]
            if case == "four-a":
                p[498:900] = p[692:1094]
            elif case == "six-copy":
                p[560:1037] = p[366:843].copy()
        elif case == "falseback":
            p[2080:2088] = p[720:728]
        elif case in ("competitor", "rivalnoise"):
            p[318:653] = np.tile(p[318:474], (3, 1, 1))[:335]
        elif case == "repeat":
            p[389:605] = np.tile(p[216:389], (2, 1, 1))[:216]
        elif case == "periodic":
            p[216:632] = np.tile(p[216:324], (4, 1, 1))[:416]
        elif case.startswith("jump"):
            y = int(case[4:])
            p[216 + y:259 + y] = p[389:432]
        self.blink = False
        self.wheels.clear()
        self.set_offset(0)

    def image(self, rows):
        pixels = np.ascontiguousarray(np.rot90(rows) if self.horizontal else rows)
        h, w, _ = pixels.shape
        return QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_RGB888).copy()

    def expected(self, end):
        rows = self.data[216:216 + end].copy()
        if self.case.startswith("sticky"):
            rows[:20] = self.data[:20]
        if self.case == "sticky-both":
            rows[-18:] = self.data[-18:]
        if self.case == "tail" and end == 432:
            rows[280, 40, 0] ^= 1
        return self.image(rows)

    def set_offset(self, offset):
        super().set_offset(offset)
        self.slider.setValue(self.offset)
        p = self.data
        rows = p[self.offset:self.offset + 648].copy()
        rows[:self.top] = rows[648 - self.bottom:] = p[0, 0]
        if self.case == "fixed-pattern":
            rows[:60] = rows[-60:] = p[1600:1660]
        if self.case.startswith("sticky"):
            rows[216:236] = p[:20]
        if self.case == "sticky-both":
            rows[414:432] = p[-18:]
            if offset:
                rows[180, 22, 1] ^= 1
        if self.case == "rivalnoise" and offset == 324:
            rows[150, 22, 1] ^= 1
        if self.case == "tail" and offset == 216:
            rows[[180, 280], 40, 0] ^= 1
        if self.case == "noise" and offset:
            rows[180, 40, 0] ^= 1
        if self.blink:
            rows[30:34, 4:12] = p[1, 0]
        self.page = self.image(rows)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.scale(1 / self.dpr, 1 / self.dpr)
            painter.drawImage(round(12 * self.dpr), round(12 * self.dpr), self.page)
        self.last_paint = time.perf_counter()

    def drag_home(self):
        opt = QStyleOptionSlider()
        self.slider.initStyleOption(opt)
        handle = self.slider.style().subControlRect(QStyle.CC_ScrollBar, opt, QStyle.SC_ScrollBarSlider, self.slider)
        target = QPoint(handle.center().x(), 1)
        QTest.mousePress(self.slider, Qt.LeftButton, Qt.NoModifier, handle.center())
        QTest.mouseMove(self.slider, target)
        QTest.mouseRelease(self.slider, Qt.LeftButton, Qt.NoModifier, target)
        assert self.offset == self.slider.value() == 0


def equal_pixels(actual, expected):
    return actual.convertToFormat(QImage.Format_RGB32) == expected.convertToFormat(QImage.Format_RGB32)


def main():
    assert sys.platform == "win32", "此脚本需要真实 Windows 会话"
    app = QApplication([])
    assert app.platformName() == "windows", "不能使用 offscreen 后端冒充真实窗口验收"
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "light")
    manager = ScreenManager.instance()
    old_cursor = QCursor.pos()
    measurements = {"platform": platform.platform(), "processor": platform.processor(),
                    "screens": [{"name": screen.name(), "logical": screen.geometry().getRect(),
                                 "physical": manager._records[screen][1].getRect(),
                                 "dpr": screen.devicePixelRatio()} for screen in app.screens()],
                    "capture_ms": [], "confirm_ms": [], "overlap_match_ms": [],
                    "viewport_match_ms": [], "feed_ms": [], "feed_nonmatch_ms": [],
                    "context_ms": [], "paint_to_confirm_ms": [], "preview_ms": [], "cases": []}
    heartbeats = []
    heartbeat = QTimer()
    heartbeat.setInterval(10)
    heartbeat.timeout.connect(lambda: heartbeats.append(time.perf_counter()))
    heartbeat.start()
    active = []

    def wait(predicate, message, timeout=5):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            app.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        raise AssertionError(message() if callable(message) else message)

    def settled():
        QTest.qWait(80)
        ctypes.windll.dwmapi.DwmFlush()

    def position_cursor(page):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        point = manager.logical_to_physical(page.region.center(), app.primaryScreen())
        if not user32.SetCursorPos(point.x(), point.y()):
            raise ctypes.WinError(ctypes.get_last_error())

    def new_page(horizontal=False, page_type=ScrollPage):
        page = page_type(app, horizontal)
        assert app.primaryScreen().availableGeometry().contains(page.geometry()), "合成窗口需要完整位于主屏"
        active.append(page)
        page.show()
        assert QTest.qWaitForWindowExposed(page), "合成窗口未显示"
        page.raise_()
        page.activateWindow()
        position_cursor(page)
        settled()
        focus_scroll_target(0, int(page.winId()))
        assert manager.screen_at(page.region.topLeft()) == manager.screen_at(page.region.bottomRight()), "选区需要完整位于主屏"
        return page

    def send(page, destination, multiplier=1, flow=None, controls_foreground=False, half=False):
        # 发出系统输入前，确认光标下与前台均为本进程创建的目标窗口。
        position_cursor(page)
        controls = int(flow._bar.winId()) if controls_foreground else 0
        verify_scroll_target(int(page.winId()), flow._mask_hwnd(manager.cursor_position()) if flow else 0, controls)
        page.next_offset = destination
        count = len(page.wheels)
        if half:
            delta = (60 if page.horizontal else -60) * multiplier
            ctypes.windll.user32.mouse_event(0x1000 if page.horizontal else 0x0800, 0, 0, delta, 0)
        else:
            send_scroll_step(page.horizontal, multiplier, 0)
        wait(lambda: len(page.wheels) > count, "真实滚轮未到达合成窗口")

    def activate(window):
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetForegroundWindow.restype = wintypes.HWND
        assert user32.SetForegroundWindow(int(window.winId())), "无法激活本进程验收窗口"
        assert user32.GetForegroundWindow() == int(window.winId()), "本进程窗口没有取得前台"

    def start(page, automatic=False, controls_foreground=False, short=False):
        origin = manager.logical_to_physical(page.region.topLeft(), app.primaryScreen())
        bounds = QRect(origin.x(), origin.y(), page.pixel_width, page.pixel_height)
        initial = manager.capture_region(page.region, bounds)
        expected = page.page if isinstance(page, ShortPage) else page.expected(page.span)
        assert equal_pixels(initial.toImage(), expected), "可见首帧与合成像素不一致"
        frame = ScreenFrame(app.primaryScreen(), page.region, initial, origin)
        delivered = []
        flow = LongShotFlow(app, delivered.append)
        active.append(flow)
        area, physical = page.region, None
        if short:
            pad = (page.span - 216) // 2
            physical = (QRect(origin.x() + pad, origin.y(), 216, page.pixel_height) if page.horizontal
                        else QRect(origin.x(), origin.y() + pad, page.pixel_width, 216))
            area = manager.physical_rect_to_logical(physical, app.primaryScreen())
        flow.start_region(DesktopCapture([frame]), area, physical)
        assert flow.engine._hook and flow.engine._hook.isRunning(), "真实 WheelHook 未启动"
        flow._acceptance_wheels = []
        flow._receipts = []
        flow.engine._hook.injectedWheel.connect(flow._receipts.append)
        (flow.engine._hook.horizontalWheel if page.horizontal else flow.engine._hook.wheel).connect(flow._acceptance_wheels.append)
        settled()
        assert running(flow) and not flow._bar.mode.isChecked()
        if page.horizontal:
            flow._bar.direction.click()
        assert not flow._bar.geometry().intersects(area), "控制条与合成选区相交"
        original_grab = flow.engine._grabber.grab_bgra

        def timed_grab():
            begin = time.perf_counter()
            result = original_grab()
            measurements["capture_ms"].append((time.perf_counter() - begin) * 1000)
            return result

        flow.engine._grabber.grab_bgra = timed_grab
        if controls_foreground:
            activate(flow._bar)
        if automatic:
            flow._bar.mode.click()
        if not automatic and not controls_foreground:
            page.activateWindow()
            position_cursor(page)
        if not automatic:
            settled()
        return flow, delivered

    def running(flow):
        return flow.engine.snapshot.state == EngineState.CAPTURING

    def detached(flow):
        return flow.engine.snapshot.track != TrackStatus.LOCKED

    def length(flow):
        state = flow.engine.snapshot
        return state.size_px[0 if state.horizontal else 1]

    def current_image(flow):
        worker = flow.engine._worker
        wait(lambda: worker.sequence is not None and worker.sequence.canvas.length == length(flow)
             and worker.sequence.canvas.viewport_start == flow.engine.snapshot.viewport_range[0], '后台确认超时')
        return worker.sequence.canvas.materialize()

    def check_result(page, flow, end):
        assert length(flow) == end, (length(flow), end, flow._bar._status.text())
        assert equal_pixels(current_image(flow), page.expected(end)), "结果出现漏行、重复或像素变化"

    def cleanup(flow):
        hook = flow.engine._hook
        windows = [flow._bar, *flow._masks]
        flow.cancel()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        wait(lambda: not hook.isRunning(), '滚轮钩子线程未退出')
        assert hook._hook is None, "残留原生滚轮钩子"
        assert not flow.engine._timer.isActive() and flow.engine._step is None, "残留定时器"
        assert flow._bar is None and not flow._masks and not flow.is_active
        import shiboken6
        assert all(not shiboken6.isValid(window) for window in windows), "残留采集窗口"

    original_context = engine.match_with_context
    original_overlap = engine.classify_and_match
    original_viewport = engine.locate_in_history
    original_feed = engine.ScrollSequence.advance
    original_preview = LongShotBar.set_preview_image
    matching_total = [0.0]
    sampled = [None]

    def timed_match(function, bucket):
        def wrapped(*args, **kwargs):
            begin = time.perf_counter()
            result = function(*args, **kwargs)
            elapsed = (time.perf_counter() - begin) * 1000
            measurements[bucket].append(elapsed)
            matching_total[0] += elapsed
            return result
        return wrapped

    def timed_feed(stitcher, *args, **kwargs):
        matching_before = matching_total[0]
        begin = time.perf_counter()
        result = original_feed(stitcher, *args, **kwargs)
        sampled[0] = args[0].pixels
        elapsed = (time.perf_counter() - begin) * 1000
        measurements["feed_ms"].append(elapsed)
        # 扣除本次 feed 内的匹配后仍包含转换、复制、拼接及状态维护，不能称为纯复制。
        measurements["feed_nonmatch_ms"].append(elapsed - (matching_total[0] - matching_before))
        return result

    def timed_preview(bar, *args, **kwargs):
        begin = time.perf_counter()
        result = original_preview(bar, *args, **kwargs)
        measurements["preview_ms"].append((time.perf_counter() - begin) * 1000)
        return result

    def guarded_auto(horizontal, multiplier, tag):
        # 先记录调用。不能让验收脚本的目标保护掩盖产品误发。
        attempts.append(page.offset)
        assert not block_send
        verify_scroll_target(int(page.winId()), flow._mask_hwnd(manager.cursor_position()))
        assert page.isVisible() and horizontal == page.horizontal
        injections.append((page.offset, flow.engine.snapshot.viewport_range[0], multiplier))
        send_scroll_step(horizontal, multiplier, tag)

    def confirm(viewport, height, recovering):
        def observed():
            if (flow.engine.snapshot.viewport_range[0], length(flow), detached(flow)) != (viewport, height, recovering):
                return False
            if not recovering:
                return True
            # 连续两次否决状态相同，确认定位器确实消费过第二张完整参考带。
            data = sampled[0]
            if data is None:
                return False
            actual = QImage(data.data, data.shape[1], len(data), data.strides[0], QImage.Format_RGB32)
            return equal_pixels(actual, page.page)

        wait(observed, lambda: (page.case, page.offset, flow.engine.snapshot))
        measurements["paint_to_confirm_ms"].append((time.perf_counter() - page.last_paint) * 1000)
        check_result(page, flow, height)
        states.append((page.offset, viewport, height, recovering))

    def finish_short(cancel=False):
        hook = flow.engine._hook
        count = len(page.wheels)
        expected = page.expected(length(flow))
        begin = time.perf_counter()
        if cancel:
            QTest.keyClick(flow._bar, Qt.Key_Escape)
        else:
            flow._bar._finish_button.click()
        wait(lambda: not flow.is_active, "短框停止失败")
        elapsed = (time.perf_counter() - begin) * 1000
        settled()
        assert len(delivered) == (0 if cancel else 1)
        assert not delivered or equal_pixels(delivered[0].toImage(), expected)
        wait(lambda: not hook.isRunning(), '滚轮钩子线程未退出')
        assert hook._hook is None and not flow._masks
        assert flow.engine._worker is None and not flow.engine._seeds and flow.engine._grabber is None
        assert not flow.engine._timer.isActive() and flow.engine._step is None
        assert len(page.wheels) == count
        measurements["cases"].append({"name": page.case, "horizontal": page.horizontal,
                                      "bars": [page.top, page.bottom], "steps": states, "finish_ms": elapsed,
                                      "wheel": page.wheels.copy(), "hook": flow._acceptance_wheels,
                                      "injected": injections.copy(), "receipts": flow._receipts,
                                      "deliveries": len(delivered)})
        active.remove(flow)
        flow.deleteLater()

    injections, attempts = [], []
    block_send = False
    native.send_scroll_step = guarded_auto
    engine.match_with_context = timed_match(original_context, "context_ms")
    engine.classify_and_match = timed_match(original_overlap, "overlap_match_ms")
    engine.locate_in_history = timed_match(original_viewport, "viewport_match_ms")
    engine.ScrollSequence.advance = timed_feed
    LongShotBar.set_preview_image = timed_preview
    try:
        for horizontal in (False, True):
            page = new_page(horizontal)
            send(page, 0)
            desired = -120
            multiplier = 1 if page.wheels[-1] == desired else -1
            flow, delivered = start(page)
            print("RUN", "horizontal" if horizontal else "vertical", "DPR", page.dpr, "multiplier", multiplier, flush=True)
            positions = [page.span - 48, 2 * (page.span - 48)]
            for position in positions:
                begin = time.perf_counter()
                send(page, position, multiplier, flow)
                wait(lambda: length(flow) == page.span + position,
                     lambda: f"48px 快滚未接上：{flow._bar._status.text()} offset={page.offset} height={length(flow)} wheel={page.wheels} hook={flow._acceptance_wheels} reverse={flow.engine._reverse} running={running(flow)}")
                measurements["confirm_ms"].append((time.perf_counter() - begin) * 1000)
                check_result(page, flow, page.span + position)
            history_end = page.span + positions[-1]
            send(page, history_end + 200, multiplier, flow)
            wait(lambda: detached(flow), "无重叠未进入恢复状态")
            check_result(page, flow, history_end)
            assert "已保留" in flow._bar._status.toolTip()
            assert not any(widget.isModal() for widget in app.topLevelWidgets()), "恢复弹出阻塞窗口"
            if horizontal:
                send(page, positions[0], -multiplier, flow)
            else:
                # 模拟拖动滚动条：可见画面改变，但不产生任何滚轮信号。
                wheel_count = len(page.wheels)
                page.set_offset(positions[0])
            wait(lambda: not detached(flow), "回滚没有自动定位")
            if not horizontal:
                assert len(page.wheels) == wheel_count, "无滚轮恢复场景意外产生滚轮事件"
            check_result(page, flow, history_end)
            send(page, positions[-1], multiplier, flow)
            wait(lambda: flow.engine.snapshot.viewport_range[0] == positions[-1], "经过已有内容未更新视口")
            check_result(page, flow, history_end)
            send(page, positions[-1] + 137, multiplier, flow)
            wait(lambda: length(flow) == history_end + 137, "恢复后新增内容未接上")
            check_result(page, flow, history_end + 137)
            send(page, positions[-1], -multiplier, flow)
            wait(lambda: length(flow) == history_end, "正常反向滚动没有保留原裁尾语义")
            check_result(page, flow, history_end)
            send(page, positions[-1] + 137, multiplier, flow)
            wait(lambda: length(flow) == history_end + 137, "正常反向裁尾后未能重新追加")
            check_result(page, flow, history_end + 137)
            # 第二次失配直接完成，交付必须只含已确认图像。
            send(page, history_end + 400, multiplier, flow)
            wait(lambda: detached(flow), "停止场景未进入恢复状态")
            hook = flow.engine._hook
            begin = time.perf_counter()
            flow.engine.finish()
            wait(lambda: bool(delivered), "恢复期间停止未交付结果")
            assert equal_pixels(delivered[0].toImage(), page.expected(history_end + 137))
            wait(lambda: not hook.isRunning(), '滚轮钩子线程未退出')
            assert hook._hook is None
            assert not flow.engine._timer.isActive() and flow.engine._step is None
            measurements["cases"].append({"name": "horizontal" if horizontal else "vertical",
                                          "physical_viewport": [page.pixel_width, page.pixel_height],
                                          "finish_ms": (time.perf_counter() - begin) * 1000,
                                          "passed": "48px overlap, loss, relocate, preserve history, extend, ordinary reverse, finish",
                                          "recovery_input": "native wheel" if horizontal else "visible offset change without wheel"})
            page.close()

        page = new_page()
        send(page, 0)
        multiplier = 1 if page.wheels[-1] == -120 else -1
        flow, delivered = start(page, short=True)
        top = (page.pixel_height - 216) // 2
        for position, smooth in ((173, 0), (389, 0), (713, 12)):
            page.smooth_steps = smooth
            send(page, position, multiplier, flow)
            wait(lambda: length(flow) == 216 + position,
                 lambda: f"短框未跟上：{flow._bar._status.text()} offset={page.offset} height={length(flow)}")
            expected = page.page.copy(0, top, page.pixel_width, 216 + position)
            assert equal_pixels(current_image(flow), expected), "短框有漏行、重复或框外内容"
        flow.engine.finish()
        wait(lambda: bool(delivered), "短框完成后没有交付")
        assert equal_pixels(delivered[0].toImage(), expected)
        measurements["cases"].append({"name": "short_viewport", "height_px": 216,
                                      "passed": "173px, 216px, smooth 324px, exact pixels and delivery"})
        page.close()

        gap = (324, 0, 216, True)
        small = [(y, y, y + 216, False) for y in range(81, 487, 81)]
        def confirmed(*positions):
            return [(y, y, y + 216, False) for y in positions]

        def waiting(*positions, start=0):
            return [(y, start, start + 216, True) for y in positions]

        cases = [
            ("known-a", 190, 190, confirmed(60, 0, 100, 101)),
            ("known-b", 190, 190, confirmed(60, 0) + waiting(325)),
            ("known-b", 190, 190, confirmed(60, 0) + waiting(324, 325) + confirmed(81, 162, 243, 324, 325)),
            ("four-a", 150, 150, waiting(130, 150, 151) + confirmed(72, 144, 151)),
            ("four-b", 150, 150, waiting(324, 344, 345) + confirmed(72, 144, 216, 288, 345)),
            ("four-b", 150, 150, confirmed(72) + waiting(144, 216, 288, 345, start=72)),
            ("six-copy", 150, 150, confirmed(72) + waiting(144, 410, 482, 539, start=72)),
            ("four-b", 0, 0, confirmed(72, 144, 216, 270, 315, 345)),
            ("six-copy", 0, 0, confirmed(72, 144, 216, 270, 315, 410, 482, 539)),
            ("history-bars", 60, 90, confirmed(*range(100, 701, 100)) + waiting(1500, start=700)
             + [(y, y, 916, False) for y in range(300, 701, 100)] + confirmed(800)),
            ("alias200", 100, 100, [gap, (162, 162, 378, False), (324, 324, 540, False)]),
            ("fixed-pattern", 60, 60, [(173, 173, 389, False)]),
            ("plain", 0, 216, [(216, 216, 432, False)]),
            ("alias200", 168, 168, [gap]),
            ("alias173", 108, 108, [gap]),
            ("competitor", 150, 150, [gap]),
            ("competitor", 150, 151, [gap]),
            ("rivalnoise", 150, 151, [gap]),
            ("rivalnoise", 150, 151, [(60, 60, 276, False), (0, 0, 216, False), gap]),
            ("falseback", 0, 0, [(y, y, y + 216, False) for y in (180, 360, 540, 720)] + [(1440, 720, 936, True)]),
            ("bridge", 168, 168, [gap, (162, 0, 216, True), *small[:4]]),
            ("pair-a", 168, 168, [(162, 0, 216, True), gap, *small[:4]]),
            ("pair-b", 168, 168, [gap, (486, 0, 216, True), *small]),
            ("tail", 0, 0, [(8, 8, 224, False), (600, 8, 224, True),
                             (0, 0, 224, False), (216, 216, 432, False)]),
            ("noise", 0, 0, [(120, 120, 336, False)]),
            ("sticky", 0, 0, [(96, 96, 312, False)]),
            ("sticky-both", 216, 216, [(y, y, y + 216, False) for y in (96, 192, 96, 192)]),
            ("repeat", 0, 0, [(173, 173, 389, False)]),
            ("periodic", 216, 0, [(200, 200, 416, False)]),
            ("plain", 0, 0, [(216, 216, 432, False), (432, 432, 648, False)]),
            *((f"jump{y}", 0, 0, [(y, 0, 216, True)]) for y in (431, 432, 433, 600)),
        ]
        for horizontal in (False, True):
            page = new_page(horizontal, ShortPage)
            send(page, 0)
            multiplier = 1 if page.wheels[-1] == -120 else -1
            for case, top, bottom, steps in cases:
                injections.clear()
                states = []
                page.reset(case, top, bottom)
                settled()
                flow, delivered = start(page, short=True)
                for offset, viewport, height, recovering in steps:
                    direction = multiplier if offset > page.offset else -multiplier
                    send(page, offset, direction, flow, half=case == "noise")
                    confirm(viewport, height, recovering)
                assert len(flow._acceptance_wheels) == len(steps) and not injections
                if case == "noise":
                    assert abs(flow._acceptance_wheels[0]) == 60
                finish_short()

            other = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            active.append(other)
            other.setGeometry(page.geometry().right() + 40, page.geometry().bottom() - 100, 180, 80)
            other.show()
            for automatic in (False, True):
                activate(page)
                injections.clear()
                attempts.clear()
                states = []
                page.reset("sample-focus", 60, 216)
                settled()
                flow, delivered = start(page, automatic=automatic, short=True)
                grab = flow.engine._grabber.grab_bgra
                switched = []

                def switch_during_sample():
                    # 只在真实滚轮改变合成页后切前台，不能由发轮前的检查替代。
                    if page.offset == 96 and flow.engine._timer.isActive():
                        activate(other)
                        switched.append(page.offset)
                    return grab()

                flow.engine._grabber.grab_bgra = switch_during_sample
                if automatic:
                    page.next_offset = 96
                else:
                    send(page, 96, multiplier, flow)
                wait(lambda: not running(flow), "滚后采样切窗未暂停")
                assert switched == [96] and "窗口已变化" in flow._bar._status.text()
                assert flow.engine.snapshot.viewport_range[0] == 0 and not flow.engine._worker.queue and len(page.wheels) == 1
                assert len(attempts) == len(injections) == len(flow._receipts) == (1 + int(multiplier < 0) if automatic else 0)
                confirm(0, 216, False)
                finish_short()
            other.close()
            activate(page)

            # 乙与甲有相同的重叠区，只有新增的 96 行不同。乙必须实际盖在选区上。
            cover = ShortPage(app, horizontal)
            active.append(cover)
            cover.setGeometry(page.geometry())
            cover.reset("cover", 60, 216)
            cover.data[432:528] = cover.source[1200:1296]
            cover.set_offset(96)
            for automatic in (False, True):
                injections.clear()
                attempts.clear()
                states = []
                page.reset("resume-covered", 60, 216)
                settled()
                page.next_offset = 600
                flow, delivered = start(page, automatic=automatic, short=True)
                if not automatic:
                    send(page, 600, multiplier, flow)
                confirm(0, 216, True)
                old = flow.engine._worker.sequence.anchor
                block_send = True
                cover.show()
                activate(cover)
                wait(lambda: not running(flow), "切到遮挡窗口后未暂停")
                assert "窗口已变化" in flow._bar._status.text()
                page.set_offset(96)
                toggle = flow._bar._toggle
                for visible in (cover, page):
                    if visible is page:
                        cover.hide()
                        activate(page)
                    activate(flow._bar)
                    position_cursor(page)
                    settled()
                    verify_scroll_target(int(visible.winId()), flow._mask_hwnd(manager.cursor_position()), int(flow._bar.winId()))
                    actual = manager.capture_region(flow.region, flow.region_pixels)
                    assert equal_pixels(actual.toImage(), visible.image(visible.data[312:528]))
                    QCursor.setPos(toggle.mapToGlobal(toggle.rect().center()))
                    activate(flow._bar)
                    QTest.mouseClick(toggle, Qt.LeftButton)
                    if visible is cover:
                        wait(lambda: not running(flow), "控制条前台时误收遮挡窗口")
                        assert "窗口已变化" in flow._bar._status.text()
                        assert detached(flow) and flow.engine._worker.sequence.anchor is old and not flow.engine._worker.queue
                        check_result(page, flow, 216)
                    else:
                        confirm(96, 312, False)
                        assert running(flow) and not flow.engine.snapshot.automatic
                assert not cover.wheels and len(page.wheels) == 1
                assert len(attempts) == len(injections) == len(flow._receipts) == (1 + int(multiplier < 0) if automatic else 0)
                finish_short()
                block_send = False
                activate(page)
            cover.close()

            for interruption in ("pointer", "foreground", "layout"):
                injections.clear()
                attempts.clear()
                block_send = True
                states = []
                page.reset("before-send-" + interruption)
                settled()
                flow, delivered = start(page, automatic=True, short=True)
                wait(flow.engine._timer.isActive, "自动滚动未就绪")
                grab = flow.engine._grabber.grab_bgra
                interrupted = []

                def interrupt_grab():
                    sample = grab()
                    if interruption == "pointer":
                        QCursor.setPos(page.mapToGlobal(page.slider.geometry().center()))
                    elif interruption == "foreground":
                        activate(flow._bar)
                    else:
                        manager.changed.emit()
                    interrupted.append(interruption)
                    return sample

                flow.engine._grabber.grab_bgra = interrupt_grab
                wait(lambda: not running(flow), "采后变化未暂停")
                assert interrupted == [interruption] and not attempts and not injections
                assert not page.wheels and not flow._receipts
                confirm(0, 216, False)
                finish_short()
                block_send = False

            injections.clear()
            states = []
            page.reset("animation")
            page.next_offset = 0
            settled()
            flow, delivered = start(page, automatic=True, short=True)
            wait(lambda: len(page.wheels) == 1, "自动滚轮未到达动画窗口")
            page.blink = True
            page.set_offset(0)
            wait(lambda: not running(flow), "仅框外动画没有按到底暂停")
            confirm(0, 216, False)
            assert len(page.wheels) == 1 and len(flow._receipts) == len(injections) == 1 + int(multiplier < 0)
            finish_short()

            for case, first, later, start_at in (
                ("four-a", 130, (150, 151), 0), ("four-b", 324, (344, 345), 0),
                ("four-b", 144, (216, 288, 345), 72), ("six-copy", 144, (410, 482, 539), 72),
                ("known-b", 324, (325,), 0), ("repeat-step", 200, (), 0),
            ):
                injections.clear()
                attempts.clear()
                states = []
                margin = {"known-b": 190, "repeat-step": 168}.get(case, 150)
                page.reset(case, margin, margin)
                settled()
                flow, delivered = start(page, short=True)
                if case == "known-b":
                    send(page, 60, multiplier, flow)
                    confirm(60, 276, False)
                    send(page, 0, -multiplier, flow)
                    confirm(0, 216, False)
                elif start_at:
                    send(page, start_at, multiplier, flow)
                    confirm(start_at, 216 + start_at, False)
                wait(lambda: not flow.engine._worker.queue, "切自动前手动采样未完成")
                page.next_offset = first
                flow._bar.mode.click()
                confirm(start_at, 216 + start_at, True)
                for y in later:
                    page.set_offset(y)
                    confirm(start_at, 216 + start_at, True)
                QTest.qWait(1350)
                count = 1 + int(multiplier < 0)
                assert len(injections) == len(attempts) == len(flow._receipts) == count
                assert all((y, v) == (start_at, start_at) for y, v, _ in injections)
                if case == "repeat-step":
                    page.next_offset = 272
                    page.set_offset(72)
                    confirm(72, 288, False)
                    assert not flow.engine.snapshot.automatic
                    flow._bar.mode.click()
                    confirm(72, 288, True)
                    assert len(injections) == count + 1 and injections[-1][:2] == (72, 72)
                finish_short()

            for destination in (333, 216, None):
                injections.clear()
                states = []
                page.reset("history")
                settled()
                page.next_offset = 8
                flow, delivered = start(page, automatic=True, short=True)
                confirm(8, 224, False)
                page.next_offset = 332
                confirm(8, 224, True)
                assert page.offset == 332 and len(page.wheels) == 2
                sent = len(injections)
                assert len(flow._receipts) == sent == 2 + int(multiplier < 0)
                if destination is None:
                    finish_short(cancel=True)
                    continue
                QTest.qWait(1350)
                page.blink = True
                page.set_offset(332)
                settled()
                page.set_offset(331)
                settled()
                confirm(8, 224, True)
                assert len(injections) == sent and len(page.wheels) == 2
                page.set_offset(332)
                flow._bar._toggle.click()
                flow._bar._toggle.click()
                QTest.qWait(1350)
                confirm(8, 224, True)
                assert len(injections) == sent and len(page.wheels) == 2
                page.blink = False
                page.next_offset = destination
                page.drag_home()
                if destination == 216:
                    QCursor.setPos(page.mapToGlobal(page.slider.geometry().center()))
                else:
                    position_cursor(page)
                confirm(0, 224, False)
                assert len(page.wheels) == 2 and len(injections) == sent
                assert running(flow) and not flow.engine.snapshot.automatic
                position_cursor(page)
                flow._bar.mode.click()
                if destination == 216:
                    confirm(216, 432, False)
                else:
                    confirm(0, 224, True)
                    QTest.qWait(1350)
                assert page.offset == destination and len(page.wheels) == 3
                assert len(flow._receipts) == len(injections) == sent + 1
                assert not flow._acceptance_wheels
                finish_short()
            page.close()

        page = new_page()
        page.limit = 2 * page.step + 39
        page.smooth_steps = 4
        flow, delivered = start(page, automatic=True)
        wait(lambda: not running(flow), "自动滚动未在短尾处暂停", timeout=12)
        assert page.offset == page.limit, (page.offset, page.limit, flow._bar._status.text())
        check_result(page, flow, page.span + page.limit)
        assert not detached(flow), "自动平滑短尾被误判失配"
        cleanup(flow)
        measurements["cases"].append({"name": "automatic_smooth_short_tail",
                                      "tail_px": 39, "passed": "stable capture, exact pixels, bottom pause, cleanup"})
        page.close()

        page = new_page()
        send(page, 0)
        multiplier = 1 if page.wheels[-1] == -120 else -1
        page.step = page.span + 200
        flow, delivered = start(page, automatic=True)
        wait(lambda: detached(flow) and not flow.engine.snapshot.automatic, "自动越过整屏后没有切至手动采集")
        assert not flow.engine.snapshot.automatic and flow.engine._step is None
        check_result(page, flow, page.span)
        page.step = 137
        page.limit = 2 * page.step + 39
        send(page, 0, -multiplier, flow)
        wait(lambda: not detached(flow), "自动模式回滚后未定位")
        assert running(flow) and not flow.engine.snapshot.automatic, '重新对齐不得擅自注轮'
        flow._bar.mode.click()
        wait(lambda: not running(flow), "恢复自动滚动后没有到底暂停", timeout=10)
        assert page.offset == page.limit
        check_result(page, flow, page.span + page.limit)
        cleanup(flow)
        measurements["cases"].append({"name": "automatic_recovery",
                                      "passed": "injection stops, rollback relocates, same target resumes injection, exact pixels"})
        page.close()

        page = new_page()
        send(page, 0)
        multiplier = 1 if page.wheels[-1] == -120 else -1
        flow, delivered = start(page)
        send(page, page.span + 200, multiplier, flow)
        wait(lambda: detached(flow), "取消场景未进入恢复状态")
        cleanup(flow)
        assert not delivered
        measurements["cases"].append({"name": "cancel_recovery", "passed": "no result or surviving hook/timer/window"})
        page.close()

        routing = ctypes.c_uint()
        assert ctypes.windll.user32.SystemParametersInfoW(0x201C, 0, ctypes.byref(routing), 0), "无法读取系统滚轮路由设置"
        if routing.value == 2:
            page = new_page()
            send(page, 0)
            multiplier = 1 if page.wheels[-1] == -120 else -1
            flow, delivered = start(page, controls_foreground=True)
            for position in (137, 274):
                send(page, position, multiplier, flow, controls_foreground=True)
                wait(lambda: length(flow) == page.span + position,
                     lambda: f"控制条前台时手动滚动未采集：{flow._bar._status.text()}")
                check_result(page, flow, page.span + position)
                assert ctypes.windll.user32.GetForegroundWindow() == int(flow._bar.winId()), "案例意外重新激活了目标窗口"
            cleanup(flow)
            measurements["cases"].append({"name": "manual_controls_foreground", "wheel_routing": routing.value,
                                          "passed": "two real background wheel events append exact pixels while controls retain foreground"})
            page.close()
        else:
            measurements["cases"].append({"name": "manual_controls_foreground", "wheel_routing": routing.value,
                                          "skipped": "Windows inactive-window wheel routing is not enabled; no system settings changed"})

        page = new_page()
        send(page, 0)
        multiplier = 1 if page.wheels[-1] == -120 else -1
        flow, delivered = start(page)
        # 延长单个样本等待，为真实 wheel 与下一次采样之间插入确定的窗口切换。
        flow.engine._timer.setInterval(250)
        send(page, 137, multiplier, flow)
        wait(lambda: flow.engine._timer.isActive(), "滚轮没有排队采样")
        assert flow.engine.snapshot.viewport_range[0] == 0 and not flow.engine._worker.queue, "尚未插入窗口切换，采样已提前执行"
        other = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        active.append(other)
        other.setWindowTitle("GridStruct synthetic focus switch")
        other.setGeometry(page.geometry().right() + 40, page.geometry().bottom() - 100, 180, 80)
        other.show()
        activate(other)
        wait(lambda: not running(flow), "wheel 后采样前切换前台没有暂停")
        check_result(page, flow, page.span)
        assert flow.engine.snapshot.viewport_range[0] == 0 and not flow.engine._worker.queue and not detached(flow), "窗口变化后不应捕获或进入普通失配恢复"
        assert "窗口已变化" in flow._bar._status.text()
        cleanup(flow)
        measurements["cases"].append({"name": "focus_switch_before_sample",
                                      "passed": "real wheel queued, foreground switched to own second window, sample guard pauses before capture"})
        other.close()
        page.close()
    finally:
        native.send_scroll_step = send_scroll_step
        engine.match_with_context = original_context
        engine.classify_and_match = original_overlap
        engine.locate_in_history = original_viewport
        engine.ScrollSequence.advance = original_feed
        LongShotBar.set_preview_image = original_preview
        heartbeat.stop()
        for item in reversed(active):
            if isinstance(item, LongShotFlow):
                item.cancel()
            else:
                item.close()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        QCursor.setPos(old_cursor)

    for key in ("capture_ms", "confirm_ms", "overlap_match_ms", "viewport_match_ms",
                "context_ms", "paint_to_confirm_ms", "feed_ms", "feed_nonmatch_ms", "preview_ms"):
        samples = measurements[key]
        measurements[key] = {"count": len(samples), "p50": float(np.percentile(samples, 50)),
                             "p95": float(np.percentile(samples, 95)), "max": max(samples)}
    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong), ("peak", ctypes.c_size_t),
                    ("remaining", ctypes.c_size_t * 7)]

    memory = MemoryCounters()
    assert ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(memory), ctypes.sizeof(memory))
    measurements["process_peak_working_set_mib"] = memory.peak / 2**20
    gaps = np.diff(heartbeats) * 1000
    measurements["gui_heartbeat_gap_ms"] = {"count": len(gaps), "p95": float(np.percentile(gaps, 95)), "max": float(gaps.max())}
    measurements["limits"] = "Only actual current primary-screen DPR; mixed-DPI/negative-origin and animation stress require separate checks."
    measurements["timing_scope"] = {
        "context_ms": "short reference candidate search and pixel verification outside feed",
        "paint_to_confirm_ms": "last synthetic paint to observed position or recovery, includes event loop and sampling",
        "feed_nonmatch_ms": "feed minus matching functions called within that feed; includes image conversion, copy, assembly and bookkeeping",
        "feed_ms": "all feed calls in existing cases, including initial frames, accepted frames and rejections",
        "preview_ms": "set_preview computation and QLabel pixmap assignment; excludes later compositor presentation",
        "confirm_ms": "four fast-scroll actions until confirmed stitched output; too few samples for a formal performance gate",
    }
    print(json.dumps(measurements, ensure_ascii=False, indent=2), flush=True)
    print("PASS: Windows visible synthetic longshot acceptance", flush=True)


if __name__ == "__main__":
    main()
