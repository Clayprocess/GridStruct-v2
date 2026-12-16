"""文档译文只缓存已完成的单块结果。按阅读顺序串行使用现有离线服务。"""

from dataclasses import replace
from hashlib import sha256

from PySide6.QtCore import QTimer, Slot
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

from ui import TranslationTask
from .document import page_text, with_blocks
from .document_view import BlockView, word_button
from .layout import TextBlock
from .reference import WorkbenchReference, _chunks


def _units(page):
    for i, block in enumerate(page.reading_order()):
        if isinstance(block, TextBlock):
            yield (i, None), block.text
        else:
            for r, row in enumerate(block.document.rows):
                for c, text in enumerate(row):
                    if not block.document.grid.is_covered(r, c):
                        yield (i, (r, c)), text


class DocumentReference(WorkbenchReference):
    def __init__(self, pane):
        self.pane = pane
        self.debounce = QTimer(pane, singleShot=True, interval=450)
        super().__init__(pane, text=page_text(pane.layout_page), output=BlockView(pane.layout_page, readonly=True))
        self.word = word_button(self._actions, self.markdown, "仅导出当前页译文为 Word 文档", self.copy)
        self.changed.connect(self._sync_word)
        self._sync_word()
        self.debounce.setParent(self)
        self.debounce.timeout.connect(self._start)
        self.dismissed.connect(self.debounce.stop)
        self.output.activated.connect(pane.locate)
        pane.changed.connect(self._edited)

    def _sync_word(self):
        self.word.setVisible(not self.markdown.isHidden())

    def _edited(self):
        self._cancel()
        self.copy.setEnabled(False)
        self.markdown.hide()
        self.word.hide()
        self.debounce.start()

    def _start(self):
        self.debounce.stop()
        self.page = self.pane.layout_page
        self.texts = (page_text(self.page),)
        if not self.texts[0].strip():
            self.output.clear()
        super()._start()

    def _translate(self):
        from translation import detect_direction, skip_reason, TranslationError

        self.results = {}
        queue = []
        self.warnings = 0
        for address, text in _units(self.page):
            if not text.strip() or (address[1] is not None and skip_reason(text)):
                self._store(address, text)
                continue
            try:
                direction = self.direction.current_value or detect_direction(text)
            except TranslationError:
                self._store(address, text)
                continue
            key = direction, sha256(text.encode()).digest()
            if key in self.pane.cache:
                result, hint = self.pane.cache[key]
                self._store(address, result)
                self.warnings += int(hint)
            else:
                self._store(address, "")
                queue.append((address, text, key))
        self.total = len(queue)
        self.remaining = iter(queue)
        self._next()

    def _next(self):
        for self.address, text, self.key in self.remaining:
            if self.key not in self.pane.cache:
                self.task = TranslationTask.for_text(text, self.key[0], tuple(_chunks(text)))
                self.task.streamed.connect(self._delta)
                self.task.updated.connect(self._update)
                self.task.progress.connect(self._progress)
                self.task.finished.connect(self._unit_finished)
                self._begin_stream()
                self.task.start()
                return
            result, hint = self.pane.cache[self.key]
            self._store(self.address, result)
            self.warnings += int(hint)
            self.completed += 1
        self.task = None
        self.copy.setEnabled(True)
        self._state(f"已完成 · {self.warnings} 处请核对数字或编号" if self.warnings else "已完成")
        self.retry.hide()
        self.changed.emit()

    def _store(self, address, text):
        self.results[address] = text
        i, cell = address
        view = self.output.views[i]
        if cell is None:
            if view.toPlainText() != text:
                view.setPlainText(text)
        elif view.item(*cell).text() != text:
            view.item(*cell).setText(text)
            view.fit(cell[0])

    def _show_text(self, text):
        i, cell = self.address
        view = self.output.views[i]
        if cell is None and text.startswith(old := view.toPlainText()):
            cursor = QTextCursor(view.document())
            cursor.movePosition(QTextCursor.End)
            cursor.insertText(text[len(old):])
        else:
            self._store(self.address, text)

    @Slot(str, bool)
    def _unit_finished(self, message, success):
        task = self.sender()
        if task is not self.task:
            return
        if not success or task.cancel.is_set():
            super()._finished(message, success)
            return
        result, _, hint = self._result
        self.pane.cache[self.key] = result, hint
        self.results[self.address] = result
        self.warnings += int(hint)
        self.completed += 1
        # 同一服务在 finished 的后续槽里释放当前任务。
        QTimer.singleShot(0, self, lambda: self._drain(self._next) if self.task is task else None)

    def _copy_markdown(self):
        self._copy(True)

    def snapshot(self):
        blocks = []
        for i, block in enumerate(self.page.reading_order()):
            if isinstance(block, TextBlock):
                blocks.append(replace(block, text=self.results[i, None]))
            else:
                cells = tuple(tuple(replace(cell, text=self.results.get((i, (r, c)), ""))
                                    for c, cell in enumerate(row)) for r, row in enumerate(block.document.cells))
                blocks.append(replace(block, document=replace(block.document, cells=cells)))
        return with_blocks(self.page, blocks)

    def _copy(self, markdown=False):
        text = page_text(self.snapshot(), markdown=markdown, source=self.page)
        QApplication.clipboard().setText(text)
