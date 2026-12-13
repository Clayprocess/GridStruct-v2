"""结果表的可缩放画布；保留原生表格编辑、选区与委托。"""

from PySide6.QtCore import (
    QEvent, QItemSelection, QItemSelectionModel, QItemSelectionRange, QMimeData, Signal,
    QPoint, QPointF, Qt, QTimer, Slot,
)
from PySide6.QtGui import QColor, QCursor, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QLabel, QTableWidget, QTableWidgetSelectionRange,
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


class ResultTable(QTableWidget):
    """原生单元格编辑，连续选区不逐格绘制焦点框。"""

    geometryChanged = Signal()
    reveal = Signal()
    scrollRequested = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ReviewTable")
        # 表格底色完全不透明，Qt Quick 底板更新时不必再重画一次整张表。
        self.viewport().setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFrameShape(QFrame.NoFrame)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAutoScroll(False)
        self.horizontalHeader().setSectionsClickable(True)
        self.verticalHeader().setSectionsClickable(True)
        self.horizontalHeader().setHighlightSections(True)
        self.verticalHeader().setHighlightSections(True)
        self.verticalHeader().setDefaultSectionSize(32)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.scale = 1.
        self._widths = []
        self._heights = []
        self._manual = False
        self._fit_width = 0
        self._resizing = False
        self._selection = None
        self._scroll_timer = QTimer(self, interval=30)
        self._scroll_timer.timeout.connect(self._drag_scroll)
        for header in (self.horizontalHeader(), self.verticalHeader()):
            header.setMinimumSectionSize(8)
            header.viewport().installEventFilter(self)
            header.sectionResized.connect(self._section_changed)
        self.viewport().installEventFilter(self)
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

    def focus_table(self):
        self.setFocus(Qt.OtherFocusReason)
        self.reveal.emit()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy) and self.state() != self.State.EditingState:
            self.copy_selection()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)
        self.reveal.emit()

    def _section_changed(self, section, old, size):
        if self._resizing:
            return
        sizes = self._widths if self.sender() is self.horizontalHeader() else self._heights
        if section < len(sizes):
            if sizes is self._widths and old:
                self._manual = True
                self._widths = [self.columnWidth(i) / self.scale for i in range(self.columnCount())]
            else:
                sizes[section] = size / self.scale
            self.geometryChanged.emit()

    def measure(self, grid, reshaped):
        # 改数据才测整表。缩放始终从未舍入的基准尺寸出发，保留用户拖过的列宽。
        self._resizing = True
        if reshaped:
            self._manual = False
            self._fit_width = 0
            self.resizeColumnsToContents()
            self._widths = []
            for column in range(grid.column_count):
                width = grid.vertical_lines[column + 1] - grid.vertical_lines[column]
                proportional = 240 * width / grid.vertical_lines[-1]
                measured = self.columnWidth(column) / self.scale + T.SPACE_3
                self._widths.append(max(64, min(240, max(proportional, measured))))
            self._resize_sections(self.horizontalHeader(), self._widths)
        self.resizeRowsToContents()
        self._heights = [max(32, self.rowHeight(i) / self.scale) for i in range(self.rowCount())]
        self._resize_sections(self.verticalHeader(), self._heights)
        self._resizing = False
        self._fit_width = 0
        self.geometryChanged.emit()

    def _resize_sections(self, header, sizes):
        edge = 0.
        for index, size in enumerate(sizes):
            end = edge + size * self.scale
            header.resizeSection(index, round(end) - round(edge))
            edge = end

    def content_width(self):
        # 排列预览要用未拉伸的列宽，否则从宽卡拖回窄卡时会保留上次的填充量。
        width = self.horizontalHeader().length() if self._manual else round(sum(self._widths) * self.scale)
        return width + self.verticalHeader().sizeHint().width() + 2

    def fit_columns(self, scale, available):
        available = max(0, available - self.verticalHeader().sizeHint().width() - 2)
        if self._fit_width == available and self.scale == scale:
            return
        self.scale = scale
        self._fit_width = available
        self._resizing = True
        widths = self._widths
        if widths and not self._manual:
            extra = max(0, available / scale - sum(widths)) / len(widths)
            widths = [width + extra for width in widths]
        self._resize_sections(self.horizontalHeader(), widths)
        self._resize_sections(self.verticalHeader(), self._heights)
        self._resizing = False
        self.updateGeometries()
        self.viewport().update()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if watched is self.viewport():
                index = self.indexAt(pos)
                if index.isValid():
                    self._selection = ("cell", index.row(), index.column())
            else:
                header = watched.parentWidget()
                i = header.logicalIndexAt(pos)
                if i >= 0:
                    self._selection = ("column", 0, i) if header is self.horizontalHeader() else ("row", i, 0)
        elif event.type() == QEvent.MouseMove and self._selection and event.buttons() & Qt.LeftButton:
            self._pointer = event.globalPosition().toPoint()
            self._scroll_timer.start()
        elif event.type() in (QEvent.MouseButtonRelease, QEvent.UngrabMouse, QEvent.Hide):
            self.stop_interaction()
        return super().eventFilter(watched, event)

    def stop_interaction(self):
        self._selection = None
        self._scroll_timer.stop()

    def _drag_scroll(self):
        kind, row, column = self._selection
        view = self.viewport()
        point = view.mapFromGlobal(self._pointer)

        def step(x, extent):
            return max(-24, min(0, x - 24)) + min(24, max(0, x - extent + 24))

        # 卡片全高展开，拖选到画布的可见边缘即应滚动。
        visible = view.visibleRegion().boundingRect()
        dx = 0 if kind == "row" else step(point.x() - visible.x(), visible.width())
        dy = 0 if kind == "column" else step(point.y() - visible.y(), visible.height())
        # 最后一行或列已露出时停止，避免把整个选区拖出画布。
        dx = max(-visible.left(), min(dx, view.width() - 1 - visible.right()))
        dy = max(-visible.top(), min(dy, view.height() - 1 - visible.bottom()))
        if not dx and not dy:
            return
        self.scrollRequested.emit(QPoint(-dx, -dy))
        point = view.mapFromGlobal(self._pointer)
        r = self.rowAt(max(0, min(view.height() - 1, point.y())))
        c = self.columnAt(max(0, min(view.width() - 1, point.x())))
        top, bottom = sorted((row, r if r >= 0 else self.rowCount() - 1))
        left, right = sorted((column, c if c >= 0 else self.columnCount() - 1))
        if kind == "row":
            left, right = 0, self.columnCount() - 1
        elif kind == "column":
            top, bottom = 0, self.rowCount() - 1
        self.clearSelection()
        self.setRangeSelected(QTableWidgetSelectionRange(top, left, bottom, right), True)
