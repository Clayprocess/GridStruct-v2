# 每屏保留原生截图，控制器共享全局逻辑选区，避免混合 DPI 跨窗重采样。
import ctypes
from ctypes.wintypes import MSG
import time
from PySide6.QtWidgets import QApplication, QWidget, QLineEdit, QPlainTextEdit, QTextEdit
from PySide6.QtGui import QPainter, QPen, QColor, QCursor, QRegion, QKeyEvent
from PySide6.QtCore import Qt, QRect, QRectF, QPoint, QSize, Signal, QObject, QTimer, QEvent
from styles import tokens as T
from ui import floating_window_type, show_toast
from ui.motion import tween
from settings import get_settings
from annotate import shortcut_action, shortcut_tool
from .screen import ScreenManager, capture_virtual_desktop
from .snap import RegionDetector
from .trim import trimmed_selection
from .visual_grid import cell_pixels
from .size_editor import SizeEditor

_HANDLE = T.CAPTURE_HANDLE_SIZE
# 手柄比画出来的圆点多 3 px 可点范围，和 V1 一致。
_HANDLE_SLOP = 3
_EDGE_SLOP = 3
_RESIZE_CURSORS = (Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor, Qt.SizeHorCursor)
_MIN_SIZE = 4
_WASD = {Qt.Key_W: (0, -1), Qt.Key_A: (-1, 0), Qt.Key_S: (0, 1), Qt.Key_D: (1, 0)}
_ARROWS = {Qt.Key_Up: (0, -1), Qt.Key_Left: (-1, 0), Qt.Key_Down: (0, 1), Qt.Key_Right: (1, 0)}
# Qt 的 angleDelta 单位是 1/8 度，一档 15 度。
_WHEEL_TICK = 120
_DIM = QColor(*T.CAPTURE_MASK)


def _escape_pressed():
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)


