"""在截图的同一文字视口内排段落和原生表格，保留选字、查词与铺开动画。"""

from html import escape

from PySide6.QtCore import QMimeData, QSignalBlocker
from PySide6.QtGui import (
    QColor, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextLength, QTextTableFormat,
)
from PySide6.QtWidgets import QApplication

from number_summary import summarize_text
from ocr import OCRTextEdit
from styles import tokens as T
from ui import AppButton, show_toast

_GUTTER = T.WORKBENCH_PILL_HEIGHT + T.SPACE_1


def prepare_capture(image, results, cancelled):
    # 工具条每次截图都创建。推迟到 OCR 后台再加载表格模块与数值库。
    from table import capture_layout
    return capture_layout(image, results, cancelled)


def _copy_table(document):
    from table import copy_capture_table
    copy_capture_table(document)
    show_toast("已复制表格")


def _capture_mime(page):
    from table import TableBlock, to_html, to_tsv
    text, html = [], []
    for block in page.reading_order():
        if isinstance(block, TableBlock):
            text.append(to_tsv(block.document).removesuffix("\r\n"))
            html.append(to_html(block.document, excel_clipboard=True))
        else:
            text.append(block.text)
            html.append("<p>" + escape(block.text).replace("\n", "<br>") + "</p>")
    data = QMimeData()
    data.setText("\n\n".join(text))
    data.setHtml("".join(html))
    return data


def copy_capture(document):
    page = document.preview
    if page is None or not document.capture.tables:
        QApplication.clipboard().setText(document.capture_text())
        return
    from table import copy_capture_table
    blocks = list(page.reading_order())
    if len(blocks) == 1:
        copy_capture_table(blocks[0].document, trim=True)
    else:
        QApplication.clipboard().setMimeData(_capture_mime(page))


