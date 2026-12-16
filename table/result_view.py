"""结果表的独立滚动视口；保留原生表格编辑、选区与委托。"""

from PySide6.QtCore import (
    QItemSelection, QItemSelectionModel, QItemSelectionRange, QMimeData, Signal,
    QPoint, QPointF, Qt, Slot,
)
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QLabel, QStyleOptionViewItem, QTableWidget,
)

from styles import tokens as T
from ui import subscribe_theme
from . import export
from .model import CellMerge, GridSpec, TableCell, TableDocument


def _header_cursor(horizontal, mode):
    # 小箭头只画透明细线，避免遮住列名或行号。
    image = QPixmap(32, 32)
    image.fill(Qt.transparent)
    image.setDevicePixelRatio(2)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    color = QColor(T.THEMES[mode]["table_foreground"])
    painter.setPen(QPen(color, 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    points = [QPointF(8, 2), QPointF(8, 12), QPointF(4, 8), QPointF(8, 12), QPointF(12, 8)]
    if not horizontal:
        points = [QPointF(point.y(), point.x()) for point in points]
    painter.drawPolyline(QPolygonF(points))
    painter.end()
    return QCursor(image, 8 if horizontal else 12, 12 if horizontal else 8)


def _resize_sections(header, sizes):
    edge = 0.
    for index, size in enumerate(sizes):
        end = edge + size
        header.resizeSection(index, round(end) - round(edge))
        edge = end


class ResultTable(QTableWidget):
    """原生单元格编辑，连续选区不逐格绘制焦点框。"""

    geometryChanged = Signal()
    reveal = Signal()
    batchEdit = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ReviewTable")
        self.setFrameShape(QFrame.NoFrame)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.horizontalHeader().setSectionsClickable(True)
        self.verticalHeader().setSectionsClickable(True)
        self.horizontalHeader().setHighlightSections(True)
        self.verticalHeader().setHighlightSections(True)
        self.verticalHeader().setDefaultSectionSize(32)
        self.horizontalHeader().sectionHandleDoubleClicked.connect(self._fit_column)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._widths = []
        self._heights = []
        self._manual = False
        self._fit_key = None
        self._resizing = False
        for header in (self.horizontalHeader(), self.verticalHeader()):
            header.setMinimumSectionSize(1)
            header.sectionResized.connect(self._section_changed)
        self._placeholder = QLabel(self)
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._placeholder.hide()
        self._merge_origins = {}
        self.selectionModel().selectionChanged.connect(self._discard_merge_remainders)
        subscribe_theme(self._refresh_cursors)

    @Slot(str)
    def _refresh_cursors(self, mode):
        self.horizontalHeader().setCursor(_header_cursor(True, mode))
        self.verticalHeader().setCursor(_header_cursor(False, mode))

    def clearSpans(self):
        self._merge_origins.clear()
        super().clearSpans()

    def selectionCommand(self, index, event=None):
        command = super().selectionCommand(index, event)
        # 换选原选区内的一行或一列也只会发出减选信号，先区分它和 Ctrl 取消。
        if command & QItemSelectionModel.Clear:
            self._merge_origins.clear()
        return command

    def _span(self, merge):
        return QItemSelectionRange(self.model().index(merge.top, merge.left),
                                   self.model().index(merge.bottom - 1, merge.right - 1))

    def _discard_merge_remainders(self, selected, deselected):
        if not deselected or not self._merge_origins:
            return
        remainder = QItemSelection()
        for merge, original in tuple(self._merge_origins.items()):
            # Qt 取消行列只减去该行列。锚点或原选区被取消后，跨出去的补选部分也要撤销。
            original.merge(deselected, QItemSelectionModel.Deselect)
            span = self._span(merge)
            if original and not deselected.contains(span.topLeft()):
                continue
            del self._merge_origins[merge]
            # 换选另一行列时，覆盖位置可能正是用户新选的范围。
            if not selected:
                remainder.append(span)
        if remainder:
            self.selectionModel().select(remainder, QItemSelectionModel.Deselect)

    def _merges_in(self, area):
        # 覆盖格禁选，selectedIndexes() 会漏掉只碰到覆盖格的选区。
        merges = set()
        for row in range(area.top(), area.bottom() + 1):
            for column in range(area.left(), area.right() + 1):
                height, width = self.rowSpan(row, column), self.columnSpan(row, column)
                if height == width == 1:
                    continue
                # Qt 对合并区内任一点都返回左上角锚点。
                point = QPoint(self.columnViewportPosition(column), self.rowViewportPosition(row))
                anchor = self.indexAt(point)
                top, left = anchor.row(), anchor.column()
                merges.add(CellMerge(top, left, top + height, left + width))
        return merges

    def _expand_merges(self):
        merges = {}
        for area in self.selectionModel().selection():
            for merge in self._merges_in(area):
                merges.setdefault(merge, QItemSelection()).append(self._span(merge).intersected(area))

        extra = QItemSelection()
        for merge, parts in merges.items():
            # 重复复制不能把自动补全的格子当成用户原先选中的格子。
            self._merge_origins.setdefault(merge, parts)
            span = self._span(merge)
            if sum(part.width() * part.height() for part in parts) < span.width() * span.height():
                extra.append(span)
        if extra:
            self.selectionModel().select(extra, QItemSelectionModel.Select)
        return merges.keys()

    def copy_selection(self):
        merges = self._expand_merges()
        areas = self.selectedRanges()
        if not areas:
            return
        top = min(area.topRow() for area in areas)
        left = min(area.leftColumn() for area in areas)
        height = max(area.bottomRow() for area in areas) - top + 1
        width = max(area.rightColumn() for area in areas) - left + 1
        # 只向空矩形填入实际选中的锚点，避免带出不连续选区之间的内容。
        cells = [[TableCell()] * width for _ in range(height)]
        for item in self.selectedItems():
            cells[item.row() - top][item.column() - left] = TableCell(item.text())
        spans = tuple(CellMerge(m.top - top, m.left - left, m.bottom - top, m.right - left) for m in merges)
        grid = GridSpec(tuple(range(height + 1)), tuple(range(width + 1)), spans)
        document = TableDocument(grid, tuple(map(tuple, cells)))
        data = QMimeData()
        # 只复制当前单格时保留原生纯文本。范围选区（含取消行列后的剩余选区）走 TSV。
        if width == height == 1 and (top, left) == (self.currentRow(), self.currentColumn()):
            data.setText(self.currentItem().text())
        else:
            data.setText(export.to_tsv(document))
        data.setHtml(export.to_html(document, excel_clipboard=True, literal_formulas=True))
        QApplication.clipboard().setMimeData(data)

    def set_placeholder(self, text):
        self._placeholder.setText(text)
        self._placeholder.setVisible(bool(text))
        self._placeholder.raise_()
        self.geometryChanged.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._placeholder.setGeometry(self.rect())
        self.geometryChanged.emit()

    def focus_table(self):
        self.setFocus(Qt.OtherFocusReason)
        self.reveal.emit()

    def keyPressEvent(self, event):
        fill = event.key() == Qt.Key_D and event.modifiers() == Qt.ControlModifier
        clear = event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not event.modifiers()
        if (fill or clear) and self.state() != self.State.EditingState:
            self.batchEdit.emit(fill)
            event.accept()
            return
        if event.matches(QKeySequence.Copy) and self.state() != self.State.EditingState:
            self.copy_selection()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)
        # 单独按下 Ctrl、Shift 时组合键还没分发，不能先把画布拉回当前格。
        if event.isAccepted():
            self.reveal.emit()

    def _fit_column(self, column):
        # 委托按金额切换等宽字体，原生按当前换行宽度测量会低估长内容。
        width = 64
        for row in range(self.rowCount()):
            index = self.model().index(row, column)
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            self.itemDelegate().initStyleOption(option, index)
            metrics = QFontMetrics(option.font)
            for line in option.text.splitlines():
                width = max(width, metrics.horizontalAdvance(line) + 2 * T.SPACE_2 + 2)
        self.setColumnWidth(column, min(640, width))
        self.resizeRowsToContents()
        for row in range(self.rowCount()):
            self.setRowHeight(row, max(32, self.rowHeight(row)))

    def _section_changed(self, section, old, size):
        if self._resizing:
            return
        # 手动改行高或列宽后，下一次鼠标命中和滚动范围必须同步到编辑格。
        if self.state() == self.State.EditingState:
            self.updateGeometries()
        sizes = self._widths if self.sender() is self.horizontalHeader() else self._heights
        if section < len(sizes):
            if sizes is self._widths and old:
                self._manual = True
                self._widths = [self.columnWidth(i) for i in range(self.columnCount())]
            else:
                sizes[section] = size
                self._fit_key = None
            self.geometryChanged.emit()

    def measure(self, grid, reshaped):
        self._resizing = True
        if reshaped:
            self._manual = False
            self.resizeColumnsToContents()
            self._widths = []
            for column in range(grid.column_count):
                width = grid.vertical_lines[column + 1] - grid.vertical_lines[column]
                proportional = 240 * width / grid.vertical_lines[-1]
                measured = self.columnWidth(column) + T.SPACE_3
                self._widths.append(max(64, min(240, max(proportional, measured))))
        _resize_sections(self.horizontalHeader(), self._widths)
        self.resizeRowsToContents()
        self._heights = [max(32, self.rowHeight(i)) for i in range(self.rowCount())]
        _resize_sections(self.verticalHeader(), self._heights)
        self._resizing = False
        self._fit_key = None
        self.geometryChanged.emit()

    def align_row(self, output, row):
        # 译文换行只临时撑高结果行，关闭对照后仍用用户调过的行高。
        height = max(self._heights[row], output.sizeHintForRow(row))
        self._resizing = True
        self.setRowHeight(row, height)
        self._resizing = False
        output.setRowHeight(row, height)

    def fit_columns(self, available, amounts, output):
        vertical, horizontal = self.verticalHeader(), self.horizontalHeader()
        label = vertical.sizeHint().width()
        available = max(0, available - label - 2 - self.verticalScrollBar().sizeHint().width() * self.verticalScrollBar().isVisible())
        # 关闭后立即重开的译表可能与上一张同宽，但行高还没同步。
        key = available, (id(output), output.viewport().width()) if output is not None else None
        if self._fit_key == key and not amounts:
            return
        self._fit_key = key
        self._resizing = True
        # 表头和正文使用同一个逻辑宽度。只把最终边界取整，不把像素误差分摊回每一列。
        extra = 0 if self._manual or not self._widths else max(0, available - sum(self._widths)) / len(self._widths)
        columns = [width + extra for width in self._widths]
        heights = list(self._heights)
        # 预览临时扩格，不改用户列宽和行高。多留一个网格线及边界取整的空间。
        for (row, column), preview in amounts.items():
            if preview.status in ("changed", "ambiguous"):
                size = self.itemDelegate().amount_size(preview)
                columns[column] = max(columns[column], size.width() + 2)
                heights[row] = max(heights[row], size.height() + 2)
        _resize_sections(horizontal, columns)
        if output is None:
            _resize_sections(vertical, heights)
        self._resizing = False
        if output is not None:
            for row in range(self.rowCount()):
                self.align_row(output, row)
        self.updateGeometries()
        self.viewport().update()
