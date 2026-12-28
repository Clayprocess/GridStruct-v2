"""文档译文只缓存已完成的单块结果。按阅读顺序串行使用现有离线服务。"""

from dataclasses import replace
from html import escape

from PySide6.QtCore import QMimeData, QTimer, Slot
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QMenu

from ui import AppButton, TranslationTask, translation_installed
from .workbench import copy_capture_table
from .document import page_text, with_blocks
from .document_view import BlockView, word_button
from .export import to_html
from .layout import ColumnGroup, TableBlock, TextBlock
from .reference import WorkbenchReference, _chunks
from .session import TranslationCache


def _units(page):
    for i, block in enumerate(page.reading_order()):
        if isinstance(block, TextBlock):
            yield (i, None), block.text
        else:
            for r, row in enumerate(block.document.rows):
                for c, text in enumerate(row):
                    if not block.document.grid.is_covered(r, c):
                        yield (i, (r, c)), text


class _DocumentTranslation(WorkbenchReference):
    def __init__(self, owner, page, cache, *, compact=False):
        self.page = page
        self.cache = cache
        self._allow_glossary_without_package = any(address[1] is not None for address, _ in _units(page))
        super().__init__(owner, text=page_text(page), output=BlockView(page, readonly=True), compact=compact)

    def _translate(self):
        import translation
        from translation import load_glossary

        package_id = translation.PACKAGE_ID
        self._glossary = load_glossary()
        self._glossary.ensure_current()
        self.results = {}
        queue = []
        self.warnings = 0
        for address, text in _units(self.page):
            skip = translation.is_value_block(text) if address[1] is None else translation.skip_reason(text)
            try:
                direction = self.direction.current_value or translation.detect_direction(text)
            except translation.TranslationError:
                if skip:
                    self._store(address, text)
                    continue
                direction = None
            glossary_result = self._glossary.lookup(text, direction) if address[1] is not None else None
            if glossary_result is not None:
                self._store(address, glossary_result)
                continue
            if skip or direction is None:
                self._store(address, text)
                continue
            fingerprint = self._glossary.fingerprint if address[1] is not None else ""
            cached = None if self._bypass_cache else self.cache.get(package_id, direction, text, fingerprint)
            if cached is not None:
                checked = translation.check_result(text, cached)
                self._store(address, checked.text)
                self.warnings += int(bool(checked.warning))
            else:
                self._store(address, "")
                queue.append((address, text, (package_id, direction, text)))
        self.total = len(queue)
        self.remaining = iter(queue)
        self._next()

    def _next(self):
        from translation import check_result

        for self.address, text, self.key in self.remaining:
            fingerprint = self._glossary.fingerprint if self.address[1] is not None else ""
            cached = None if self._bypass_cache else self.cache.get(*self.key, fingerprint)
            if cached is None:
                if not translation_installed()[0]:
                    self.task = None
                    self.settings.show()
                    self._state("尚未安装离线翻译包，请前往设置下载或导入本地 ZIP。", error=True)
                    return
                self.task = TranslationTask.for_text(text, self.key[1], tuple(_chunks(text)))
                self.task.streamed.connect(self._delta)
                self.task.updated.connect(self._update)
                self.task.progress.connect(self._progress)
                self.task.finished.connect(self._unit_finished)
                # 译文区可能已有缓存段落、数字或表格，等待提示只用底栏进度。
                self._begin_stream(wait=False)
                self.task.start()
                return
            checked = check_result(text, cached)
            self._store(self.address, checked.text)
            self.warnings += int(bool(checked.warning))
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
            view.fit_row(cell[0])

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
        fingerprint = self._glossary.fingerprint if self.address[1] is not None else ""
        self.cache.put(*self.key, result, fingerprint)
        self.results[self.address] = result
        self.warnings += int(hint)
        self.completed += 1
        # 同一服务在 finished 的后续槽里释放当前任务。
        QTimer.singleShot(0, self, lambda: self._drain(self._next) if self.task is task else None)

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


class DocumentReference(_DocumentTranslation):
    _RELEASE_BATCH = 32

    def __init__(self, pane, cache):
        self.pane = pane
        self.debounce = QTimer(pane, singleShot=True, interval=450)
        super().__init__(pane, pane.layout_page, cache)
        self.word = word_button(self._actions, self.markdown, "仅导出当前页译文为 Word 文档", self.copy)
        self.changed.connect(self._sync_word)
        self._sync_word()
        self.debounce.setParent(self)
        self.debounce.timeout.connect(self._start)
        self.dismissed.connect(self._unlink)
        self.output.activated.connect(pane.locate)
        pane.changed.connect(self._edited)

    def _unlink(self):
        self.debounce.stop()
        self.pane.changed.disconnect(self._edited)
        self.output.activated.disconnect(self.pane.locate)

    def _dispose(self):
        # 每段都是独立的 QTextEdit。大页按批归还控件，避免一次 DeferredDelete
        # 独占事件循环；面板已移出栈，剩余子控件不再参与排版。
        views = self.output.views
        if len(views) <= self._RELEASE_BATCH:
            return super()._dispose()
        self.output.widget().layout().setEnabled(False)
        for _ in range(self._RELEASE_BATCH):
            views.pop().deleteLater()
        QTimer.singleShot(1, self, self._dispose)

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

    def _copy_markdown(self):
        self._copy(True)

    def _copy(self, markdown=False):
        text = page_text(self.snapshot(), markdown=markdown, source=self.page, clipboard=True)
        QApplication.clipboard().setText(text)


class CaptureReference(_DocumentTranslation):
    """只翻译本次截图快照，不订阅工作台的编辑、联动和导出。"""

    def __init__(self, owner, document):
        super().__init__(owner, document.preview, TranslationCache(), compact=True)
        document.changed.connect(self.close)
        if document.capture.tables:
            self.copy_table = AppButton("复制译表", icon="copy")
            self.copy_table.clicked.connect(self._choose_table)
            self._actions.insertWidget(self._actions.indexOf(self.copy), self.copy_table)
            self.progressChanged.connect(self._sync_table)
            self._sync_table()

    def _sync_table(self):
        self.copy_table.setVisible(self.copy.isEnabled())

    def _copy(self):
        page = self.snapshot()
        data = QMimeData()
        data.setText(page_text(page, clipboard=True))
        data.setHtml("".join(_block_html(block) for block in page.blocks))
        QApplication.clipboard().setMimeData(data)

    def _choose_table(self):
        tables = [block.document for block in self.snapshot().reading_order() if isinstance(block, TableBlock)]
        if len(tables) == 1:
            copy_capture_table(tables[0])
            return
        menu = QMenu(self)
        for i, table in enumerate(tables, 1):
            action = menu.addAction(f"复制第 {i} 张译表")
            action.triggered.connect(lambda checked=False, t=table: copy_capture_table(t))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.copy_table.mapToGlobal(self.copy_table.rect().bottomLeft()))


def _block_html(block):
    if isinstance(block, ColumnGroup):
        columns = ["".join(_block_html(b) for b in col.blocks) for col in block.columns]
        return "<table><tr>" + "".join(f'<td valign="top">{col}</td>' for col in columns) + "</tr></table>"
    if isinstance(block, TableBlock):
        return to_html(block.document, excel_clipboard=True)
    return "<p>" + escape(block.text).replace("\n", "<br>") + "</p>"