class CaptureEditor(OCRTextEdit):
    def __init__(self, mode, parent):
        super().__init__(mode, parent)
        self._tables = []
        self._button_bounds = []
        self._visible_buttons = set()
        self.document().documentLayout().documentSizeChanged.connect(self._index_buttons)
        self.verticalScrollBar().valueChanged.connect(self._place_buttons)

    def _clear_tables(self):
        for _, button, _ in self._tables:
            button.hide()
            button.deleteLater()
        self._tables.clear()
        self._button_bounds.clear()
        self._visible_buttons.clear()
        self._gutter = 0
        self.setReadOnly(False)

    def set_document(self, document):
        if document is None:
            self._clear_tables()
        super().set_document(document, restore_layout=document is None or document.preview is None)
        if document is None:
            self.document().setLayoutEnabled(True)

    def _load_document(self):
        page = self.document_model.preview
        if self.isReadOnly():
            self._clear_tables()
        if page is None:
            super()._load_document()
            self.setLineWrapMode(self.LineWrapMode.WidgetWidth)
            self.document().setLayoutEnabled(True)
            return
        from table import ColumnGroup
        self.setReadOnly(True)
        self._gutter = _GUTTER if self.document_model.capture.tables else 0
        self._columns_width = 0
        self.ensurePolished()
        self._loading = True
        with QSignalBlocker(self):
            self.clear()
            # 表格先填内容，等工具条确定最终列宽才打开排版，避免旧视口先排一遍整表。
            self.document().setLayoutEnabled(False)
            self.setLineWrapMode(self.LineWrapMode.FixedPixelWidth)
            self.document().setUndoRedoEnabled(False)
            self.spans = []
            items = {item.item_id: item for item in self.document_model.results}
            cursor = QTextCursor(self.document())
            cursor.beginEditBlock()
            for block in page.blocks:
                if isinstance(block, ColumnGroup):
                    self._columns(cursor, block, items)
                else:
                    self._block(cursor, block, items)
            cursor.endEditBlock()
            self.moveCursor(QTextCursor.Start)
        self._loading = False
        if len(self._tables) > 1:
            for i, (_, button, _) in enumerate(self._tables, 1):
                button.setToolTip(f"复制第 {i} 张表格")
        self._paint_marks()
        self.marksChanged.emit()

    def _columns(self, cursor, group, items):
        from table import TableBlock
        # 栏宽是原图物理像素。按字体量文字，避免高 DPI 截图把短栏撑满屏幕。
        widths = []
        for column in group.columns:
            widths.append(max(
                b.document.grid.column_count * T.OCR_COLUMN_MIN if isinstance(b, TableBlock)
                else min(self.fontMetrics().horizontalAdvance(b.text), T.OCR_TABLE_WIDTH)
                for b in column.blocks))
        self._columns_width = max(self._columns_width, sum(widths) + T.SPACE_2 * (len(widths) + 1))
        fmt = QTextTableFormat()
        fmt.setBorder(0)
        fmt.setCellSpacing(T.SPACE_2)
        fmt.setWidth(QTextLength(QTextLength.PercentageLength, 100))
        total = sum(c.width for c in group.columns)
        fmt.setColumnWidthConstraints([QTextLength(QTextLength.PercentageLength, c.width * 100 / total)
                                       for c in group.columns])
        row = cursor.insertTable(1, len(group.columns), fmt)
        for index, column in enumerate(group.columns):
            target = row.cellAt(0, index).firstCursorPosition()
            for block in column.blocks:
                self._block(target, block, items)
        cursor.movePosition(QTextCursor.End)

    def _block(self, cursor, block, items):
        from table import TableBlock
        if isinstance(block, TableBlock):
            self._add_table(cursor, block.document, items)
            return
        if cursor.block().text():
            cursor.insertBlock()
        fmt = QTextBlockFormat()
        fmt.setBottomMargin(T.SPACE_2)
        cursor.setBlockFormat(fmt)
        style = QTextCharFormat()
        if block.role == "heading":
            style.setFontWeight(QFont.DemiBold)
        self._insert(cursor, block.text, style, block.sources, items)

    def _insert(self, cursor, text, style, sources, items):
        start = cursor.position()
        cursor.insertText(text, style)
        offset = 0
        for source in sources:
            item = items[source.item_id]
            word = item.text[source.start:source.end].strip()
            at = text.find(word, offset)
            if at >= 0:
                # Qt 以 UTF-16 计数，表格的格界本身也各占一个位置。
                offset = at + len(word)
                begin = start + len(text[:at].encode("utf-16-le")) // 2
                self.spans.append((begin, begin + len(word.encode("utf-16-le")) // 2, item))

    def _add_table(self, cursor, document, items):
        fmt = QTextTableFormat()
        fmt.setBorder(T.HAIRLINE)
        fmt.setBorderStyle(QTextTableFormat.BorderStyle_Solid)
        fmt.setBorderBrush(QColor(T.THEMES[self._mode]["table_grid"]))
        fmt.setBorderCollapse(True)
        fmt.setTopMargin(T.SPACE_1)
        fmt.setBottomMargin(T.SPACE_1)
        fmt.setCellPadding(T.SPACE_2)
        fmt.setCellSpacing(0)
        grid = document.grid
        table = cursor.insertTable(grid.row_count, grid.column_count, fmt)
        for m in grid.merges:
            table.mergeCells(m.top, m.left, m.bottom - m.top, m.right - m.left)
        from table import has_header
        header = has_header(document)
        widths = [T.OCR_COLUMN_MIN] * grid.column_count
        for r, row in enumerate(document.cells):
            style = QTextCharFormat()
            if not r and header:
                style.setFontWeight(QFont.Bold)
            for c, cell in enumerate(row):
                if not cell.text:
                    continue
                target = table.cellAt(r, c)
                self._insert(target.firstCursorPosition(), cell.text, style,
                             [t.source for t in cell.tokens], items)
                width = self.fontMetrics().horizontalAdvance(cell.text) + 2 * T.SPACE_3
                widths[c] = max(widths[c], min(T.OCR_COLUMN_MAX, width // target.columnSpan()))
        button = AppButton("复制表格", self, kind="icon", icon="copy")
        button.hide()
        button.clicked.connect(lambda: _copy_table(document))
        self._tables.append((table, button, widths))
        # 嵌套在栏内的表结束后仍留在本栏，不能跳到整份文档末尾。
        cursor.setPosition(table.lastPosition() + 1)

    def preferred_width(self):
        natural = max((sum(widths) for _, _, widths in self._tables), default=0)
        content = max(natural, self._columns_width, T.OCR_TABLE_WIDTH)
        return content + self._gutter + 2 * T.GEMINI_METRICS["rowPadding"] + T.SPACE_3 + T.SCROLL_EXTENT

    def content_height(self, width, limit):
        if self.isReadOnly():
            self._fit_tables(width - self._gutter)
        return super().content_height(width, limit)

    def _measure_body(self, width, limit):
        if not self.isReadOnly():
            return super()._measure_body(width, limit)
        # 行高下界已超过上限就不用查询整页高度；小页直接复用已排好的富文档。
        line = self.fontMetrics().lineSpacing()
        if (len(self.document_model.preview.blocks) * line >= limit or
                any(table.rows() * (line + 2 * T.SPACE_2) >= limit for table, _, _ in self._tables)):
            return limit
        return min(limit, self.document().size().height())

    def _fit_tables(self, width):
        if self.document().isLayoutEnabled() and self.lineWrapColumnOrWidth() == width:
            return
        # 缩到最小可读列宽后改为内部滚动，避免多列金额挤成逐字竖排。
        available = width - 2 * self.document().documentMargin() - T.SPACE_1
        self._loading = True
        with QSignalBlocker(self):
            self.document().setLayoutEnabled(False)
            for table, _, widths in self._tables:
                fmt = table.format()
                floor = T.OCR_COLUMN_FLOOR
                extra = [w - floor for w in widths]
                room = available
                parent = table.parentFrame()
                if parent != self.document().rootFrame():
                    column = parent.cellAt(table.firstPosition() - 1).column()
                    share = parent.format().columnWidthConstraints()[column].rawValue()
                    room = (available - (parent.columns() + 1) * T.SPACE_2) * share / 100
                scale = max(0, room - len(widths) * floor) / sum(extra)
                columns = [QTextLength(QTextLength.FixedLength, floor + int(w * scale)) for w in extra]
                if columns != fmt.columnWidthConstraints():
                    fmt.setColumnWidthConstraints(columns)
                    table.setFormat(fmt)
            # 显隐滚动条会连续改变 viewport 宽度；用已预扣滚动条的宽度，只排一次。
            self.setLineWrapColumnOrWidth(width)
            self.document().setLayoutEnabled(True)
        self._loading = False

    def _index_buttons(self):
        # 几何只随文档重排变化，滚动不问 Qt 各个表格框的位置。
        layout = self.document().documentLayout()
        self._button_bounds = [(layout.frameBoundingRect(table), button) for table, button, _ in self._tables]
        self._place_buttons()

    def _place_buttons(self):
        view = self.viewport().geometry()
        offset = self.verticalScrollBar().value() + T.SPACE_2
        visible = set()
        next_top = 0
        for rect, button in self._button_bounds:
            if rect.bottom() < offset or rect.top() > offset + view.height():
                continue
            # 同一栏组内的多张表可能从同一行开始，复制按钮按阅读顺序错开。
            top = max(next_top, round(rect.top()) - offset)
            if rect.bottom() - offset >= button.height() and top + button.height() <= view.height():
                visible.add(button)
                button.move(view.right() + T.SPACE_1, view.top() + top)
                button.show()
                next_top = top + button.height() + T.SPACE_1
        for button in self._visible_buttons - visible:
            button.hide()
        self._visible_buttons = visible

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_buttons()

    def set_mode(self, mode):
        super().set_mode(mode)
        self._loading = True
        for table, _, _ in self._tables:
            fmt = table.format()
            fmt.setBorderBrush(QColor(T.THEMES[mode]["table_grid"]))
            table.setFormat(fmt)
        self._loading = False

    def _numbers(self):
        if not self.isReadOnly():
            return super()._numbers()
        cursor = self.textCursor()
        if not self._tables:
            return summarize_text(cursor.selection().toPlainText() if cursor.hasSelection()
                                  else self.document_model.capture_text())
        from table import summarize_selection
        blocks = self.document_model.capture.tables
        # Qt 跨格选择返回矩形。始终在完整原表上判列类型，跨多表不猜求和范围。
        if cursor.hasComplexSelection():
            for (table, _, _), block in zip(self._tables, blocks):
                if cursor.currentTable() == table:
                    top, rows, left, columns = cursor.selectedTableCells()
                    grid = block.document.grid
                    selected = {grid.anchor(r, c) for r in range(top, top + rows)
                                for c in range(left, left + columns)}
                    return summarize_selection(block.document, selected)
        if len(blocks) != 1:
            return None
        table = self._tables[0][0]
        if cursor.hasSelection() and (cursor.selectionStart() > table.firstPosition()
                                      or cursor.selectionEnd() < table.lastPosition()):
            return None
        document = blocks[0].document
        return summarize_selection(document, ((r, c) for r, row in enumerate(document.cells)
                                              for c in range(len(row))))

    def createMimeDataFromSelection(self):
        cursor = self.textCursor()
        if (self.isReadOnly() and cursor.selectionStart() == 0
                and cursor.selectionEnd() == self.document().characterCount() - 1):
            if self._tables:
                return _capture_mime(self.document_model.preview)
            data = QMimeData()
            data.setText(self.document_model.capture_text())
            return data
        return super().createMimeDataFromSelection()
