"""长截图门面。只管理框选/浮窗生命周期和向标注窗口交付的坐标。"""

from PySide6.QtCore import QObject, QRect, Signal
from PySide6.QtGui import QPixmap

from styles import tokens as T
from ui import ask_confirmation, show_message
from .longshot_canvas import MAX_STITCH_LENGTH as MAX_STITCH_LENGTH
from .longshot_engine import EngineState, LongShotEngine
from .longshot_platform import exclude_window_from_capture
from .longshot_ui import LongShotBar, _LongShotMask, _TailHandle
from .screen import ScreenManager, capture_virtual_desktop


class LongShotFlow(QObject):
    controlsShown = Signal()
    closed = Signal()

    def __init__(self, app, on_done):
        super().__init__(app)
        self._app, self._on_done = app, on_done
        self._manager = ScreenManager.instance()
        self._manager.changed.connect(self._screens_changed)
        self._win = self._bar = self._handle = None
        self._masks = []
        self.region, self.region_pixels = QRect(), None
        self.engine = LongShotEngine(self._manager, self)
        self.engine.snapshotChanged.connect(self._render)
        self.engine.previewUpdated.connect(self._preview)
        self.engine.finalized.connect(self._deliver)
        self.engine.errorOccurred.connect(self._error)

    @property
    def is_active(self):
        return self._win is not None or self._bar is not None

    def start(self):
        if self.is_active:
            return
        from .overlay import ScreenShotWindow
        try:
            capture = capture_virtual_desktop()
        except (OSError, RuntimeError) as exc:
            self._error('无法开始长截图', str(exc))
            return
        self._win = ScreenShotWindow(capture)
        self._win.regionSelected.connect(self._selected)
        self._win.cancelled.connect(self.cancel)
        self._win.show()

    def _selected(self, rect):
        window, self._win = self._win, None
        capture, pixels = window.capture, window.selection_pixels
        window.close()
        self.start_region(capture, rect, pixels)

    def start_region(self, capture, rect, physical_rect=None):
        if self.is_active:
            return
        self.region, self.region_pixels = QRect(rect), physical_rect
        self._bar = bar = LongShotBar()
        bar.finished.connect(self.engine.finish)
        bar.closing.connect(self._closing)
        bar.toggled.connect(self._toggle)
        bar.undo.clicked.connect(self.engine.undo_tail)
        bar.mode.clicked.connect(lambda: self.engine.set_mode(True))
        bar.manual.clicked.connect(lambda: self.engine.set_mode(False))
        bar.direction.clicked.connect(self.engine.set_direction)
        self._masks = [_LongShotMask(screen, rect) for screen in self._manager.screens]
        for window in [*self._masks, bar]:
            window.show()
            if not exclude_window_from_capture(int(window.winId())):
                self._error('无法开始长截图', '无法隐藏长截图控制条，请检查系统版本是否支持长截图。')
                return
        self._place()
        self.engine.manager = self._manager
        self.engine.start_session(capture, rect, physical_rect, bar.geometry, self._mask_hwnd,
                                  lambda: int(bar.winId()), bar.preview_size())
        if self.is_active:
            self.controlsShown.emit()

    def _mask_hwnd(self, point):
        return next((int(m.winId()) for m in self._masks if m.geometry().contains(point)), 0)

    def _place(self):
        screen = self._manager.screen_at(self.region.center()) or self._app.primaryScreen()
        self._bar.place_near(self.region, screen.availableGeometry())

    def _toggle(self):
        state = self.engine.snapshot
        if state.state == EngineState.CAPTURING:
            self.engine.pause_for_user()
        else:
            self.engine.resume()

    def _preview(self, image):
        self._bar.set_preview_image(image)

    def _render(self, snapshot):
        self._bar.apply_snapshot(snapshot)
        e = self.engine
        if self.region != e.region:
            self.region = QRect(e.region)
            for mask in self._masks:
                mask.set_region(self.region)
        if not snapshot.can_resize:
            if self._handle:
                self._handle.close()
                self._handle = None
                for mask in self._masks:
                    mask.set_region(self.region)
            return
        if not self._handle:
            full = QRect(self.region)
            full.setBottom(e.tail_geometry.bottom())
            if self._bar.geometry().intersects(full):
                self._bar.place_near(full, e.tail_screen.availableGeometry())
            overlap = self._bar.geometry().intersected(full)
            self._bottom = e.tail_geometry.bottom() if overlap.isEmpty() else overlap.top()-T.SPACE_2
            if self._bottom <= self.region.bottom():
                return
            handle = _TailHandle(e.tail_screen)
            handle.pressed.connect(e.pause_for_user)
            handle.dragged.connect(self._drag)
            handle.show()
            if not exclude_window_from_capture(int(handle.winId())):
                handle.close()
                return
            self._handle = handle
        rect = e.tail_region(snapshot.extra_rows)
        self._handle.place(rect, e.tail_geometry)
        for mask in self._masks:
            mask.set_region(rect)

    def _drag(self, bottom, final):
        e = self.engine
        bottom = min(bottom, self._bottom)
        rows = round((bottom+1-e.tail_geometry.top())*e.dpr)-e.tail_origin
        if bottom >= e.tail_geometry.bottom():
            rows = e.tail_space
        self.engine.update_tail_drag(0 if bottom <= self.region.bottom() else rows, final)

    def _screens_changed(self):
        if self._bar:
            self.engine.on_layout_changed()
            for mask in self._masks:
                mask.close()
            self._masks.clear()
            self._place()

    def _error(self, title, message):
        self.cancel()
        show_message(None, title, message)

    def _deliver(self, image, region, physical):
        self.region, self.region_pixels = region, physical
        self.cancel()
        self._on_done(QPixmap.fromImage(image))

    def request_cancel(self):
        if self._bar:
            self._bar.close()
        else:
            self.cancel()

    def _closing(self, event):
        if not self._bar:
            return
        s = self.engine.snapshot
        if s.state == EngineState.FINISHING:
            event.ignore()
            return
        if s.size_px[int(not s.horizontal)] >= 3 * (s.viewport_range[1] - s.viewport_range[0]):
            self.engine.pause()
            if not ask_confirmation(self._bar, "取消长截图", "放弃已拼接的内容？",
                                    confirm_text="放弃", cancel_text="返回", destructive=True):
                event.ignore()
                return
        self.cancel()

    def cancel(self):
        if not self.is_active:
            return
        self.engine.cancel()
        windows = [self._win, self._bar, self._handle, *self._masks]
        self._win = self._bar = self._handle = None
        self._masks.clear()
        for window in windows:
            if window:
                window.close()
        self.closed.emit()