class ScreenShotWindow(QObject):
    regionSelected = Signal(QRect)
    selectionChanged = Signal(QRect)
    actionRequested = Signal(str)
    cancelled = Signal()

    def __init__(self, screenshot, virtual_geo=None, keep_open=False, *, last_region=None, history=(), hotkeys=None):
        super().__init__()
        self._manager = ScreenManager.instance()
        self._shot = screenshot
        self._vg = screenshot.geometry
        self._keep_open = keep_open
        self._ended = False
        self._closed = False
        self._refreshing = False
        self._frozen = False
        self._guides = get_settings().value("capture_guides", False, type=bool)
        self._sel = QRect()
        self._last_region = last_region
        self._history = tuple(history)
        self._index = len(self._history)
        self._live = None
        self._hover_handle = None
        self._edge_wait = QTimer(self, singleShot=True, interval=350)
        self._edge_wait.timeout.connect(lambda: self.update(self._hover_region()))
        self._before_trim = None
        # _snap_rect 是吸附目标，_snap_shown 是正在画的框：切换元素时由旧框滑到新框。
        self._snap_rect = QRect()
        self._snap_shown = QRect()
        self._snap_pixels = self._shown_pixels = None
        self._snap_from = QRect()
        self._snap_emphasis = 0.0
        self._snap_at = 0.0
        self._expand_wait = QTimer(self, singleShot=True, interval=T.SNAP_EXPAND_DELAY)
        self._expand_wait.timeout.connect(self._reveal_parent)
        self._reveal_from = None
        self._snap_anim = tween(self, T.MOTION_SNAP)
        self._snap_anim.setStartValue(0.0)
        self._snap_anim.setEndValue(1.0)
        self._snap_anim.valueChanged.connect(self._snap_step)
        self._drag_mode = None
        self._drag_start = QPoint()
        self._replacement = QRect()
        self._wheel_delta = 0
        self._pending_snap = None  # 空框表示已按下，正在等待该点的控件。
        self._pending_pixels = None
        self._click_timer = QTimer(self, singleShot=True, interval=40, timerType=Qt.PreciseTimer)
        self._click_timer.timeout.connect(self._expire_click)
        self._sel_start = QRect()
        # Excel 的网格和裁剪框保留物理像素。分数 DPI 下，整数逻辑选区只够定位遮罩。
        self._grid = None
        self._cell_rect = QRect()
        self._cell_anchor = QRect()
        self.selection_pixels = None
        self._pixels_start = None
        self._pointer_pos, self._pointer_pixel, self._pointer_screen = self._manager.cursor_sample()
        self._windows = []
        self._keyboard_windows = []
        self._shift_alone = False
        self._size_editor = None
        self._hotkeys = hotkeys
        self._escape_id = None
        self._queued_move = None
        self._frame_timer = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self._frame_timer.timeout.connect(self._flush_move)
        self._pointer_timer = QTimer(self)
        self._pointer_timer.timeout.connect(self._poll_pointer)
        self._build_windows()
        QApplication.instance().installEventFilter(self)
        self._manager.changed.connect(self._screens_changed)

    @property
    def capture(self):
        return self._shot

    @property
    def browsing_history(self):
        return self._live is not None

    def dragging(self):
        """正在拖出、移动或调整选区（按下后选区已经变化）。同 PixPin，这时不显示工具条。"""
        if self._drag_mode == "replace":
            return bool(self._replacement)
        return self._drag_mode is not None and (self._sel != self._sel_start or self.selection_pixels != self._pixels_start)

    def _display_selection(self):
        # 重框预览不改已提交的选区，快捷键、裁剪、撤销始终读取同一份数据。
        return (self._replacement, None) if self._replacement else (self._sel, self.selection_pixels)

    def freeze_background(self):
        # 遮罩只负责冻结输入。跨屏设置 transient parent 会按 owner 屏 DPI 映射后续窗口，
        # 也会在 owner 尚未显示时把复用的工具条一起隐藏。
        for window in self._windows:
            window.setFocusPolicy(Qt.NoFocus)
            window.setAttribute(Qt.WA_ShowWithoutActivating)
            handle = window.windowHandle()
            handle.setFlag(Qt.WindowDoesNotAcceptFocus)
            handle.setTransientParent(None)
            window.lower()
        return tuple(self._windows)

    def _build_windows(self):
        self._screen_region = QRegion()
        for frame in self._shot.frames:
            self._screen_region |= QRegion(frame.geometry)
        self._windows = [_ScreenOverlay(self, frame) for frame in self._shot.frames]
        self._start_detector()

    def _start_detector(self):
        self._snap = RegionDetector(
            frames=self._shot.frames,
            ignored_hwnds={int(widget.winId()) for window in self._windows
                           for widget in (window, window.loupe)},
            only_window=get_settings().value("snap_only_window", False, type=bool))
        self._snap.regionDetected.connect(self._on_snap)

    def show(self):
        for window in self._windows:
            window.show()
        active = next((w for w in self._windows if w.frame.geometry.contains(self._pointer_pos)), self._windows[0])
        active.raise_()
        active.activateWindow()
        active.setFocus()
        if self._hotkeys is not None and self._escape_id is None:
            self._escape_id = self._hotkeys.register_escape(self._escape)
        if QApplication.platformName() == "windows":
            # Windows 可以拒绝前台切换，不能等第一条鼠标移动消息才开始吸附。
            self._detect_pointer()
            if self._hotkeys is not None and self._escape_id is None:
                self._escape_down = _escape_pressed()
                self._pointer_timer.start(16)
            else:
                self._pointer_timer.start(50)

    def _poll_pointer(self):
        if self._hotkeys is not None and self._escape_id is None:
            # 热键已被其他程序占用时只读按下沿，不抢注、不安装钩子。
            down = _escape_pressed()
            pressed, self._escape_down = down and not self._escape_down, down
            if pressed and self._owns_input(QApplication.activeWindow()):
                self._escape()
                return
        if self._refreshing or self._queued_move or self._drag_mode is not None or self._pending_snap is not None or self._sel:
            return
        sample = self._manager.cursor_sample()
        if sample[1] != self._pointer_pixel:
            self._move(sample, Qt.NoModifier)

    def _detect_pointer(self):
        self._snap.detect(self._pointer_pos, self._pointer_pixel, self._pointer_screen)

    def _owns_input(self, target):
        return (target is None or target in self._windows or target in self._keyboard_windows
                or any(target is w.loupe for w in self._windows))

    def _escape(self):
        # 全局热键先于 Qt 到达。菜单、尺寸框、对话框及其他业务窗口仍自行处理 Esc。
        target = QApplication.activePopupWidget() or QApplication.activeModalWidget() or QApplication.activeWindow()
        if not self._owns_input(target):
            QApplication.sendEvent(target.focusWidget() or target,
                                   QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        else:
            self.close()

    def _stop_input(self):
        self._pointer_timer.stop()
        self._clear_press()
        if self._escape_id is not None:
            self._hotkeys.release(self._escape_id)
            self._escape_id = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop_input()
        self._expand_wait.stop()
        self._snap_anim.stop()
        QApplication.instance().removeEventFilter(self)
        self._manager.changed.disconnect(self._screens_changed)
        self._snap.shutdown()
        for window in self._windows:
            window.loupe.close()
            window.close()
        self._windows.clear()
        if not self._ended:
            self._ended = True
            self.cancelled.emit()

    def _screens_changed(self):
        if self._closed or self._refreshing:
            return
        if self._frozen:
            self.close()
            self.cancelled.emit()
            return
        self._refreshing = True
        self._history = ()
        self._index = 0
        self._live = None
        self._pointer_pixel = None
        self._hover_handle = None
        self._before_trim = None
        self._sel = QRect()
        self._grid = None
        self.selection_pixels = None
        self._clear_press()
        self._replacement = QRect()
        self._snap_pixels = self._shown_pixels = None
        self._expand_wait.stop()
        self._reveal_from = None
        self._snap_anim.stop()
        self.selectionChanged.emit(QRect())
        self._snap.shutdown()
        for window in self._windows:
            window.loupe.hide()
            window.hide()
        # 等窗口隐藏消息送达桌面合成器，下一次抓图才不会包含旧遮罩。
        QTimer.singleShot(100, self._refresh_capture)

    def _refresh_capture(self):
        if self._closed:
            return
        try:
            shot = capture_virtual_desktop()
        except (RuntimeError, OSError) as error:
            print(f"[capture] screen refresh failed: {error}")
            self.close()
            return
        for window in self._windows:
            window.loupe.close()
            window.close()
        self._shot = shot
        self._vg = shot.geometry
        self._sel = QRect()
        self._snap_rect = QRect()
        self._snap_shown = QRect()
        self._drag_mode = None
        self._frozen = False
        self._pointer_pos, self._pointer_pixel, self._pointer_screen = self._manager.cursor_sample()
        self._build_windows()
        self._refreshing = False
        self.selectionChanged.emit(QRect())
        self.show()

    def update(self, region=None):
        for window in self._windows:
            if region is None:
                window.update()
            else:
                local = region.translated(-window.frame.geometry.topLeft())
                window.update(local.intersected(QRegion(window.rect())))

    def route_keyboard(self, window):
        self._keyboard_windows.append(window)
        window.set_undo_hint(trimming=True)

    def record(self):
        if self._sel.isEmpty() or self.dragging() or self._closed or self._frozen:
            return
        region, pixels = QRect(self._sel), self.selection_pixels
        self.close()
        QApplication.instance().record_flow.start_region(region, pixels)

    def eventFilter(self, watched, event):
        if (not self._frozen and not self._closed and isinstance(watched, QWidget)
                and watched.window() in self._windows + self._keyboard_windows):
            if watched in self._windows and event.type() in (QEvent.UngrabMouse, QEvent.WindowDeactivate):
                self._cancel_replacement()
            if event.type() == QEvent.KeyPress:
                editors = (QLineEdit, QTextEdit, QPlainTextEdit)
                if isinstance(watched, editors) or isinstance(watched.window().focusWidget(), editors):
                    return False
                # 同 PixPin 按 Shift 切换颜色格式；但 Shift 也用于 1:1、收边和录制，
                # 所以只在单独按下又松开、中间没有别的键或拖拽时才切换。
                if event.key() == Qt.Key_Shift:
                    self._shift_alone = self._shift_alone or not event.isAutoRepeat()
                    return True
                self._shift_alone = False
                # Tab 在 QWidget.event 中先于 keyPressEvent 遍历焦点，必须在这里拦截。
                if event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
                    return True
                if shortcut_tool(event) or shortcut_action(event) or event.key() in (
                        Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up,
                        Qt.Key_Down, *_WASD, Qt.Key_C, Qt.Key_R, Qt.Key_Z, Qt.Key_Comma, Qt.Key_Period):
                    self.key_press(event, watched.window())
                    return True
            elif event.type() == QEvent.KeyRelease and event.key() == Qt.Key_Shift and not event.isAutoRepeat():
                if self._shift_alone:
                    self._shift_alone = False
                    color_format = self._windows[0].loupe.cycle_color_format()
                    for window in self._windows[1:]:
                        window.loupe.set_color_format(color_format)
                return True
        return super().eventFilter(watched, event)

    def _on_snap(self, rect):
        if self._live is not None or self._sel or self._drag_mode is not None:
            return
        pixels = self._snap.pixels
        if self._pending_snap is not None:
            if (not self._pending_snap and pixels and pixels.contains(self._drag_pixel)
                    and self._snap.confirmed and self._snap.source != "window"):
                self._lock_snap(rect, pixels)
                if self._click_timer.isActive():
                    self._commit_click()
            return
        if rect != self._snap_rect or pixels != self._snap_pixels:
            self._show_snap(rect, animate=True, pixels=pixels, wheel=self._snap.wheel_transition)

    def _show_snap(self, rect, animate=False, pixels=None, *, wheel=False):
        """同 PixPin 的选框切换动画：换元素时旧框滑到新框；出现、消失和按下时直接到位。"""
        now = time.monotonic()
        old, new = self._shown_pixels or self._snap_shown, pixels or rect
        distance = max(abs(a - b) for a, b in zip(old.getCoords(), new.getCoords()))
        # 快扫相邻格不追尾；同点切层则从当前画面转向，不能用时间防抖吞掉反向操作。
        sweep = ((now - self._snap_at) * 1000 < T.SNAP_SWEEP_INTERVAL
                 and not (self._snap_pixels or self._snap_rect).intersects(new))
        self._snap_at = now if animate and rect else 0.0
        self._snap_rect = QRect(rect)
        self._snap_pixels = pixels
        self._expand_wait.stop()
        self._snap_anim.stop()
        if self._snap_anim.duration():
            self._snap_anim.setDuration(T.MOTION_SNAP_WHEEL if wheel else T.MOTION_SNAP)
        if self._reveal_from is not None:
            self.update(QRegion(self._snap_shown))
            self._reveal_from = None
        self._snap_emphasis = 0.0
        # 经过子元素之间的空隙时只推迟亮区扩张，按下仍取当前点的真实目标。
        if (animate and not wheel and pixels and self._shown_pixels and pixels.contains(self._shown_pixels)
                and self._snap.automatic_element):
            area = self._snap_shown.width() * self._snap_shown.height()
            if rect.width() * rect.height() >= max(2 * area, area + T.SNAP_EXPAND_MIN_AREA):
                self._expand_wait.start()
                return
        if animate and not sweep and self._snap_anim.duration() and old and new and distance > 2:
            # 大跨度只强调目标外沿，不让整个页面横穿屏幕。
            self._snap_from = QRect(old) if distance <= 160 else QRect()
            self._snap_anim.start()
            # Qt 的第一拍可能晚于下一次刷新，先推进 2 ms 让本轮重绘已有反馈。
            self._snap_anim.setCurrentTime(2)
        else:
            self._move_snap(rect, pixels)

    def _reveal_parent(self):
        if not self._snap_anim.duration():
            self._move_snap(self._snap_rect, self._snap_pixels)
            return
        self._reveal_from = self._shown_pixels
        self._snap_from = QRect()
        self._snap_anim.start()
        self._snap_anim.setCurrentTime(2)

    def _snap_step(self, t):
        if not self._snap_from:
            self._snap_emphasis = 1.0 - t
            self._move_snap(self._snap_rect, self._snap_pixels)
            if self._reveal_from is not None:
                self.update(QRegion(self._snap_rect))
                if t == 1:
                    self._reveal_from = None
            return
        # 在原生坐标插值，不能跨混合 DPI 屏幕直接插值逻辑外接框。
        target = self._snap_pixels or self._snap_rect
        rect = QRect(*(round(a + (b - a) * t) for a, b in zip(self._snap_from.getRect(), target.getRect())))
        if self._snap_pixels is not None:
            self._move_snap(self._manager.physical_rect_to_logical(rect), rect)
        else:
            self._move_snap(rect, None)

    def _move_snap(self, rect, pixels):
        # 吸附框内不压暗，框内外交换的区域都要重画。
        old, self._snap_shown = self._snap_shown, QRect(rect)
        previous, self._shown_pixels = self._shown_pixels, pixels
        self.update(self._changed_region(old, previous, rect, self._shown_pixels))

    def _project(self, rect, pixels, frame):
        # 保留屏外的边，避免把屏幕拼缝误作手柄或描边。
        return rect if pixels is None else self._manager.physical_rect_to_logical(pixels, frame.screen)

    def _changed_region(self, old, old_pixels, new, pixels):
        if len(self._windows) == 1 or old_pixels is None and pixels is None:
            return QRegion(old).xored(QRegion(new)) | self._border_region(old) | self._border_region(new)
        dirty = QRegion()
        for frame in self._shot.frames:
            a = self._project(old, old_pixels, frame)
            b = self._project(new, pixels, frame)
            dirty |= (QRegion(a).xored(QRegion(b)) | self._border_region(a) | self._border_region(b)) & QRegion(frame.geometry)
        return dirty

    @staticmethod
    def _border_region(rect):
        if rect.isNull():
            return QRegion()
        margin = _HANDLE // 2 + _HANDLE_SLOP + 2
        return QRegion(rect.adjusted(-margin, -margin, margin, margin)) - QRegion(rect.adjusted(margin, margin, -margin, -margin))

    def _selection_region(self, previous):
        return self._changed_region(*previous, *self._display_selection())

    def _hover_region(self):
        region = QRegion()
        for window in self._windows:
            region |= window.hover_region()
        return region

    @staticmethod
    def _clamp_position(rect, area):
        rect.moveLeft(max(area.left(), min(rect.left(), area.right() - rect.width() + 1)))
        rect.moveTop(max(area.top(), min(rect.top(), area.bottom() - rect.height() + 1)))

    def _select_pixels(self, pixels):
        self.selection_pixels = pixels
        self._sel = self._manager.physical_rect_to_logical(pixels)

    def _select_cells(self, rect):
        self._cell_rect = rect
        pixels = QRect()
        for frame in self._shot.frames:
            if rect.intersects(QRect(frame.physical_origin, frame.pixmap.size())):
                pixels = pixels.united(cell_pixels(frame, rect))
        self._select_pixels(pixels)

    def _edited_pixels(self, previous, original_pixels):
        if not self._grid or len(self._windows) > 1 or self._drag_mode == "move":
            delta = self._pointer_pixel - self._drag_pixel
            area = self._shot.pixel_bounds(self._vg)
            if self._drag_mode == "move":
                pixels = original_pixels.translated(delta)
                self._clamp_position(pixels, area)
                return pixels
            return self._resize_by_handle(original_pixels, self._drag_mode, delta.x(), delta.y()).intersected(area)
        pixels = self._manager.logical_rect_to_physical(self._sel)
        # 保留未移动的原生像素边。反复拉同一手柄时，对边不能因逻辑坐标取整而漂移。
        if self._sel.left() == previous.left():
            pixels.setLeft(original_pixels.left())
        if self._sel.right() == previous.right():
            pixels.setRight(original_pixels.right())
        if self._sel.top() == previous.top():
            pixels.setTop(original_pixels.top())
        if self._sel.bottom() == previous.bottom():
            pixels.setBottom(original_pixels.bottom())
        return pixels

    def _clear_press(self):
        self._discard_move()
        self._click_timer.stop()
        self._wheel_delta = 0
        self._pending_snap = self._pending_pixels = None

    def _expire_click(self):
        self._clear_press()
        self._snap.redetect(self._pointer_pos, self._pointer_pixel, self._pointer_screen)
        show_toast("未找到该位置的控件，请拖动框选")

    def _lock_snap(self, rect, pixels):
        self._pending_snap, self._pending_pixels = QRect(rect), pixels
        self._show_snap(rect, pixels=pixels)
        self._grid = self._snap.grid_at(self._drag_pixel)
        self._cell_anchor = self._grid.at(self._drag_pixel) if self._grid else QRect()

    def _commit_click(self):
        previous, dirty = (self._sel, self.selection_pixels), self._hover_region()
        self._snap.pause()
        self._sel, self.selection_pixels = self._pending_snap, self._pending_pixels
        if (self._grid and not self._click_free and
                (self.selection_pixels == self._cell_anchor if self.selection_pixels is not None else
                 self._sel == self._manager.physical_rect_to_logical(self._cell_anchor))):
            self._select_cells(self._cell_anchor)
        else:
            self._grid = None
        self._clear_press()
        self._show_snap(QRect())
        self._update_hover(self._pointer_pos, show_handles=False)
        self.update(dirty | self._selection_region(previous) | self._hover_region())
        self.selectionChanged.emit(QRect(self._sel))

    def _contains_selection(self, pos, pixel):
        return self.selection_pixels.contains(pixel) if self.selection_pixels is not None else self._sel.contains(pos)

    def _cancel_replacement(self):
        if self._drag_mode != "replace":
            return
        self._discard_move()
        self._drag_mode = None
        if self._replacement:
            previous, dirty = self._display_selection(), self._hover_region()
            self._replacement = QRect()
            self._update_hover(self._pointer_pos)
            self.update(dirty | self._selection_region(previous) | self._hover_region())
            self.selectionChanged.emit(QRect(self._sel))

    def mouse_press(self, event):
        if self._frozen or self._refreshing or event.button() != Qt.LeftButton:
            return
        self._cancel_replacement()
        if self._click_timer.isActive():
            self._snap.pause()
        self._clear_press()
        previous, dirty = (self._sel, self.selection_pixels), self._hover_region()
        # 按下尚未跨屏抓取鼠标，事件坐标可保留队列中的起点而不会被最新光标覆盖。
        sample = self._manager.event_sample(event.globalPosition())
        self._pointer_pos, self._pointer_pixel, self._pointer_screen = sample
        pos, point, _ = sample
        self._drag_start, self._drag_pixel = pos, point
        self._shift_alone = False
        if not self._sel.isNull() and self.size_tip()[0].contains(pos):
            self._edit_size()
            return
        handle = self._hit_handle(pos)
        if handle is not None:
            self._drag_mode = handle
            self._set_cursor(_RESIZE_CURSORS[handle % 4])
            if self._grid:
                # 拉手柄时先还原外扩前的边界，粗线和贴屏裁剪不能让对边逐次漂移。
                self._cell_anchor = self._cell_rect
        elif self._contains_selection(pos, point):
            self._drag_mode = "move"
            self._set_cursor(Qt.SizeAllCursor)
        elif self._sel:
            self._drag_mode = "replace"
        elif (rect := self._snap.press(*sample)) is not None:
            self._drag_mode = None
            if rect:
                self._lock_snap(rect, self._snap.pixels)
            else:
                self._pending_snap = QRect()
                self._grid = None
                self._show_snap(QRect())
        elif self._snap_pixels is None and self._snap_rect.contains(pos):
            self._lock_snap(self._snap_rect, None)
        else:
            self._drag_mode = "create"
            self._before_trim = None
            self._grid = None
            self.selection_pixels = None
            self._sel = QRect(pos, pos)
            self._show_snap(QRect())
        self._sel_start = QRect(self._sel)
        self._pixels_start = self.selection_pixels
        self.update(dirty | self._selection_region(previous) | self._hover_region())

    def _discard_move(self):
        self._frame_timer.stop()
        self._queued_move = None

    def queue_move(self, event):
        if self._frozen or self._refreshing or self._click_timer.isActive():
            return
        if self._pending_snap is not None:
            # 拖距越界不能被下一帧回到按下点的事件吞掉。
            self.mouse_move(event)
            return
        self._queued_move = event.globalPosition(), event.modifiers()
        if not self._frame_timer.isActive():
            # QWidget.screen() 会把共享屏幕包装归给遮罩，关窗后截图、录屏再取就已失效。
            screen = self._manager.screen_at(self._queued_move[0].toPoint())
            self._frame_timer.start(max(1, int(1000 / screen.refreshRate())))

    def _flush_move(self):
        if self._queued_move is not None:
            position, modifiers = self._queued_move
            self._discard_move()
            self._move(self._move_sample(position), modifiers)

    def _move_sample(self, position):
        # 跨屏 grab 可能仍沿用按下屏的 DPR，不能用它换算终点。
        if len(self._windows) > 1 or (QApplication.platformName() == "windows" and
                                    self._drag_mode is None and self._pending_snap is None):
            return self._manager.cursor_sample()
        return self._manager.event_sample(position)

    def mouse_move(self, event):
        if self._frozen or self._refreshing or self._click_timer.isActive():
            return
        self._move(self._move_sample(event.globalPosition()), event.modifiers())

    def _move(self, sample, modifiers):
        previous, dirty = self._display_selection(), self._hover_region()
        if self._expand_wait.isActive() and sample[1] != self._pointer_pixel:
            self._expand_wait.start()
        self._pointer_pos, self._pointer_pixel, self._pointer_screen = sample
        pos = self._pointer_pos
        self._pick_pixel()
        if self._pending_snap is not None:
            if (pos - self._drag_start).manhattanLength() < QApplication.startDragDistance():
                self.update(dirty | self._hover_region())
                return
            self._clear_press()
            self._snap.pause()
            self._show_snap(QRect())
            self._drag_mode = "cells" if self._grid else "create"
        if self._drag_mode is None:
            self._update_hover(pos)
            if self._sel.isNull():
                self._detect_pointer()
            self.update(dirty | self._hover_region())
            return
        dx, dy = pos.x() - self._drag_start.x(), pos.y() - self._drag_start.y()
        square = bool(modifiers & Qt.ShiftModifier)
        free = bool(modifiers & Qt.AltModifier)
        if self._drag_mode == "cells" and not free:
            last = self._grid.nearest(self._pointer_pixel)
            if last is None:
                # 无法证实同表时从首格自由延伸。保留原生终点，分数缩放取整可能漏掉最后一像素。
                self._cell_rect = QRect()
                anchor = self._cell_anchor.adjusted(-1, -1, 0, 0)
                self._select_pixels(anchor.united(QRect(self._pointer_pixel, self._pointer_pixel)))
            else:
                self._select_cells(self._grid.span(self._cell_anchor, last))
        elif self._drag_mode in ("create", "cells", "replace"):
            if self._drag_mode == "replace" and (pos - self._drag_start).manhattanLength() < QApplication.startDragDistance():
                if self._replacement:
                    self._replacement = QRect()
                    self.selectionChanged.emit(QRect(self._sel))
                self.update(dirty | self._selection_region(previous) | self._hover_region())
                return
            if square:
                # 同 PixPin：按住 Shift 锁定 1:1，以按下点为锚点。边长先按锚点到屏幕边缘的
                # 距离收住，否则末尾的 intersected 会把正方形裁成长方形。
                room_x = self._vg.right() - self._drag_start.x() if dx >= 0 else self._drag_start.x() - self._vg.left()
                room_y = self._vg.bottom() - self._drag_start.y() if dy >= 0 else self._drag_start.y() - self._vg.top()
                side = min(max(abs(dx), abs(dy)), room_x, room_y)
                pos = self._drag_start + QPoint(side if dx >= 0 else -side, side if dy >= 0 else -side)
            rect = QRect(self._drag_start, pos).normalized()
            if self._drag_mode == "replace":
                self._replacement = rect.intersected(self._vg)
                self.update(dirty | self._selection_region(previous) | self._hover_region())
                self.selectionChanged.emit(QRect(self._replacement))
                return
            self.selection_pixels = None
            self._sel = rect
        elif self._drag_mode == "move":
            self._sel = self._sel_start.translated(dx, dy)
            self._clamp_position(self._sel, self._vg)
            if self._pixels_start is not None:
                self._select_pixels(self._edited_pixels(self._sel_start, self._pixels_start))
        else:
            self._sel = self._resize_by_handle(self._sel_start, self._drag_mode, dx, dy)
            if self._pixels_start is not None:
                pixels = self._edited_pixels(self._sel_start, self._pixels_start)
                if square:
                    self._select_pixels(self._square_by_handle(pixels, self._shot.pixel_bounds(self._vg), self._drag_mode))
                elif self._grid and not free:
                    raw = self._cell_anchor.adjusted(
                        *(end - start for start, end in zip(self._pixels_start.getCoords(), pixels.getCoords())))
                    self._select_cells(self._grid.snap_edges(raw, self._drag_mode))
                else:
                    self._select_pixels(pixels)
            elif square:
                self._sel = self._square_by_handle(self._sel, self._vg, self._drag_mode)
        self._sel = self._sel.intersected(self._vg)
        self.update(dirty | self._selection_region(previous) | self._hover_region())
        self.selectionChanged.emit(QRect(self._sel))

    def mouse_release(self, event):
        if self._frozen or self._refreshing or event.button() != Qt.LeftButton:
            return
        if self._pending_snap is None and self._drag_mode is None:
            return
        self._discard_move()
        sample = self._move_sample(event.globalPosition())
        if (self._pending_snap is not None and
                (sample[0] - self._drag_start).manhattanLength() < QApplication.startDragDistance()):
            self._click_free = bool(event.modifiers() & Qt.AltModifier)
            if self._pending_snap:
                self._commit_click()
            else:
                self._click_timer.start()
            return
        # Qt 双击前先送一次完整的按下和松开。原地点击不能重算网格边线或解除吸附。
        stationary = (self._drag_mode not in (None, "create", "cells", "replace") and self._sel == self._sel_start
                      and sample[1] == self._drag_pixel)
        if not stationary:
            self._move(sample, event.modifiers())
        if self._drag_mode == "replace":
            rect = self._replacement
            if rect.width() < _MIN_SIZE or rect.height() < _MIN_SIZE:
                self._cancel_replacement()
                return
            self._drag_mode = None
            self._replacement = QRect()
            self._before_trim = None
            self._set_selection(rect)
            return
        previous, dirty = (self._sel, self.selection_pixels), self._hover_region()
        if not stationary and (event.modifiers() & (Qt.AltModifier | Qt.ShiftModifier) or self._drag_mode == "move"
                               or self.selection_pixels is None or (self._drag_mode == "cells" and not self._cell_rect)):
            self._grid = None  # 自由选区和移位后的选区，之后拉边角也不再对齐单元格
        created = self._drag_mode in ("create", "cells")
        self._drag_mode = None
        pos = self._pointer_pos
        if self._sel.width() < _MIN_SIZE or self._sel.height() < _MIN_SIZE:
            self._sel = QRect()
            self._before_trim = None
            self._grid = None
            self.selection_pixels = None
            self._snap.redetect(pos, self._pointer_pixel, self._pointer_screen)
        self._update_hover(pos, show_handles=not created)
        self.update(dirty | self._selection_region(previous) | self._hover_region())
        self.selectionChanged.emit(QRect(self._sel))

    def mouse_double_click(self, event):
        if self._click_timer.isActive():
            # Qt 用双击事件替代第二次按下。第一击尚未落框时，必须换到新请求再等松开。
            self.mouse_press(event)
            return
        if self._frozen or self._refreshing or event.button() != Qt.LeftButton or self._sel.isEmpty():
            return
        pos, pixel, _ = self._manager.event_sample(event.globalPosition())
        if self._hit_handle(pos) is not None:
            trimmed = trimmed_selection(self._shot, self._sel, self.selection_pixels, self._manager)
            if trimmed:
                self._before_trim = QRect(self._sel), self.selection_pixels, self._grid, self._cell_rect
                self._set_selection(*trimmed)
                self._update_hover(pos)
        elif self._contains_selection(pos, pixel):
            self._accept_selection()

    def can_undo_trim(self):
        return self._before_trim is not None and (self._drag_mode is None or
                                                  self._drag_mode == "replace" and not self._replacement)

    def undo_trim(self):
        if self.can_undo_trim():
            rect, pixels, grid, self._cell_rect = self._before_trim
            self._before_trim = None
            self._set_selection(rect, pixels, grid)

    def _accept_selection(self):
        if self._keep_open:
            self.actionRequested.emit("confirm")
        else:
            self.confirm()

    def confirm(self):
        if self._ended or self._closed or self._refreshing or self._sel.isEmpty():
            return False
        self._cancel_replacement()
        self._ended = True
        self._frozen = self._keep_open
        self._stop_input()
        self._snap.shutdown()
        for window in self._windows:
            window.loupe.hide()
        self.update()
        self.regionSelected.emit(QRect(self._sel))
        if not self._keep_open:
            self.close()
        return True

    def key_press(self, event, window):
        if self._frozen:
            # 交接前已入队的 Esc 也必须走标注窗口的退出确认。
            if event.key() == Qt.Key_Escape:
                self.actionRequested.emit("escape")
            return
        if self._refreshing:
            return
        key, modifiers = event.key(), event.modifiers()
        if key != Qt.Key_Escape:
            self._cancel_replacement()
            self._flush_move()
        if key == Qt.Key_Escape:
            # 框选阶段还没有标注，退出不会丢东西，不打断。
            self.close()
        elif key in (Qt.Key_Return, Qt.Key_Enter) and not self._sel.isNull():
            self._accept_selection()
        elif self._keep_open and not self._sel.isNull() and modifiers == Qt.ControlModifier and key == Qt.Key_C:
            self.actionRequested.emit("copy")
        elif key in (Qt.Key_Comma, Qt.Key_Period) and not modifiers:
            if self._drag_mode is None and self._pending_snap is None:
                self._browse(-1 if key == Qt.Key_Comma else 1)
        elif key == Qt.Key_C and not modifiers:
            self._copy_color()
        elif (key == Qt.Key_R and modifiers == Qt.ShiftModifier and self._keep_open
              and getattr(QApplication.instance(), "record_flow", None)):
            self.record()
        elif key == Qt.Key_R and not modifiers:
            if (self._last_region and self._sel.isEmpty() and self._drag_mode is None
                    and self._pending_snap is None and not event.isAutoRepeat()):
                self._repeat_region()
        elif key == Qt.Key_Z and modifiers == Qt.ControlModifier:
            self.undo_trim()
        elif key == Qt.Key_A and modifiers == Qt.ControlModifier:
            # 同 PixPin：Ctrl+A 选中鼠标所在屏幕，再按一次选中全部屏幕。
            screen = next(w.frame.geometry for w in self._windows if w.frame.geometry.contains(self._pointer_pos))
            self._before_trim = None
            self._set_selection(self._vg if self._sel == screen else screen)
        elif self._keep_open and not self._sel.isNull() and (action := shortcut_action(event)):
            if not event.isAutoRepeat() and not (action == "longshot" and self.browsing_history):
                self.actionRequested.emit(action)
        elif self._keep_open and not self._sel.isNull() and (tool := shortcut_tool(event)):
            if not event.isAutoRepeat():
                self.actionRequested.emit(f"tool:{tool}")
        elif key in _WASD or key in _ARROWS:
            if self._drag_mode is not None or self._pending_snap is not None:
                return
            if self._sel.isNull():
                if key in _WASD and not modifiers:
                    dirty = self._hover_region()
                    self._pointer_pos, self._pointer_pixel, self._pointer_screen = self._manager.step_cursor(
                        self._pointer_pos, QPoint(*_WASD[key]))
                    self._pick_pixel()
                    self._detect_pointer()
                    self.update(dirty | self._hover_region())
                return
            expand = Qt.AltModifier if key in _WASD else Qt.ControlModifier
            if modifiers in (Qt.NoModifier, Qt.ShiftModifier, expand):
                self._nudge(*(_WASD if key in _WASD else _ARROWS)[key], modifiers)

    def _pick_pixel(self):
        pos = self._pointer_pos
        for window in self._windows:
            if window.frame.geometry.contains(pos):
                window.loupe.pick(pos - window.frame.geometry.topLeft(), pos, physical=self._pointer_pixel)
            else:
                window.loupe.hide()

    def _nudge(self, dx, dy, modifiers):
        # 从实际裁剪像素出发，避免分数缩放下每次移动产生舍入误差。
        # 跨屏逻辑框在不同缩放下可能对应错开的两块像素。合成外接矩形会多截邻屏内容。
        logical_only = self.selection_pixels is None and sum(
            frame.geometry.intersects(self._sel) for frame in self._shot.frames) > 1
        rect = QRect(self._sel) if logical_only else self._shot.pixel_bounds(self._sel, self.selection_pixels)
        area = self._vg if logical_only else self._shot.pixel_bounds(self._vg)
        if modifiers:
            sign = -1 if modifiers == Qt.ShiftModifier else 1
            rect.adjust(min(dx, 0) * sign, min(dy, 0) * sign, max(dx, 0) * sign, max(dy, 0) * sign)
            rect = rect.intersected(area)
        else:
            rect.translate(dx, dy)
            self._clamp_position(rect, area)
        logical = rect if logical_only else self._manager.physical_rect_to_logical(rect)
        if logical.width() >= _MIN_SIZE and logical.height() >= _MIN_SIZE:
            self._set_selection(logical, None if logical_only else rect)

    def _browse(self, delta):
        index = self._index + delta
        if not 0 <= index <= len(self._history):
            return
        if self._index == len(self._history):
            self._live = self._shot, QRect(self._sel), self.selection_pixels
            # 历史像素不能吸附当前桌面上的窗口。
            self._snap.shutdown()
        self._index = index
        if index == len(self._history):
            self._shot, rect, pixels = self._live
            self._live = None
            self._start_detector()
        else:
            self._shot, rect, pixels = self._history[index]
        for window, frame in zip(self._windows, self._shot.frames):
            window.frame = frame
            window.loupe.set_source(frame.pixmap)
        self._before_trim = None
        self._set_selection(QRect(rect), pixels)
        if not self.browsing_history and self._sel.isNull():
            self._snap.redetect(self._pointer_pos, self._pointer_pixel, self._pointer_screen)
        self._set_hover_handle(None)
        self.update()

    def _repeat_region(self):
        last, pixels = self._last_region
        rect = (self._screen_region & QRegion(last)).boundingRect()
        if rect.width() < _MIN_SIZE or rect.height() < _MIN_SIZE:
            # 原屏已拔掉或选区落入屏幕间隙，尽量保留尺寸，移到最近的屏幕内。
            screen = self._manager.screen_at(last.center())
            area = next(f.geometry for f in self._shot.frames if f.screen == screen)
            rect = QRect(last.topLeft(), last.size().boundedTo(area.size()))
            self._clamp_position(rect, area)
            pixels = None
        elif pixels is not None:
            visible = QRect()
            for frame in self._shot.frames:
                visible = visible.united(pixels.intersected(QRect(frame.physical_origin, frame.pixmap.size())))
            pixels = visible if self._manager.physical_rect_to_logical(visible) == rect else None
        self._set_selection(rect, pixels)

    def _set_selection(self, rect, pixels=None, grid=None):
        self._clear_press()
        previous, dirty = (self._sel, self.selection_pixels), self._hover_region()
        self._grid = grid
        self.selection_pixels = pixels
        self._sel = rect.intersected(self._vg)
        self._update_hover(self._pointer_pos)
        self._show_snap(QRect())
        self.update(dirty | self._selection_region(previous) | self._hover_region())
        self.selectionChanged.emit(QRect(self._sel))

    def size_tip(self):
        """尺寸提示的全局矩形和文字。"""
        rect, pixels = self._display_selection()
        size = self._shot.pixel_size(rect, pixels)
        text = f"{size.width()} × {size.height()} px"
        if self.browsing_history:
            text += f" · 历史 {self._index + 1}/{len(self._history)} · 按 . 前进"
        if self._hover_handle is not None and self._drag_mode is None and not self._edge_wait.isActive():
            text += " · 双击去白边"
        fm = self._windows[0].fontMetrics()
        width, height = fm.horizontalAdvance(text) + 16, fm.height() + 10
        # 同 PixPin：尺寸固定在选区左上角上方，才点得到；上方放不下就放进选区内侧。
        area = next((w.frame.geometry for w in self._windows if w.frame.geometry.contains(rect.topLeft())), self._vg)
        top = rect.top() - height - 6
        if top < area.top():
            top = rect.top() + 6
        left = min(rect.left(), area.right() - width + 1)
        return QRect(left, top, width, height), text

    def _edit_size(self):
        tip = self.size_tip()[0]
        self._size_editor = SizeEditor(self._shot.pixel_size(self._sel, self.selection_pixels), self._resize_to)
        self._size_editor.show_at(tip.topLeft())

    def _resize_to(self, pixels):
        screen = self._manager.screen_at(self._sel.topLeft())
        frame = next(f for f in self._shot.frames if f.screen == screen)
        if self.selection_pixels is not None:
            minimum = round(_MIN_SIZE * frame.pixmap.devicePixelRatio())
            rect = QRect(self.selection_pixels.topLeft(), pixels.expandedTo(QSize(minimum, minimum)))
            self._set_selection(self._manager.physical_rect_to_logical(rect), rect)
            return
        # 普通选区用左上角所在屏幕的缩放率把输入尺寸换回逻辑像素。
        dpr = frame.pixmap.width() / frame.geometry.width()
        size = QSize(max(_MIN_SIZE, round(pixels.width() / dpr)), max(_MIN_SIZE, round(pixels.height() / dpr)))
        self._set_selection(QRect(self._sel.topLeft(), size))

    def _copy_color(self):
        # 同 PixPin：按 C 按当前格式复制鼠标处的颜色并结束截图。
        window = next(w for w in self._windows if w.frame.geometry.contains(self._pointer_pos))
        self._pick_pixel()
        text = window.loupe.color_text
        QApplication.clipboard().setText(text)
        self.close()
        show_toast(f"已复制 {text}")

    def wheel(self, event):
        delta = event.angleDelta().y()
        if not delta or self._sel or self._drag_mode is not None or self._pending_snap is not None:
            return
        self._flush_move()
        if delta * self._wheel_delta < 0:
            self._wheel_delta = 0
        self._wheel_delta += delta
        steps = int(self._wheel_delta / _WHEEL_TICK)
        if steps:
            self._wheel_delta -= steps * _WHEEL_TICK
            self._snap.step_level(steps)

    def _handles(self, frame=None):
        """8 手柄：返回 [(index, QRect)]，index 0..7 从左上顺时针。"""
        s = self._project(self._sel, self.selection_pixels, frame) if frame else self._sel
        if s.isNull():
            return []
        x, y, w, h = s.x(), s.y(), s.width(), s.height()
        hw = _HANDLE // 2
        pts = [
            (x, y), (x + w // 2, y), (x + w, y),
            (x + w, y + h // 2), (x + w, y + h),
            (x + w // 2, y + h), (x, y + h), (x, y + h // 2),
        ]
        skip = set()
        if w < T.CAPTURE_EDGE_HANDLE_MIN:
            skip |= {1, 5}
        if h < T.CAPTURE_EDGE_HANDLE_MIN:
            skip |= {3, 7}
        return [(i, QRect(px - hw, py - hw, _HANDLE, _HANDLE))
                for i, (px, py) in enumerate(pts) if i not in skip]

    def _hit_handle(self, p: QPoint):
        frame = next((f for f in self._shot.frames if f.geometry.contains(p)), None)
        for i, r in self._handles(frame):
            if r.adjusted(-_HANDLE_SLOP, -_HANDLE_SLOP, _HANDLE_SLOP, _HANDLE_SLOP).contains(p):
                return i
        # 外描边也必须接住双击的第一次按下，否则会从框外开始新建选区。
        s = self._project(self._sel, self.selection_pixels, frame) if frame else self._sel
        d = _EDGE_SLOP
        if not s.isEmpty() and s.adjusted(-d, -d, d, d).contains(p):
            if p.y() < s.top() + d:
                return 1
            if p.y() > s.bottom() - d:
                return 5
            if p.x() < s.left() + d:
                return 7
            if p.x() > s.right() - d:
                return 3
        return None

    def _set_cursor(self, cursor):
        for window in self._windows:
            window.setCursor(QCursor(cursor))

    def _update_hover(self, pos, *, show_handles=True):
        handle = self._hit_handle(pos)
        if not self._sel.isNull() and self.size_tip()[0].contains(pos):
            handle = None
            cursor = Qt.PointingHandCursor
        elif handle is not None:
            cursor = _RESIZE_CURSORS[handle % 4]
        else:
            cursor = Qt.SizeAllCursor if self._contains_selection(pos, self._pointer_pixel) else Qt.CrossCursor
        self._set_cursor(cursor)
        self._set_hover_handle(handle if show_handles else None)

    def _set_hover_handle(self, handle):
        if (self._hover_handle is None) != (handle is None):
            self.update(self._selection_region((self._sel, self.selection_pixels)) | self._hover_region())
            if handle is not None:
                self._edge_wait.start()
            else:
                self._edge_wait.stop()
        self._hover_handle = handle

    @staticmethod
    def _square_by_handle(s, area, h):
        # 以拖动手柄对面的角或边为锚点补成正方形；拖边时以该边的长度为准。
        side = s.height() if h in (1, 5) else s.width() if h in (3, 7) else max(s.width(), s.height())
        # 同框选：按锚点到屏幕边缘的距离限边长，免得随后的裁剪破坏 1:1。
        side = min(side,
                   s.right() - area.left() + 1 if h in (0, 6, 7) else area.right() - s.left() + 1,
                   s.bottom() - area.top() + 1 if h in (0, 1, 2) else area.bottom() - s.top() + 1)
        left = s.right() - side + 1 if h in (0, 6, 7) else s.left()
        top = s.bottom() - side + 1 if h in (0, 1, 2) else s.top()
        return QRect(left, top, side, side)

    def _resize_by_handle(self, s: QRect, h: int, dx: int, dy: int):
        x, y, w, hh = s.x(), s.y(), s.width(), s.height()
        # 0 左上 1 上 2 右上 3 右 4 右下 5 下 6 左下 7 左
        if h in (0, 6, 7):
            x += dx; w -= dx
        if h in (2, 3, 4):
            w += dx
        if h in (0, 1, 2):
            y += dy; hh -= dy
        if h in (4, 5, 6):
            hh += dy
        if w < _MIN_SIZE:
            w = _MIN_SIZE
        if hh < _MIN_SIZE:
            hh = _MIN_SIZE
        return QRect(x, y, w, hh).normalized()


class _ScreenOverlay(QWidget):
    def __init__(self, controller, frame):
        super().__init__()
        self.controller = controller
        self.frame = frame
        self.setWindowTitle("GridStruct-V2 截图选区")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(QCursor(Qt.CrossCursor))
        self.setScreen(frame.screen)
        self.setGeometry(frame.geometry)
        from annotate import PipettePopup
        hint = "Shift 切换颜色格式 · C 复制颜色"
        if controller._keep_open:
            hint += " · Ctrl+C 复制截图"
        if controller._last_region:
            hint += " · 未框选时 R 复用上次选区"
        self.loupe = PipettePopup(frame.pixmap, hint=hint, origin=frame.physical_origin)

    def nativeEvent(self, kind, message):
        if self.controller._frozen and kind == b"windows_generic_MSG" and MSG.from_address(int(message)).message == 0x21:
            return True, 4  # WM_MOUSEACTIVATE → MA_NOACTIVATEANDEAT，不提层，也不把点击交给桌面。
        return super().nativeEvent(kind, message)

    def hover_region(self):
        c = self.controller
        region = QRegion()
        if not c._sel.isNull():
            region |= QRegion(c.size_tip()[0].adjusted(-1, -1, 1, 1)).intersected(QRegion(self.frame.geometry))
        if not c._guides:
            return region
        geo = self.frame.geometry
        center = c._display_selection()[0].center() if c._sel else c._pointer_pos
        x, y = center.x(), center.y()
        return region | (QRegion(QRect(x - 1, geo.top(), 3, geo.height())) | QRegion(QRect(geo.left(), y - 1, geo.width(), 3))).intersected(QRegion(geo))

    def paintEvent(self, event):
        c = self.controller
        offset = self.frame.geometry.topLeft()
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self.frame.pixmap)
            # 同 V1/PixPin：选区和悬停吸附到的元素都不压暗。
            selection, pixels = c._display_selection() if c._sel else (c._snap_shown, c._shown_pixels)
            painter.save()
            if pixels is not None:
                # 直接在本屏原生像素空间挖洞，整数逻辑外接框只用于布局。
                scale = self.frame.pixmap.devicePixelRatio()
                painter.scale(1 / scale, 1 / scale)
                bounds = self.frame.pixmap.rect()
                lit = pixels.translated(-self.frame.physical_origin)
            else:
                scale = 1
                bounds = self.rect()
                lit = selection.translated(-offset)
            painter.setClipRegion(QRegion(bounds) - QRegion(lit))
            painter.fillRect(bounds, _DIM)
            painter.setClipping(False)
            if c._reveal_from is not None:
                previous = c._reveal_from.translated(-self.frame.physical_origin)
                painter.setOpacity(c._snap_emphasis)
                for part in QRegion(lit) - QRegion(previous):
                    painter.fillRect(part, _DIM)
                painter.setOpacity(1)
            if not lit.isNull():
                # 保留不同阶段的线宽，描边始终在内容外侧。
                preview = c._sel.isNull() or c._drag_mode == "create" or bool(c._replacement)
                if preview:
                    width = round(T.CAPTURE_PREVIEW_LINE_WIDTH * scale * (1 + c._snap_emphasis))
                    for part in QRegion(lit.adjusted(-width, -width, width, width)) - QRegion(lit):
                        painter.fillRect(part, QColor(T.IMAGE_EDGE_COLOR))
                else:
                    half = T.CAPTURE_LINE_WIDTH * scale / 2
                    border = QPen(QColor(T.IMAGE_EDGE_COLOR), half * 2)
                    border.setJoinStyle(Qt.MiterJoin)
                    painter.setRenderHint(QPainter.Antialiasing)
                    painter.setPen(border)
                    painter.setClipRegion(QRegion(bounds) - QRegion(lit))
                    painter.drawRect(QRectF(lit).adjusted(-half, -half, half, half))
                    painter.setClipping(False)
            painter.restore()
            if not c._sel.isNull() and not c._frozen:
                if (isinstance(c._drag_mode, int) or c._drag_mode == "move"
                        or c._drag_mode is None and c._hover_handle is not None):
                    # 边中点仍可拖动，视觉上仅标四角。
                    for index, handle in c._handles(self.frame):
                        if index % 2:
                            continue
                        circle = QRectF(handle.translated(-offset)).adjusted(1, 1, -1, -1)
                        painter.setPen(Qt.NoPen)
                        painter.setBrush(QColor(T.GEMINI_METRICS["shadow"]))
                        painter.drawEllipse(circle.translated(0, T.SHADOW_OFFSET))
                        painter.setPen(QPen(QColor(T.CAPTURE_HANDLE_RING), T.GEMINI_METRICS["ring"]))
                        painter.setBrush(QColor(T.CAPTURE_ACCENT))
                        painter.drawEllipse(circle)
                painter.setPen(Qt.NoPen)
                painter.setRenderHint(QPainter.Antialiasing, False)
                tip, text = c.size_tip()
                tip.translate(-offset)
                if tip.intersects(self.rect()):
                    painter.setBrush(QColor(*T.CAPTURE_TIP))
                    painter.drawRoundedRect(tip, 6, 6)
                    painter.setPen(QColor(T.DARK["foreground"]))
                    painter.drawText(tip, Qt.AlignCenter, text)
            if c._guides and not c._frozen:
                center = (selection.center() if c._sel else c._pointer_pos) - offset
                painter.setPen(QPen(QColor(*T.CAPTURE_GUIDE), 1, Qt.DashLine))
                painter.drawLine(center.x(), 0, center.x(), self.height())
                painter.drawLine(0, center.y(), self.width(), center.y())

    def closeEvent(self, event):
        if not self.controller._closed and not self.controller._refreshing:
            self.controller.close()
        super().closeEvent(event)

    def mousePressEvent(self, event):
        self.controller.mouse_press(event)

    def mouseMoveEvent(self, event):
        if not self.loupe.isVisible():
            # 离开工具条回到遮罩，第一帧立即恢复放大镜。
            self.controller.mouse_move(event)
        else:
            self.controller.queue_move(event)

    def mouseReleaseEvent(self, event):
        self.controller.mouse_release(event)

    def mouseDoubleClickEvent(self, event):
        self.controller.mouse_double_click(event)

    def leaveEvent(self, event):
        # 鼠标移到工具条、工具菜单、选项面板等其他窗口上时，遮罩收不到移动事件，
        # 放大镜会停在离开前的位置；同 PixPin，离开遮罩就收起，回来时由 mouse_move 再显示。
        self.controller._discard_move()
        self.loupe.hide()
        self.controller._set_hover_handle(None)
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        self.controller.key_press(event, self)

    def wheelEvent(self, event):
        self.controller.wheel(event)
