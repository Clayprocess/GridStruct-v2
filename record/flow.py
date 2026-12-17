"""选区 → 倒计时 → 录制 → 预览。每次会话独占一个临时目录。"""
from datetime import datetime
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QKeyEvent, QShortcut
from PySide6.QtWidgets import QApplication

from capture import ScreenManager, ScreenShotWindow, capture_virtual_desktop
from ui import show_message, show_toast
from .bar import Boundary, RecordBar, ScreenPicker, clock_text, screen_choices
from .capture import Recorder, capture_regions, exclude
from .preview import Preview


class RecordFlow(QObject):
    beforeCapture = Signal()

    def __init__(self, app, keys):
        super().__init__(app)
        self.keys = keys
        self.copied_folders = []
        app.aboutToQuit.connect(self._clean_copies)
        self.escape = None
        self.selector = self.picker = self.bar = self.preview = self.recorder = self.folder = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    @property
    def idle(self):
        return not (self.selector or self.bar or self.recorder or self.preview)

    def start(self):
        if not self.idle or QApplication.activeModalWidget():
            return
        self.beforeCapture.emit()
        try:
            self.selector = ScreenShotWindow(capture_virtual_desktop())
        except (RuntimeError, OSError) as exc:
            show_message(None, "无法选择录制区域", str(exc))
            return
        self.selector.cancelled.connect(self._drop_selector)
        self.selector.selectionChanged.connect(self._selected)
        self.selector.regionSelected.connect(self._accept)
        self.selector.show()
        self.picker = ScreenPicker()
        self.picker.selected.connect(self._pick_screen)
        self.picker.show()

    def _pick_screen(self, region):
        self.selector.close()
        self.start_region(region)

    def _drop_selector(self):
        self.picker.close()
        self.picker = self.selector = None

    def _selected(self, rect):
        if self.selector.dragging():
            self.picker.hide()
        elif not rect.isEmpty():
            self.selector.confirm()

    def _accept(self, rect):
        pixels = self.selector.selection_pixels
        self.selector.close()
        self._drop_selector()
        self.start_region(rect, pixels)

    def start_region(self, region, pixels=None):
        if not self.idle:
            return
        manager = ScreenManager.instance()
        self.rect, self.parts = capture_regions(manager, region, pixels)
        if min(self.rect.width(), self.rect.height()) < 48:
            show_toast("录制区域的宽和高至少需要 48 像素")
            return
        try:
            self.bar = RecordBar()
        except OSError as exc:
            show_message(None, "无法读取录制设置", str(exc))
            return
        self.border = Boundary()
        self._place(region)
        self.border.show()
        self.bar.show()
        try:
            exclude(self.border)
            exclude(self.bar)
        except OSError:
            self.cancel()
            show_message(None, "无法开始录制", "无法隐藏录制控件。\n请检查 Windows 显示设置。")
            return
        self.bar.dismissed.connect(self._dismissed)
        self.bar.cancel.clicked.connect(self.cancel)
        self.bar.start.clicked.connect(self.begin)
        self.bar.fullscreen.pressed.connect(self.timer.stop)
        # 按住时暂停，拖出按钮松开也要恢复倒计时。
        self.bar.fullscreen.released.connect(self.timer.start)
        self.bar.fullscreen.clicked.connect(self._choose_screen)
        self.bar.screen_menu.aboutToHide.connect(self._countdown)
        self.bar.pause.clicked.connect(self.toggle)
        self.bar.stop.clicked.connect(self.stop)
        # Space 和 Enter 仅在控制条获得焦点时生效，不能截走其他应用的文字输入。
        for key, action in ((Qt.Key_Space, self.toggle), (Qt.Key_Return, self._enter),
                            (Qt.Key_Enter, self._enter)):
            QShortcut(key, self.bar, action).setAutoRepeat(False)
        self.escape = self.keys.register_escape(self._escape)
        if self.escape is None:
            QShortcut(Qt.Key_Escape, self.bar, self._escape)
        self.bar.activateWindow()
        self._countdown()

    def _place(self, region):
        self.region = region
        self.screen = ScreenManager.instance().screen_at(region.center()).availableGeometry()
        self.border.place(region)
        self.bar.place(region, self.screen)

    def _countdown(self):
        self.remaining = 3
        self.bar.clock.setText("3")
        self.timer.start(1000)

    def _choose_screen(self):
        self.timer.stop()
        manager = ScreenManager.instance()
        if len(manager.screens) == 1:
            self._fullscreen(manager.screen_at(self.region.center()).geometry())
            return
        menu = self.bar.screen_menu
        menu.clear()
        for label, tip, rect in screen_choices():
            action = menu.addAction(label)
            action.setToolTip(tip)
            action.triggered.connect(lambda checked=False, area=rect: self._fullscreen(area))
        button = self.bar.fullscreen
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    def _fullscreen(self, region):
        self.rect, self.parts = capture_regions(ScreenManager.instance(), region, None)
        self._place(region)
        self._countdown()

    def _escape(self):
        # WM_HOTKEY 先于 Qt 收到 Esc。交回焦点控件，让快捷键录入先撤销，再由设置窗口处理。
        transient = QApplication.activePopupWidget() or QApplication.activeModalWidget()
        if transient is not None:
            QApplication.sendEvent(transient.focusWidget() or transient,
                                   QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        else:
            self.cancel()

    def _enter(self):
        if self.recorder:
            self.stop()
        else:
            self.begin()

    def _dismissed(self):
        if self.bar:
            self.cancel()

    def _tick(self):
        if self.recorder:
            self.bar.clock.setText(clock_text(self.recorder.duration))
        else:
            self.remaining -= 1
            if self.remaining:
                self.bar.clock.setText(str(self.remaining))
            else:
                self.begin()

    def _clean_copies(self):
        pending = []
        for folder in self.copied_folders:
            try:
                folder.cleanup()
            except OSError:
                # 接收方可能仍占用文件，留到下次录制或退出时重试。
                logging.warning("无法清理上次复制的录制文件", exc_info=True)
                pending.append(folder)
        self.copied_folders = pending

    def begin(self):
        self._clean_copies()
        try:
            self.folder = TemporaryDirectory(prefix="gridstruct-record-")
        except OSError as exc:
            self.cancel()
            show_message(None, "无法创建录制文件", str(exc))
            return
        self.path = Path(self.folder.name) / datetime.now().strftime("GridStruct-%Y%m%d-%H%M%S.mp4")
        self.bar.clock.setText("00:00")
        self.bar.start.hide()
        self.bar.fullscreen.hide()
        self.bar.cursor_button.hide()
        self.bar.pause.show()
        self.bar.stop.show()
        self.bar.place(self.region, self.screen)
        self.recorder = Recorder(self.rect, self.parts, self.path, self.bar.cursor_button.isChecked())
        self.recorder.finished.connect(self._finished)
        self.recorder.start()
        self.timer.start(150)

    def toggle(self):
        if self.recorder:
            self.recorder.toggle()
            text = "继续" if self.recorder.paused else "暂停"
            self.bar.pause.setText(text)
            self.bar.pause.setToolTip(f"{text} (Space)")
            self.bar.pause.setAccessibleName(text)

    def _close_controls(self):
        self.bar.screen_menu.close()
        self.timer.stop()
        if self.escape is not None:
            self.keys.release(self.escape)
            self.escape = None
        bar, self.bar = self.bar, None
        self.border.close()
        bar.close()

    def stop(self):
        self.recorder.stop()
        self._close_controls()

    def _finished(self):
        if not self.recorder or self.sender() is not self.recorder:
            return
        worker, self.recorder = self.recorder, None
        if self.bar:
            self._close_controls()
        if worker.error or not worker.duration:
            self._clean()
            if worker.error:
                show_message(None, "录制失败", worker.error)
            return
        self.preview = Preview(self.path, self.rect.size(), worker.duration)
        self.preview.closed.connect(self._clean)
        self.preview.adjustSize()
        self.preview.move(self.screen.center() - self.preview.rect().center())
        self.preview.show()
        self.preview.activateWindow()

    def _clean(self):
        # 粘贴时接收方才打开文件，保留到下一次开始录制。
        if self.preview and self.preview.copied:
            self.copied_folders.append(self.folder)
            self.folder = None
        self.preview = None
        if self.folder:
            self.folder.cleanup()
            self.folder = None

    def cancel(self):
        if self.selector:
            self.selector.close()
        if self.bar:
            self._close_controls()
        if self.recorder:
            self.recorder.stop()
            self.recorder.wait()
            self.recorder = None
        if self.preview:
            self.preview.close()
        self._clean()
