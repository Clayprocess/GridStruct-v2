"""无边框划词卡。任务和其他翻译预览共用同一进程会话。"""

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QShortcut
from PySide6.QtWidgets import QApplication

from capture import ScreenManager
from qml import GeminiView
from settings import SettingsDialog
from styles import tokens as T
from ui import TranslationTask, translation_installed


def _parts(text):
    # 共享模型的单次提示上限为 3800 字节，给固定指令留出空间。优先在句末断开。
    while len(text.encode()) > 3600:
        prefix = text.encode()[:3600].decode(errors="ignore")
        end = max(prefix.rfind(c) for c in "。！？.!?\n") + 1
        if end < len(prefix) // 2:
            end = len(prefix)
        yield text[:end]
        text = text[end:].lstrip()
    if text:
        yield text


def placement(anchor, area, size):
    gap = T.SPACE_2
    size = size.boundedTo(area.size())
    x = anchor.left()
    y = anchor.bottom() + 1 + gap
    if y + size.height() > area.bottom() + 1:
        y = anchor.top() - gap - size.height()
    x = max(area.left(), min(x, area.right() + 1 - size.width()))
    y = max(area.top(), min(y, area.bottom() + 1 - size.height()))
    return QRect(QPoint(x, y), size)


def _anchor(rect):
    manager = ScreenManager.instance()
    if rect:
        physical = QRect(*rect)
        screen = manager.physical_screen_at(physical.center())
        if screen:
            return screen, manager.physical_rect_to_logical(physical, screen)
    cursor = manager.cursor_position()
    return manager.screen_at(cursor) or QApplication.primaryScreen(), QRect(cursor, QSize(1, 1))


class SelectionCard(GeminiView):
    def __init__(self):
        super().__init__("selection/Card.qml", None)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setClearColor(QColor(T.GEMINI_METRICS["clear"]))
        self.setWindowTitle("划词翻译")
        self.task = None
        self.timeout = QTimer(self, singleShot=True, interval=60_000)
        self.timeout.timeout.connect(self._expired)
        self.root = self.rootObject()
        self.root.changeDirection.connect(self._start)
        self.root.stopRequested.connect(self._stop)
        self.root.copyRequested.connect(self._copy)
        self.root.openSettings.connect(self._settings)
        self.root.dragRequested.connect(lambda: self.windowHandle().startSystemMove())
        self.root.dismissRequested.connect(self.close)
        QShortcut("Escape", self, self.close)

    def present(self, selection):
        self.source = selection.text
        self.root.setProperty("truncated", selection.truncated)
        self.root.resetCard()
        screen, anchor = _anchor(selection.rect)
        self.winId()
        self.windowHandle().setScreen(screen)
        self.setGeometry(placement(anchor, screen.availableGeometry(), QSize(404, 320 if len(selection.text) > 120 else 180)))
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        self._start(0)

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate and self.isVisible():
            self.close()
        return super().event(event)

    def closeEvent(self, event):
        self._cancel()
        self.source = ""
        self.root.resetCard()
        super().closeEvent(event)

    @Slot()
    def _settings(self):
        self.close()
        dialog = SettingsDialog(apply_hotkeys=getattr(QApplication.instance(), "apply_hotkeys", None))
        dialog.show_translation()
        dialog.exec()
        dialog.deleteLater()

    @Slot()
    def _copy(self):
        QApplication.clipboard().setText(self.root.property("result"))

    def _cancel(self):
        self.timeout.stop()
        if self.task:
            self.task.cancel.set()
            self.task = None
        self.root.setProperty("running", False)

    @Slot()
    def _stop(self):
        self._cancel()
        self.root.setProperty("status", "已停止，译文未完成")

    @Slot()
    def _expired(self):
        self._cancel()
        self.root.setProperty("status", "翻译超时，译文未完成")

    @Slot(int)
    def _start(self, index):
        self._cancel()
        self.root.clearOutput()
        installed, error = translation_installed()
        self.root.setProperty("missing", not installed)
        if not installed:
            self.root.setProperty("status", error)
            return
        direction = (None, ("en", "zh"), ("zh", "en"))[index]
        self.task = TranslationTask.for_text(self.source, direction, _parts(self.source))
        self.task.streamed.connect(self._delta)
        self.task.updated.connect(self._update)
        self.task.progress.connect(self._progress)
        self.task.finished.connect(self._finished)
        self.root.setProperty("running", True)
        self.root.setProperty("status", "正在准备翻译…")
        self.timeout.start()
        self.task.start()

    @Slot(str)
    def _progress(self, message):
        if self.sender() is self.task:
            self.root.setProperty("status", message)
            self.timeout.start()

    @Slot(int, str)
    def _delta(self, index, chunk):
        if self.sender() is self.task:
            self.root.appendChunk(chunk)
            self.timeout.start()

    @Slot(int, str, str, bool)
    def _update(self, index, text, note, hint):
        if self.sender() is self.task:
            self.root.finishOutput(text)
            self.root.setProperty("status", "数字、符号、日期或编号可能有变化" if hint else "")

    @Slot(str, bool)
    def _finished(self, message, success):
        if self.sender() is self.task:
            self.timeout.stop()
            self.task = None
            self.root.setProperty("running", False)
            if not success:
                self.root.setProperty("status", message)
