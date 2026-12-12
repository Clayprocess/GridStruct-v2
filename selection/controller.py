"""托盘划词入口。阻塞的第三方 UIA 调用由独立进程承载，主线程只轮询结果。"""

from multiprocessing import get_context
import sys
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Slot

from . import uia
from .card import SelectionCard


class SelectionController(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.card = None
        self.worker = None
        self.timer = QTimer(self, interval=10)
        self.timer.timeout.connect(self._poll)
        self.reaper = QTimer(self, interval=10)
        self.reaper.timeout.connect(self._reap)
        app.aboutToQuit.connect(self.shutdown)

    def prepare(self):
        # 托盘启动时预建一条私有管道，空闲时子进程阻塞等待，不获取焦点或选区。
        if self.worker:
            return
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        self.worker = context.Process(target=uia.serve, args=(child,), daemon=True)
        try:
            self.worker.start()
        except OSError:
            self.pipe.close()
            self.worker = None
        finally:
            child.close()

    def trigger(self):
        if self.timer.isActive() or self.reaper.isActive():
            return
        # 兼容不支持 MOD_NOREPEAT 的系统。焦点在卡内时不能用它的选区覆盖原始任务。
        if self.card and self.card.isVisible() and self.card.isActiveWindow():
            return
        self.dismiss()
        self.prepare()
        if not self.worker:
            return
        self.hwnd = uia.foreground()
        self.deadline = monotonic() + .28
        try:
            self.pipe.send((self.hwnd, self.deadline))
        except OSError:
            self._retire()
            return
        self.timer.start()

    def _poll(self):
        if monotonic() >= self.deadline or self.hwnd != uia.foreground():
            self._retire()
            return
        try:
            if not self.pipe.poll():
                return
            result = self.pipe.recv()
        except (OSError, EOFError):
            self._retire()
            return
        self.timer.stop()
        if result:
            self._show(result)

    def _retire(self):
        self.timer.stop()
        self._close_reader()
        self.reaper.start()

    def _reap(self):
        # 不在 GUI 线程 join 等待，确认上一个进程已退出才补位。
        if not self.worker.is_alive():
            self.reaper.stop()
            self.worker.close()
            self.worker = None
            self.prepare()

    def _close_reader(self):
        self.pipe.close()
        if self.worker.is_alive():
            self.worker.kill()

    def _show(self, result):
        if self.card is None:
            self.card = SelectionCard()
        self.card.present(result)

    @Slot()
    def dismiss(self):
        if self.timer.isActive():
            self._retire()
        if self.card and self.card.isVisible():
            self.card.close()
            # Windows 的桌面合成晚于 QWidget 隐藏。等合成器提交后再冻结桌面。
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.dwmapi.DwmFlush()

    @Slot()
    def shutdown(self):
        self.timer.stop()
        self.dismiss()
        if self.worker:
            if not self.reaper.isActive():
                self._close_reader()
            self.reaper.stop()
            self.worker.join(.1)
            if not self.worker.is_alive():
                self.worker.close()
                self.worker = None
