"""托盘划词入口。"""

import sys
from threading import Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Slot

from . import uia
from .card import SelectionCard


class SelectionController(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.card = None
        self.workers = []
        self.timer = QTimer(self, interval=10)
        self.timer.timeout.connect(self._poll)

    def trigger(self):
        # 不强杀卡在第三方 UIA 内的线程。超时允许另起一次，不积压过期的选区请求。
        self.workers = [worker for worker in self.workers if worker.is_alive()]
        if self.timer.isActive() or len(self.workers) >= 2:
            return
        self.dismiss()
        self.hwnd = hwnd = uia.foreground()
        self.deadline = monotonic() + .28
        results = []
        self.results = results
        worker = Thread(target=lambda: results.append(uia.read(hwnd)), daemon=True)
        self.workers.append(worker)
        worker.start()
        self.timer.start()

    def _poll(self):
        if monotonic() >= self.deadline or self.hwnd != uia.foreground():
            self.timer.stop()
            self.results = None
        elif self.results:
            self.timer.stop()
            result = self.results.pop()
            if result:
                self._show(result)

    def _show(self, result):
        if self.card is None:
            self.card = SelectionCard()
        self.card.present(result)

    @Slot()
    def dismiss(self):
        self.timer.stop()
        self.results = None
        if self.card and self.card.isVisible():
            self.card.close()
            # Windows 的桌面合成晚于 QWidget 隐藏。等合成器提交后再冻结桌面。
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.dwmapi.DwmFlush()
