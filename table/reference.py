"""工作台全文快照和对照高亮。两边的原生选区、光标与撤销历史各自保留。"""

from dataclasses import replace
import re

from PySide6.QtCore import QEvent, QItemSelectionRange, QObject, QRect, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPen, QTextCursor, QTextFormat
from PySide6.QtWidgets import QApplication, QFrame, QHeaderView, QMenu, QSpacerItem, QStyle, QTextEdit

from styles import tokens as T
from ui import AppButton, StreamCellDelegate, TranslationPreview, TranslationTask, menu_icon, subscribe_theme, translation_installed
from .document import escape_text
from .excel import output_type
from .export import selection_document


def markdown_button(slot):
    button = AppButton("复制 Markdown")
    button.setToolTip("复制当前页 Markdown，复杂表格需要接收端支持 HTML")
    button.clicked.connect(slot)
    return button


def _chunks(line):
    # 单次请求上限为 3000 字、含提示 3800 字节。超长段优先在句尾或词间切分。
    while len(line) > 3000 or len(line.encode()) > 3600:
        limit = len(line[:3000].encode()[:3600].decode(errors="ignore"))
        breaks = re.finditer(r"[。！？!?]|\.(?=\s)|\s", line[:limit])
        end = max((m.end() for m in breaks if m.end() >= limit // 2), default=limit)
        yield line[:end]
        line = line[end:]
    if line:
        yield line


def _parts(lines):
    for number, line in enumerate(lines):
        if number:
            yield "\u2029"
        yield from _chunks(line)


def _ranges(lines):
    # Qt 光标按 UTF-16 计数。软换行和段落符各占一个位置，模型自己的换行计入段内长度。
    start = 0
    for line in lines:
        end = start + len(line.encode("utf-16-le")) // 2
        yield start, end if line.strip() else start
        start = end + 1


class _ParagraphClient:
    """仅原文分段器能写入 U+2029，模型段内的换行不改变段号。"""

    def __init__(self, client):
        self.client = client

    def translate(self, text, source, target, cancel, *, on_delta, on_stage):
        result = self.client.translate(
            text, source, target, cancel, on_stage=on_stage,
            on_delta=lambda chunk: on_delta(chunk.replace("\u2029", "\n")))
        return result.replace("\u2029", "\n")


class WorkbenchReference(TranslationPreview):
    progressChanged = Signal()

    def __init__(self, *args, **kwargs):
        self._bypass_cache = False
        self._force_refresh = False
        super().__init__(*args, **kwargs)
        if not self.cells and not self.compact:
            self.markdown = markdown_button(self._copy_markdown)
            self._actions.insertWidget(self._actions.indexOf(self.copy), self.markdown)
            self.changed.connect(self._sync_markdown)
            self._sync_markdown()

    def _sync_markdown(self):
        self.markdown.setVisible(self.task is None and self.copy.isEnabled() and self.retry.isHidden())

    def _progress_text(self):
        return f"翻译中 {self.completed}/{self.total} {'格' if self.cells else '段'}"

    def _state(self, message, error=False):
        super()._state(message, error)
        self.progressChanged.emit()

    def _retry(self):
        # 用户显式点「重新翻译」必须跳过会话缓存重新调用引擎，成功后再回写新译文。
        self._force_refresh = True
        self._start()

    def _start(self):
        self._bypass_cache = self._force_refresh
        self._force_refresh = False
        self._cancel()
        self.copy.setEnabled(False)
        self.settings.hide()
        if not any(t.strip() for t in self.texts):
            self._state("当前表格为空，没有可翻译的内容。" if self.cells else "当前没有可翻译的文字。")
            self.retry.hide()
            return
        session = self._session
        managing = session.package_action in {"import", "download"} and session.package_success is None
        if managing:
            super()._start()
            return
        if not translation_installed()[0]:
            # 表格术语表命中格可以脱离模型直出，剩余格仍在下一步保持原有未安装提示。
            from translation import load_glossary
            glossary = load_glossary()
            if (not self.cells and not getattr(self, "_allow_glossary_without_package", False)) or not glossary.enabled:
                super()._start()
                return
        self.completed = 0
        self._translate()

    def _submit(self, text, direction, parts):
        self.task = TranslationTask.for_text(text, direction, parts)
        self.task.streamed.connect(self._delta)
        self.task.updated.connect(self._cell_update if self.cells else self._update)
        self.task.progress.connect(self._cell_progress if self.cells else self._progress)
        self.task.finished.connect(
            self._cell_finished if self.cells else getattr(self, "_text_finished", self._finished)
        )
        self._begin_stream()
        if self.cells:
            self.task.start()
        else:
            self.task.partFinished.connect(self._part_finished)
            self.task.client = _ParagraphClient(self._session.client)
            self._session.submit(self.task)


class TextReference(WorkbenchReference):
    def __init__(self, pane, *, cache=None):
        raw = pane._text.document().toRawText().replace("\u00a0", " ")
        self.lines = re.split("[\u2028\u2029\n]", raw)
        self.source_ranges = list(_ranges(self.lines))
        self.cache = cache
        self._resolved = {}
        self._missed = []
        self._package_id = ""
        self._task_direction = None
        self._has_cache_hit = False
        super().__init__(pane, text="\n".join(self.lines))

    def _copy_markdown(self):
        QApplication.clipboard().setText(escape_text(self.output.toPlainText()).replace("\n", "  \n"))

    def _start(self):
        self.appending = False
        self.output_ranges = []
        self._resolved = {}
        self._missed = []
        self._task_direction = None
        self._has_cache_hit = False
        super()._start()

    @staticmethod
    def _detect_direction(text):
        from translation import TranslationError, detect_direction
        try:
            return detect_direction(text)
        except TranslationError:
            return None

    def _merge(self, stream_text):
        merged = dict(self._resolved)
        parts = stream_text.replace("\r\n", "\n").replace("\r", "\n").split("\u2029")
        for (index, _), translated in zip(self._missed, parts):
            merged[index] = translated
        return "\u2029".join(merged[i] for i in range(len(self.lines)))

    def _summary_message(self):
        from translation import check_result

        for index, source in enumerate(self.lines):
            if not source.strip():
                continue
            warning = check_result(source, self._resolved.get(index, "")).warning
            if warning:
                return warning, True
        return "已完成", False

    def _translate(self):
        import translation

        self.output.clear()
        self._package_id = translation.PACKAGE_ID
        # 缓存键与实际提交给 _Translate 的整任务方向严格一致，避免混合中英时按单行错方向污染缓存。
        self._task_direction = self.direction.current_value or self._detect_direction(self.texts[0])
        self._resolved = {}
        self._missed = []
        self._has_cache_hit = False
        for index, line in enumerate(self.lines):
            if not line.strip():
                self._resolved[index] = line
                continue
            cached = (self.cache.get(self._package_id, self._task_direction, line)
                      if not self._bypass_cache and self.cache is not None and self._task_direction is not None
                      else None)
            if cached is not None:
                self._resolved[index] = cached
                self._has_cache_hit = True
            else:
                self._resolved[index] = ""
                self._missed.append((index, line))
        if not self._missed:
            merged = "\u2029".join(self._resolved[i] for i in range(len(self.lines)))
            self.total = 0
            self.task = None
            note, hint = self._summary_message()
            self._render_result(0, merged, note, hint)
            self._state(note)
            return
        if self._has_cache_hit:
            missed_lines = [line for _, line in self._missed]
            parts = tuple(_parts(missed_lines))
            text = "\u2029".join(missed_lines)
        else:
            # 冷启动保留原样分段，避免流式输出提前填入末尾空行。
            parts = tuple(_parts(self.lines))
            text = self.texts[0]
        # 空白和段落分隔符直接传给预览，不会提交给离线模型。
        self.total = sum(bool(part.strip()) for part in parts)
        self._submit(text, self._task_direction, parts)

    @Slot()
    def _part_finished(self):
        if self.sender() is self.task:
            self.completed += 1
            self.status.setText(self._progress_text())
            self.progressChanged.emit()

    def _show_text(self, text):
        if self._has_cache_hit:
            text = self._merge(text)
        super()._show_text(text)

    @Slot(str, bool)
    def _text_finished(self, message, success):
        if self.sender() is not self.task:
            return
        if success and not self.task.cancel.is_set() and self._result is not None:
            result, _, _ = self._result
            translated_lines = result.replace("\r\n", "\n").replace("\r", "\n").split("\u2029")
            if self._has_cache_hit:
                for (index, source_line), translated in zip(self._missed, translated_lines):
                    if self.cache is not None and self._task_direction is not None:
                        self.cache.put(self._package_id, self._task_direction, source_line, translated)
                    self._resolved[index] = translated
            else:
                for index, source_line in self._missed:
                    if index < len(translated_lines):
                        translated = translated_lines[index]
                        if self.cache is not None and self._task_direction is not None:
                            self.cache.put(self._package_id, self._task_direction, source_line, translated)
                        self._resolved[index] = translated
            # 合并命中段与新译段后统一复核全部行，避免部分命中吞掉数字核对警示。
            message, hint = self._summary_message()
            self._result = result, message, hint
        super()._finished(message, success)

    def _append_text(self, result):
        # QTextEdit 会把末尾光标推到新增文字末端。只让用户自己的光标变化请求定位。
        cursor = self.output.textCursor()
        position = cursor.position()
        keep = self.output.hasFocus() and not cursor.hasSelection()
        self.appending = True
        super()._append_text(result)
        if keep and cursor.position() != position:
            cursor.setPosition(min(position, self.output.document().characterCount() - 1))
            self.output.setTextCursor(cursor)
        self.appending = False

    def _render_result(self, index, result, note, hint):
        result = result.replace("\r\n", "\n").replace("\r", "\n")
        self.output_ranges = list(_ranges(result.split("\u2029")))
        super()._render_result(index, result.replace("\u2029", "\n"), note, hint)


class TableReference(WorkbenchReference):
    def __init__(self, owner, *, document, types, cells, spans, show_address, cache=None):
        from translation import TranslationError, detect_direction, skip_reason
        # 入口只判定原格一次。拆段后即使是数字或单个英文词，仍按整格方向翻译。
        self.document = document
        self.types = types
        self.show_address = show_address
        self.cache = cache
        self._key = None
        self._pending_translation = None
        self.directions = []
        for _, _, _, text in cells:
            reason = skip_reason(text)
            direction = None
            translatable = not reason
            if translatable:
                try:
                    direction = detect_direction(text)
                except TranslationError as exc:
                    reason = str(exc)
            self.directions.append((translatable, direction, reason))
        extent = document.grid.row_count, document.grid.column_count
        super().__init__(owner, cells=cells, extent=extent, spans=spans)
        self.output.setContextMenuPolicy(Qt.CustomContextMenu)
        self.output.customContextMenuRequested.connect(self._selection_menu)

    def _selected_anchors(self):
        # 列头选区可能只穿过合并格的覆盖部分，那里没有 QTableWidgetItem。
        selected = {self.document.grid.anchor(r, c) for area in self.output.selectedRanges()
                    for r in range(area.topRow(), area.bottomRow() + 1)
                    for c in range(area.leftColumn(), area.rightColumn() + 1)}
        return selected if any(self.output.item(*pos).text().strip() for pos in selected) else set()

    def _selection_menu(self, point):
        menu = QMenu(self.output)
        action = menu.addAction(menu_icon("copy"), "复制选中译文", self._copy_focused)
        action.setShortcut(QKeySequence.Copy)
        action.setEnabled(bool(self._selected_anchors()))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.output.viewport().mapToGlobal(point))

    def _copy_focused(self):
        if selected := self._selected_anchors():
            self._copy_table(selected)

    def _copy(self):
        self._copy_table(None)

    def _copy_table(self, selected):
        from .workbench import copy_capture_table

        # 译后列名可能不再能判定编号，按原文整列和单格覆盖锁定导出类型。
        cells = [list(row) for row in self.document.cells]
        for item in self.output.entries:
            r, c = item.row(), item.column()
            cell = cells[r][c]
            cells[r][c] = replace(cell, text=item.text(), export_type=output_type(cell, self.types[c]))
        document = replace(self.document, cells=tuple(map(tuple, cells)))
        if selected is not None:
            document = selection_document(document, selected, flatten=False, types=self.types)
        copy_capture_table(document, trim=selected is not None and document.grid.row_count == document.grid.column_count == 1)

    def _translate(self):
        import translation
        from translation import load_glossary

        for item in self.output.entries:
            item.setText("")
            item.setData(Qt.UserRole, "")
            item.setData(Qt.ForegroundRole, None)
            item.setToolTip("")
        self.hints.clear()
        self.skipped = []
        self.completed = 0
        self._glossary = load_glossary()
        self._glossary.ensure_current()
        self._direct_results = {}
        package_id = translation.PACKAGE_ID
        queue = []
        total = 0
        for index, text in enumerate(self.texts):
            translatable, detected, reason = self.directions[index]
            direction = self.direction.current_value or detected
            if direction is None:
                try:
                    direction = translation.detect_direction(text)
                except translation.TranslationError:
                    pass
            direct = self._glossary.lookup(text, direction)
            if direct is not None:
                self._direct_results[index] = direct
                queue.append((index, text, None, "术语表直出", False))
                continue
            if not translatable or not direction:
                queue.append((index, text, None, reason if translatable else "跳过 · " + reason, translatable))
                continue
            cached = (self.cache.get(package_id, direction, text, self._glossary.fingerprint)
                      if not self._bypass_cache and self.cache is not None else None)
            queue.append((index, text, (package_id, direction, text), "", False))
            if cached is None:
                total += 1
        self.total = total
        self.remaining = iter(queue)
        self._next_cell()

    def _next_cell(self):
        import translation

        for self.index, text, self._key, note, is_skipped in self.remaining:
            if self._key is None:
                if self.index in self._direct_results:
                    super()._render_result(self.index, self._direct_results[self.index], note, False)
                    continue
                if is_skipped:
                    self.skipped.append(self.cells[self.index][2])
                    note = "跳过 · " + note
                super()._render_result(self.index, text, note, False)
                continue
            cached = (self.cache.get(*self._key, self._glossary.fingerprint)
                      if not self._bypass_cache and self.cache is not None else None)
            if cached is not None:
                checked = translation.check_result(text, cached)
                super()._render_result(self.index, checked.text, checked.warning or "已翻译", bool(checked.warning))
                continue
            if not translation_installed()[0]:
                self.task = None
                self.settings.show()
                self._state("尚未安装离线翻译包，请前往设置下载或导入本地 ZIP。", error=True)
                return
            self._pending_translation = None
            self._submit(text, self._key[1], _chunks(text))
            return
        self.task = None
        message = "已完成"
        if self.hints:
            message += f" · {len(self.hints)} 格待核对数字、金额符号、日期或编号"
        if self.skipped:
            message += " · " + "、".join(self.skipped) + " 无法识别语言，已保留原文"
        self._state(message)

    @Slot(str)
    def _cell_progress(self, message):
        # 表格位置包含跳过的数字和空格，不能当成模型处理的格数。
        position = self.cells[self.index][2] if self.show_address else f"第 {self.index + 1}/{len(self.cells)} 格"
        super()._progress(f"{position} · {message}")

    @Slot(int, str, str, bool)
    def _cell_update(self, index, result, note, hint):
        if self.sender() is self.task:
            self._pending_translation = result
        super()._update(self.index, result, note, hint)

    def _render_result(self, index, result, note, hint):
        super()._render_result(self.index, result, note, hint)

    @Slot(str, bool)
    def _cell_finished(self, message, success):
        task = self.sender()
        if task is not self.task:
            return
        if not success or task.cancel.is_set():
            super()._finished(f"{self.cells[self.index][2]} · {message}", success)
            return
        if self.cache is not None and self._key is not None and self._pending_translation is not None:
            self.cache.put(*self._key, self._pending_translation, self._glossary.fingerprint)
        self.completed += 1
        # 共享翻译服务在本轮 finished 的后续槽中释放任务，再接下一格。
        QTimer.singleShot(0, self, lambda: self._drain(self._next_cell) if self.task is task else None)


def link_color():
    mode = QApplication.instance().property("theme_mode") or "light"
    if mode == "light":
        return QColor(T.GEMINI[mode]["selected"])
    # 联动用半透明提示灰，直接叠深色选区底会融入卡片。
    color = QColor(T.GEMINI[mode]["note"])
    color.setAlphaF(.32)
    return color


def draw_link_frame(painter, rect):
    mode = QApplication.instance().property("theme_mode") or "light"
    colors = T.THEMES[mode]
    painter.save()
    painter.setPen(QPen(QColor(colors["table_selection_text"] if mode == "dark" else T.GEMINI[mode]["text"]), 2))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(rect.adjusted(2, 2, -2, -2))
    painter.restore()


class ReferenceDelegate(StreamCellDelegate):
    linked = ()

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if option.state & QStyle.State_Selected and any(
                area.contains(index.column(), index.row()) for area in self.linked):
            draw_link_frame(painter, option.rect)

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
            self.output.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
            self.output.verticalHeader().setMinimumSectionSize(1)
            self.output.cellChanged.connect(self._translated)
            self.scroll_y = source.verticalScrollBar().value()
            self.gaps = {}
        else:
            self.edges = {}
            panel.changed.connect(self._updated)
            subscribe_theme(self._updated, initial=False)
        for view in (source, self.output):
            view.viewport().installEventFilter(self)
            if panel.cells:
                layout = view.parentWidget().layout()
                gap = QSpacerItem(0, 0)
                layout.insertSpacerItem(layout.indexOf(view) + 1, gap)
                self.gaps[view] = gap
                view.verticalScrollBar().rangeChanged.connect(space.schedule)
                view.verticalScrollBar().valueChanged.connect(self._scrolled)
                view.currentCellChanged.connect(self._changed)
                view.itemSelectionChanged.connect(self._changed)
            else:
                edge = QFrame(view.viewport())
                edge.setObjectName("ReferenceEdge")
                edge.setAttribute(Qt.WA_TransparentForMouseEvents)
                edge.hide()
                self.edges[view] = edge
                view.verticalScrollBar().valueChanged.connect(self._updated)
                view.cursorPositionChanged.connect(self._changed)
                view.selectionChanged.connect(self._changed)
        selected = source.selectionModel().hasSelection() if panel.cells else source.textCursor().hasSelection()
        if selected:
            self._request(source)

    def _translated(self, row, column):
        if self.space.panel is self.panel:
            self.source.align_row(self.output, row)

    def _scrolled(self, value):
        bar = self.sender()
        if not bar.isVisible() or value == self.scroll_y:
            return
        peer = self.output if bar is self.source.verticalScrollBar() else self.source
        # Qt 分轮更新表头和滚动范围，不能让临时缩短的滚动条把另一栏拉回去。
        if peer.isVisible() and peer.verticalScrollBar().maximum() != bar.maximum():
            return
        self.scroll_y = value
        if peer.isVisible():
            peer.verticalScrollBar().setValue(value)

    def align_tables(self):
        # 两栏的页签、提示行和横向滚动条各占不同高度。给正文较高的一侧留白，表底才有相同的滚动余量。
        heights = {view: view.viewport().height() + gap.sizeHint().height()
                   for view, gap in self.gaps.items() if view.isVisible()}
        for view, height in heights.items():
            gap = self.gaps[view]
            extra = height - min(heights.values())
            if gap.sizeHint().height() != extra:
                gap.changeSize(0, extra)
                layout = view.parentWidget().layout()
                layout.invalidate()
                layout.activate()
            view.verticalScrollBar().setValue(self.scroll_y)

    def _clear(self):
        self.refresh.stop()
        self.active = self.pending = None
        for view in (self.source, self.output):
            view.viewport().removeEventFilter(self)
            if self.panel.cells:
                view.verticalScrollBar().rangeChanged.disconnect(self.space.schedule)
                view.verticalScrollBar().valueChanged.disconnect(self._scrolled)
                view.currentCellChanged.disconnect(self._changed)
                view.itemSelectionChanged.disconnect(self._changed)
                view.parentWidget().layout().removeItem(self.gaps[view])
            else:
                view.verticalScrollBar().valueChanged.disconnect(self._updated)
                view.cursorPositionChanged.disconnect(self._changed)
                view.selectionChanged.disconnect(self._changed)
        if self.panel.cells:
            self.output.cellChanged.disconnect(self._translated)
            self.source.itemDelegate().linked = ()
            self.source.viewport().update()
        else:
            self.panel.changed.disconnect(self._updated)
            _mark(self.source)
            for edge in self.edges.values():
                edge.hide()
                edge.deleteLater()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            if self.panel.cells:
                self.space.schedule()
            else:
                self._updated()
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            self._request(self.source if obj is self.source.viewport() else self.output)
        return False

    def _changed(self):
        view = self.sender()
        if view is self.output and not self.panel.cells and self.panel.appending:
            return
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
        if self.space.panel is not self.panel or self.space.composing:
            return
        view = self.active
        target = self.output if view is self.source else self.source
        if self.panel.cells:
            rect = self._cells(view, target)
        else:
            rect = self._text(view, target)
        # 流式增量只刷新标记，用户主动定位才滚动另一栏。
        if rect and self.pending is view and not QApplication.mouseButtons():
            self.pending = None
            for bar, pos, edge, size in (
                (target.verticalScrollBar(), rect.top(), rect.bottom(), target.viewport().height()),
                (target.horizontalScrollBar(), rect.left(), rect.right(), target.viewport().width()),
            ):
                if self.panel.cells and bar.orientation() == Qt.Vertical:
                    continue
                if pos < 0 or edge >= size:
                    bar.setValue(bar.value() + pos - max(0, (size - (edge - pos)) // 2))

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
        self.edges[view].hide()
        edge = self.edges[target]
        cursor = view.textCursor()
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        source, output = self.panel.source_ranges, self.panel.output_ranges
        pairs = zip(source, output) if view is self.source else zip(output, source)
        matches = []
        for (left, right), (first, last) in pairs:
            if left == right or first == last:
                continue
            if (left <= start <= right if start == end else left < end and right > start):
                matches.append((first, last))
        if not matches:
            edge.hide()
            _mark(target)
            return
        mark = QTextCursor(target.document())
        mark.setPosition(matches[0][0])
        rect = target.cursorRect(mark)
        mark.setPosition(matches[-1][1], QTextCursor.KeepAnchor)
        _mark(target, mark)
        # 原生选区会遮住 ExtraSelection 的底色，在文字左侧留白处另标出对应行。
        selected = target.textCursor()
        overlap = selected.hasSelection() and (selected.selectionStart() < mark.selectionEnd()
                                               and selected.selectionEnd() > mark.selectionStart())
        if overlap:
            bottom = target.cursorRect(mark).bottom()
            edge.setGeometry(0, rect.top(), 2, bottom - rect.top() + 1)
        edge.setVisible(overlap)
        return rect
