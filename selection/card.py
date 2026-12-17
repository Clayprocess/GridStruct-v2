"""无边框划词卡。任务和其他翻译预览共用同一进程会话。"""

import re

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QShortcut
from PySide6.QtQuick import QQuickItem
from PySide6.QtWidgets import QApplication

from capture import ScreenManager
from dictionary import lookup
from qml import GeminiView
from settings import SettingsDialog
from styles import tokens as T
from ui import StreamEdge, StreamMotion, TranslationTask, translation_installed
from ui.motion import animation


_MIN_WIDTH = 320
_MIN_HEIGHT = 180
_AUTO_LIMIT = QSize(640, 540)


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


def _prepare_window(widget, screen):
    widget.winId()
    window = widget.windowHandle()
    window.setScreen(screen)
    # 独立设置使用 exec()。只把本次划词浮窗挂到它下面，否则 Qt 会吞掉点击。
    modal = QApplication.activeModalWidget()
    window.setTransientParent(modal.windowHandle() if modal else None)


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
        output = self.root.findChild(QQuickItem, "output")
        # 保留 QQuickTextDocument 包装对象，避免 Python 回收后底层文档失效。
        self._document = output.property("textDocument")
        self._edge = StreamEdge(self._document.textDocument(), lambda: output.property("color"))
        self._stream = StreamMotion(self)
        self._stream.text.connect(self.root.showText)
        self._stream.edge.connect(self._edge.show_edge)
        self._stream.waiting.connect(self.root.sweep)
        self.root.changeDirection.connect(self._start)
        self.root.restoreDefinition.connect(self._restore_definition)
        self.root.stopRequested.connect(self._stop)
        self.root.copyRequested.connect(self._copy)
        self.root.openSettings.connect(self._settings)
        self._resize = animation(self, b"geometry")
        self._automatic = False
        self._drag = None
        self.root.preferredHeightChanged.connect(self._fit)
        self.root.preferredWidthChanged.connect(self._fit)
        self.root.actionHeldChanged.connect(self._fit)
        self.root.dragStarted.connect(self._begin_drag)
        self.root.dragged.connect(self._drag_to)
        self.root.dragEnded.connect(self._end_drag)
        self.root.dismissRequested.connect(self.close)
        QShortcut("Escape", self, self.close)
        QShortcut("Ctrl+C", self, lambda: self._copy(self.root.property("selected")))

    def present(self, selection):
        self._automatic = False
        self._resize.stop()
        self._cancel()
        self.source = selection.text
        self.root.setProperty("truncated", selection.truncated)
        self.root.resetCard()
        entry = None if selection.truncated else lookup(self.source)
        if entry:
            self.root.setProperty("entry", entry)
        screen, anchor = _anchor(selection.rect)
        _prepare_window(self, screen)
        self._area = screen.availableGeometry()
        self.root.setProperty("widthLimit", min(_AUTO_LIMIT.width(), self._area.width()))
        size = QSize(self.root.property("preferredWidth"), _MIN_HEIGHT)
        self.setGeometry(placement(anchor, self._area, size))
        self._automatic = True
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        if entry:
            self._fit()
        else:
            self._start(0)

    @Slot()
    def _fit(self):
        if not self._automatic or self._drag:
            return
        # 文字换行和窗口移位都会改变指针命中位置，操作结束后再按最新译文排版。
        if self.root.property("actionHeld"):
            self._resize.stop()
            return
        area = self._area
        size = QSize(self.root.property("preferredWidth"), max(_MIN_HEIGHT, self.root.property("preferredHeight")))
        size = size.boundedTo(_AUTO_LIMIT).boundedTo(area.size())
        target = QRect(self.pos(), size)
        target.moveRight(min(target.right(), area.right()))
        target.moveBottom(min(target.bottom(), area.bottom()))
        if self._resize.state() == QAbstractAnimation.Running and self._resize.endValue() == target:
            return
        self._resize.stop()
        if self.geometry() != target:
            self._resize.setStartValue(self.geometry())
            self._resize.setEndValue(target)
            self._resize.start()

    @Slot(int, QPointF)
    def _begin_drag(self, edges, point):
        self._resize.stop()
        self._drag = Qt.Edge(edges), point.toPoint(), self.geometry()

    @Slot(QPointF)
    def _drag_to(self, point):
        edges, start, rect = self._drag
        delta = point.toPoint() - start
        area = self._area
        if not edges:
            screen = QApplication.screenAt(point.toPoint())
            if screen:
                self._area = area = screen.availableGeometry()
                self.root.setProperty("widthLimit", min(_AUTO_LIMIT.width(), area.width()))
            rect = rect.translated(delta)
            rect.setSize(rect.size().boundedTo(area.size()))
            rect.moveLeft(max(area.left(), min(rect.left(), area.right() - rect.width() + 1)))
            rect.moveTop(max(area.top(), min(rect.top(), area.bottom() - rect.height() + 1)))
        else:
            self._automatic = False
            rect = QRect(rect)
            if edges & Qt.LeftEdge:
                rect.setLeft(max(area.left(), min(rect.left() + delta.x(), rect.right() + 1 - _MIN_WIDTH)))
            if edges & Qt.RightEdge:
                rect.setRight(min(area.right(), max(rect.right() + delta.x(), rect.left() + _MIN_WIDTH - 1)))
            if edges & Qt.TopEdge:
                rect.setTop(max(area.top(), min(rect.top() + delta.y(), rect.bottom() + 1 - _MIN_HEIGHT)))
            if edges & Qt.BottomEdge:
                rect.setBottom(min(area.bottom(), max(rect.bottom() + delta.y(), rect.top() + _MIN_HEIGHT - 1)))
        self.setGeometry(rect)

    @Slot()
    def _end_drag(self):
        self._drag = None
        self._fit()

    def event(self, event):
        kind = event.type()
        if kind == QEvent.WindowDeactivate and self.isVisible():
            self.close()
        # 先让控件处理松手和弹出菜单，再恢复布局，避免将点击交给移位后的内容。
        handled = super().event(event)
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and event.button() == Qt.LeftButton:
            self.root.setProperty("pointerHeld", True)
        elif kind == QEvent.UngrabMouse or (kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton):
            self.root.setProperty("pointerHeld", False)
        return handled

    def closeEvent(self, event):
        self._automatic = False
        self._resize.stop()
        self._drag = None
        self._cancel()
        self.source = ""
        self.root.resetCard()
        super().closeEvent(event)

    @Slot()
    def _settings(self):
        self.close()
        current = QApplication.activeModalWidget()
        if isinstance(current, SettingsDialog):
            current.show_translation()
            if current.isMinimized():
                current.showNormal()
            current.raise_()
            current.activateWindow()
            return
        dialog = SettingsDialog(apply_hotkeys=getattr(QApplication.instance(), "apply_hotkeys", None))
        dialog.show_translation()
        dialog.exec()
        dialog.deleteLater()

    @Slot()
    def _copy(self, selected=""):
        text = selected or self.root.property("copyValue")
        if text:
            QApplication.clipboard().setText(text)

    def _cancel(self, *, keep=False):
        self.timeout.stop()
        if self.task:
            self.task.cancel.set()
            self._stream.reset(keep=keep)
            self.task = None
        self.root.setProperty("running", False)

    @Slot()
    def _stop(self):
        self._cancel(keep=True)
        self.root.setProperty("status", "已停止翻译")

    @Slot()
    def _expired(self):
        self._cancel(keep=True)
        self.root.setProperty("status", "翻译超时，请重试")

    @Slot()
    def _restore_definition(self):
        self._cancel()
        self.root.showDefinition()
        self._fit()

    @Slot(int)
    def _start(self, index):
        self._cancel()
        self.root.clearOutput()
        self.root.setProperty("sentenceMode", True)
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
        self._stream.start()
        self.root.sweep(0, 1)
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
            self._stream.feed(chunk)
            self.timeout.start()

    @Slot(int, str, str, bool)
    def _update(self, index, text, note, hint):
        if self.sender() is self.task:
            self._result = text
            self.root.setProperty("status", "请核对数字、金额符号、日期或编号" if hint else "")

    @Slot(str, bool)
    def _finished(self, message, success):
        if self.sender() is self.task:
            self.timeout.stop()
            if success:
                self._stream.finish(self._result, self._complete)
                self._result = ""
            else:
                self._stream.reset(keep=True)
                if self.root.property("result"):
                    message = "未完成 · " + message
                self.root.setProperty("status", message)
                self._complete()

    def _complete(self):
        self.task = None
        self.root.setProperty("running", False)
