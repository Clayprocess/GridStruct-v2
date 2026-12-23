"""结果表的独立滚动视口；保留原生表格编辑、选区与委托。"""

from PySide6.QtCore import (
    QItemSelection, QItemSelectionModel, QItemSelectionRange, QSignalBlocker, Signal,
    QPoint, QPointF, Qt, Slot,
)
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QLabel, QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
)

from dictionary import finance_entry
from styles import tokens as T
from ui import subscribe_theme
from .workbench import copy_capture_table
from .freeze import Divider, FrozenPanes
from .model import CORRECTED, CellMerge
from .validation import Kind, severity
from .workbench import SEVERITY_ROLE


def total_mismatches(findings):
    return [item for items in findings.values() for item in items
            if item.pending and item.kind == Kind.TOTAL_MISMATCH]


def cell_tip(cell, items):
    lines = []
    for item in items:
        if item.is_total:
            lines.append(item.message)
        elif item.pending:
            lines.append(f"待核对：{item.message}，请核对内容。")
    if cell.export_type != "auto":
        lines.append("导出类型：" + ("数值（无法安全转换时保留原文）" if cell.export_type == "number" else "文本"))
    if cell.status == CORRECTED:
        lines.append(f"已修改（原识别：{cell.original_text or '（空）'}）")
    if entry := finance_entry(cell.text.strip()):
        lines.append(entry["result"])
    return "\n".join(lines)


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

    headerMenu = Signal(object, QPoint)
    freezeChanged = Signal(int, int)
    geometryChanged = Signal()
    reveal = Signal()
    batchEdit = Signal(bool)
    pasteCells = Signal()

    def __init__(self, selection_document, parent=None):
        super().__init__(parent)
        self._selection_document = selection_document
        # freeze_counts 为当前网格中合法的边界，frozen 只取当前窗口放得下的部分。
        self.freeze_counts = self.frozen = (0, 0)
        self.panes = None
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
            self.connect_header_menu(header)
            header.setMinimumSectionSize(1)
            header.sectionResized.connect(self._section_changed)
        self._placeholder = QLabel(self)
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._placeholder.hide()
        self._merge_origins = {}
        self.selectionModel().selectionChanged.connect(self._discard_merge_remainders)
        self.row_divider = Divider(self, True)
        self.column_divider = Divider(self, False)
        subscribe_theme(self._refresh_cursors)

    def set_review_cell(self, row, column, cell, covered, items):
        item = self.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            self.setItem(row, column, item)
        item.setText(cell.text)
        item.setTextAlignment(Qt.AlignVCenter | (Qt.AlignRight if column > 0 else Qt.AlignLeft))
        item.setFlags(Qt.NoItemFlags if covered else Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        self._set_findings(item, cell, items)

    def refresh_cells(self, document, positions, findings, resize):
        with QSignalBlocker(self):
            for pos in positions:
                item = self.item(*pos)
                cell = document.cell(*pos)
                item.setText(cell.text)
                self._set_findings(item, cell, findings.get(pos, ()))
        if resize:
            self._resizing = True
            for r in {r for r, _ in positions}:
                height = max(32, self.sizeHintForRow(r))
                self._heights[r] = height
                self.setRowHeight(r, height)
            self._resizing = False
            self.layout_panes()

    def end_preview(self):
        # 金额预览会临时扩列；退出时先恢复宽度，再测量改字行的换行高度。
        self._fit_key = None
        self.fit_columns(self.width(), {}, None)

    def refresh_findings(self, document, before, after):
        # Qt 收到 dataChanged 即用旧值重置编辑器，即使只改底色也要阻断模型信号。
        with QSignalBlocker(self.model()):
            for pos in before.keys() | after.keys():
                if before.get(pos) != after.get(pos):
                    self._set_findings(self.item(*pos), document.cell(*pos), after.get(pos, ()))
        self.viewport().update()
        if self.panes:
            for view in self.panes.views:
                view.viewport().update()

    @staticmethod
    def _set_findings(item, cell, items):
        pending = [finding for finding in items if finding.pending]
        item.setData(SEVERITY_ROLE, severity(pending) if pending else None)
        item.setToolTip(cell_tip(cell, items))

    def set_frozen(self, rows, columns):
        self.apply_freeze(self.grid, (rows, columns))
        self.freezeChanged.emit(*self.freeze_counts)

    def apply_freeze(self, grid, counts):
        self.cancel_freeze()
        self.grid = grid
        self.freeze_counts = grid.freeze_panes(*counts) if grid else (0, 0)
        if any(self.freeze_counts):
            if not self.panes:
                self.panes = FrozenPanes(self)
            self.panes.sync(grid)
        self.layout_panes()

    def connect_header_menu(self, header):
        if header.orientation() == Qt.Horizontal:
            header.setToolTip("双击边线适宽 · 右键管理列")
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(lambda point: self.headerMenu.emit(header, point))

    def layout_panes(self):
        rows = self.row_divider.fit(self.freeze_counts[0])
        columns = self.column_divider.fit(self.freeze_counts[1])
        self.frozen = rows, columns
        w = self.horizontalHeader().sectionPosition(columns) if columns else 0
        h = self.verticalHeader().sectionPosition(rows) if rows else 0
        if self.panes:
            self.panes.layout(w, h)
            if self.state() == self.State.EditingState:
                self.updateEditorGeometries()
        self.row_divider.place(h)
        self.column_divider.place(w)

    def cancel_freeze(self):
        return self.row_divider.cancel() or self.column_divider.cancel()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if self.panes and any(self.frozen):
            self.panes.scrolled()
            if self.state() == self.State.EditingState:
                self.updateEditorGeometries()

    def indexAt(self, point):
        if any(self.frozen):
            point = QPoint(point)
            if 0 <= point.x() < self.horizontalHeader().sectionPosition(self.frozen[1]):
                point.setX(point.x() - self.horizontalOffset())
            if 0 <= point.y() < self.verticalHeader().sectionPosition(self.frozen[0]):
                point.setY(point.y() - self.verticalOffset())
        return super().indexAt(point)

    def visualRect(self, index):
        rect = super().visualRect(index)
        if index.isValid():
            if index.column() < self.frozen[1]:
                rect.translate(self.horizontalOffset(), 0)
            if index.row() < self.frozen[0]:
                rect.translate(0, self.verticalOffset())
        return rect

    def reveal_covered(self, index):
        # 冻结层与下方正文共用坐标，写入前先露出被它挡住的正文格。
        if not any(self.frozen):
            return False
        rect = self.visualRect(index)
        rows, columns = self.frozen
        if ((index.row() >= rows and rect.y() < self.verticalHeader().sectionPosition(rows))
                or (index.column() >= columns and rect.x() < self.horizontalHeader().sectionPosition(columns))):
            self.scrollTo(index)
            return True
        return False

    def scrollToItem(self, item, hint=QAbstractItemView.EnsureVisible):
        # Qt 的 scrollToItem 直接调用基类实现，会把冻结方向拉回原点。
        self.scrollTo(self.indexFromItem(item), hint)

    def scrollTo(self, index, hint=QAbstractItemView.EnsureVisible):
        if not any(self.frozen) or not index.isValid():
            return super().scrollTo(index, hint)
        rect = self.visualRect(index)
        for header, bar, item, count, start, size, extent in (
            (self.verticalHeader(), self.verticalScrollBar(), index.row(), self.frozen[0],
             rect.y(), rect.height(), self.viewport().height()),
            (self.horizontalHeader(), self.horizontalScrollBar(), index.column(), self.frozen[1],
             rect.x(), rect.width(), self.viewport().width()),
        ):
            if item < count:
                continue
            edge = header.sectionPosition(count)
            if hint == QAbstractItemView.PositionAtCenter:
                delta = start - edge - max(0, extent - edge - size) // 2
            elif start < edge or size >= extent - edge:
                delta = start - edge
            else:
                delta = max(0, start + size - extent)
            bar.setValue(bar.value() + delta)

    @Slot(str)
    def _refresh_cursors(self, mode):
        self.horizontalHeader().setCursor(_header_cursor(True, mode))
        self.verticalHeader().setCursor(_header_cursor(False, mode))
        if self.panes:
            self.panes.row_header.setCursor(self.verticalHeader().cursor())
            self.panes.column_header.setCursor(self.horizontalHeader().cursor())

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
                anchor = super().indexAt(point)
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

    def copy_selection(self):
        self._expand_merges()
        selected = {(item.row(), item.column()) for item in self.selectedItems()}
        if selected:
            document = self._selection_document(selected)
            single = document.grid.row_count == document.grid.column_count == 1
            copy_capture_table(document, trim=single and (self.currentRow(), self.currentColumn()) in selected)

    def set_placeholder(self, text):
        self._placeholder.setText(text)
        self._placeholder.setVisible(bool(text))
        self._placeholder.raise_()
        self.geometryChanged.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._placeholder.setGeometry(self.rect())
        self.layout_panes()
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
        if event.matches(QKeySequence.Paste) and self.state() != self.State.EditingState:
            self.pasteCells.emit()
            event.accept()
            return
        if event.matches(QKeySequence.Copy) and self.state() != self.State.EditingState:
            self.copy_selection()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            if self.cancel_freeze():
                return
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
        if self.panes and any(self.freeze_counts):
            self.panes.resize_section(self.sender(), section, size)
            if not self._resizing:
                self.layout_panes()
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
        if row < self.freeze_counts[0]:
            self.layout_panes()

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
        self.layout_panes()
        self.viewport().update()
