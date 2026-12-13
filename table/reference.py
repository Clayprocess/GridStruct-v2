"""工作台全文快照和对照高亮。两边的原生选区、光标与撤销历史各自保留。"""

from bisect import bisect_right
import re

from PySide6.QtCore import QEvent, QItemSelectionRange, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QTextCursor, QTextFormat
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QTextEdit

from styles import tokens as T
from ui import TranslationPreview, TranslationTask, subscribe_theme, translation_installed


def _parts(text):
    # 单次请求上限为 3000 字、含提示 3800 字节。超长段优先在句尾或词间切分。
    for number, line in enumerate(text.split("\n")):
        if number:
            yield "\u2029"
        while len(line) > 3000 or len(line.encode()) > 3600:
            limit = len(line[:3000].encode()[:3600].decode(errors="ignore"))
            breaks = re.finditer(r"[。！？!?]|\.(?=\s)|\s", line[:limit])
            end = max((m.end() for m in breaks if m.end() >= limit // 2), default=limit)
            yield line[:end]
            line = line[end:]
        if line:
            yield line


class TextReference(TranslationPreview):
    def _start(self):
        self._cancel()
        self.starts = [0]
        session = self._session
        managing = session.package_action in {"import", "download"} and session.package_success is None
        if managing or not translation_installed()[0] or not self.texts[0].strip():
            super()._start()
            return
        self.copy.setEnabled(False)
        self.output.clear()
        self.settings.hide()
        text = self.texts[0]
        self.task = TranslationTask.for_text(text, self.direction.currentData(), _parts(text))
        self.task.streamed.connect(self._delta)
        self.task.updated.connect(self._update)
        self.task.progress.connect(self._progress)
        self.task.finished.connect(self._finished)
        self._state("未完成 · 正在准备翻译…")
        self.task.start()

    def _render_result(self, index, result, note, hint):
        # 模型自己插入的换行属于同一段，只有分段器保留的段落分隔符才推进原文段号。
        result = result.replace("\r\n", "\n").replace("\r", "\n")
        self.starts = [0]
        for part in result.split("\u2029")[:-1]:
            self.starts.append(self.starts[-1] + part.count("\n") + 1)
        super()._render_result(index, result.replace("\u2029", "\n"), note, hint)


def link_color():
    mode = QApplication.instance().property("theme_mode")
    color = QColor(T.THEMES[mode]["table_selection"])
    if mode == "dark":
        color.setAlphaF(.32)
    return color


class ReferenceDelegate(QStyledItemDelegate):
    linked = ()

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.state &= ~QStyle.State_HasFocus
        if any(area.contains(index.column(), index.row()) for area in self.linked):
            option.backgroundBrush = QBrush(link_color())


_MARK = QTextFormat.UserProperty + 1


def _mark(view, cursor=None):
    marks = [mark for mark in view.extraSelections() if not mark.format.property(_MARK)]
    if cursor:
        mark = QTextEdit.ExtraSelection()
        mark.cursor = cursor
        mark.format.setProperty(_MARK, True)
        mark.format.setBackground(link_color())
        marks.append(mark)
    view.setExtraSelections(marks)


class ComparisonLink(QObject):
    def __init__(self, space, panel, source):
        super().__init__(panel)
        self.space = space
        self.panel = panel
        self.source = source
        self.output = panel.output
        self.active = None
        self.pending = None
        self.refresh = QTimer(self, singleShot=True)
        self.refresh.timeout.connect(self._sync)
        panel.dismissed.connect(self._clear)
        if panel.cells:
            # 译表构造时先测过列宽，加入工作台后需重新匹配 ReferenceOutput 的选区样式。
            self.output.style().unpolish(self.output)
            self.output.style().polish(self.output)
            self.output.setItemDelegate(ReferenceDelegate(self.output))
        else:
            panel.changed.connect(self._updated)
            subscribe_theme(self._updated, initial=False)
        for view in (source, self.output):
            view.viewport().installEventFilter(self)
            if panel.cells:
                view.currentCellChanged.connect(self._changed)
                view.itemSelectionChanged.connect(self._changed)
            else:
                view.cursorPositionChanged.connect(self._changed)
                view.selectionChanged.connect(self._changed)
        selected = source.selectionModel().hasSelection() if panel.cells else source.textCursor().hasSelection()
        if selected:
            self._request(source)

    def _clear(self):
        self.refresh.stop()
        if self.panel.cells:
            self.source.itemDelegate().linked = ()
            self.source.viewport().update()
        else:
            _mark(self.source)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            self._request(self.source if obj is self.source.viewport() else self.output)
        return False

    def _changed(self):
        view = self.sender()
        if view.hasFocus():
            self._request(view)

    def _request(self, view):
        self.active = view
        self.pending = view
        self.refresh.start()

    def _updated(self):
        if self.active is not None:
            self.refresh.start()

    def _sync(self):
        if self.space.panel is not self.panel or self.space._press or self.space.composing:
            return
        view = self.active
        target = self.output if view is self.source else self.source
        if self.panel.cells:
            rect = self._cells(view, target)
        else:
            rect = self._text(view, target)
        # 流式增量只更新标记，不能把用户已经拖走的画布反复拉回。
        if rect and self.pending is view and not QApplication.mouseButtons():
            self.pending = None
            rect.translate(target.viewport().mapTo(self.space, QPoint()))
            self.space.reveal_rect(rect, smooth=True)

    def _cells(self, view, target):
        view.itemDelegate().linked = ()
        view.viewport().update()
        areas = view.selectionModel().selection()
        current = view.currentIndex()
        if not areas and current.isValid():
            areas.append(QItemSelectionRange(current))
        target.itemDelegate().linked = [QRect(a.left(), a.top(), a.width(), a.height()) for a in areas]
        target.viewport().update()
        if areas:
            index = current if areas.contains(current) else areas[0].topLeft()
            return target.visualRect(target.model().index(index.row(), index.column()))

    def _text(self, view, target):
        _mark(view)
        cursor = view.textCursor()
        first = view.document().findBlock(cursor.selectionStart()).blockNumber()
        last = view.document().findBlock(max(cursor.selectionStart(), cursor.selectionEnd() - 1)).blockNumber()
        starts = self.panel.starts
        doc = target.document()
        if view is self.source:
            if first >= len(starts) or not doc.findBlockByNumber(starts[first]).text():
                _mark(target)
                return
            first = starts[first]
            last = starts[last + 1] - 1 if last + 1 < len(starts) else doc.blockCount() - 1
        else:
            first, last = (bisect_right(starts, i) - 1 for i in (first, last))
        mark = QTextCursor(doc.findBlockByNumber(first))
        rect = target.cursorRect(mark)
        block = doc.findBlockByNumber(last)
        mark.setPosition(block.position() + block.length() - 1, QTextCursor.KeepAnchor)
        _mark(target, mark)
        return rect
