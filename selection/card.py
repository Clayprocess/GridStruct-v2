"""无边框划词卡。任务和其他翻译预览共用同一进程会话。"""

import re

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QShortcut
from PySide6.QtWidgets import QApplication

from capture import ScreenManager
from qml import GeminiView
from settings import SettingsDialog
from styles import tokens as T
from ui import TranslationTask, translation_installed


# 数字、日期和英文编号视作整体，即使它们紧挨着中文，也不在中间断开。
# 仅折叠等长的全角 ASCII，匹配下标可以直接切原串，不改变模型输入和字节预算。
_WIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_CN_DIGIT = r"[\d〇零一二三四五六七八九]"
_CN_NUMBER = r"[\d〇零一二三四五六七八九十]{1,3}"
_DAY = r"\d{1,2}(?i:st|nd|rd|th)?"
_MONTH = r"[A-Za-z]{3,9}\.?"
_TOKEN = re.compile(
    rf"{_CN_DIGIT}{{2,4}}\s*年\s*{_CN_NUMBER}\s*月(?:\s*{_CN_NUMBER}(?:\s*[日号])?)?"
    rf"|(?:{_DAY}\s+{_MONTH}|{_MONTH}\s+{_DAY})(?:,\s*|\s+)\d{{4}}"
    r"|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\(\d{4}\)[\u4e00-\u9fff]{1,4}\d+[\u4e00-\u9fff]{1,6}\d+号"
    r"|[+\-]?(?:[¥￥$€£][ \t]*|[A-Z]{3}[ \t]+(?=\d))?[A-Za-z\d]+(?:[-_,./:][A-Za-z\d]+)*[%‰]?"
)
_SENTENCE = re.compile(r"[。！？!?]|\.(?=\s|$)")


def _parts(text):
    # 共享模型的单次提示上限为 3800 字节，给固定指令留出空间。
    while len(text.encode()) > 3600:
        limit = len(text.encode()[:3600].decode(errors="ignore"))
        match_text = text.translate(_WIDTH)
        start = limit // 2
        end = text.rfind("\n", start, limit) + 1
        if not end:
            # 在完整原文上判断句号后继，避免将字节预算末尾误认为句末。
            end = max((m.end() for m in _SENTENCE.finditer(match_text, start) if m.end() <= limit), default=0)
        if not end:
            end = max((i + 1 for i in range(start, limit) if text[i].isspace()), default=limit)
        for token in _TOKEN.finditer(match_text):
            if token.start() < end < token.end():
                end = token.start()
                break
        if not end:
            from translation import TranslationError
            raise TranslationError("选中片段过长且无法拆分，请缩短选区后重试。")
        yield text[:end]
        text = text[end:]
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
        QShortcut("Ctrl+C", self, lambda: self._copy(self.root.property("selected")))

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
    def _copy(self, selected=""):
        text = selected or self.root.property("result")
        if text:
            QApplication.clipboard().setText(text)

    def _cancel(self):
        self.timeout.stop()
        if self.task:
            self.task.cancel.set()
            self.task = None
        self.root.setProperty("running", False)

    @Slot()
    def _stop(self):
        self._cancel()
        self.root.setProperty("status", "已停止翻译")

    @Slot()
    def _expired(self):
        self._cancel()
        self.root.setProperty("status", "翻译超时，请重试")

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
            self.root.setProperty("status", "请核对数字、金额符号、日期或编号" if hint else "")

    @Slot(str, bool)
    def _finished(self, message, success):
        if self.sender() is self.task:
            self.timeout.stop()
            self.task = None
            self.root.setProperty("running", False)
            if not success:
                if self.root.property("result"):
                    message = "未完成 · " + message
                self.root.setProperty("status", message)
