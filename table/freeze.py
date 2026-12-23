"""结果表冻结层。鼠标和编辑器都留在主视口，冻结层只绘制共享模型。"""

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QPainter, QRegion
from PySide6.QtWidgets import QApplication, QFrame, QHeaderView, QStyledItemDelegate, QTableView, QWidget

from styles import tokens as T


class _PaintDelegate(QStyledItemDelegate):
    # 不把主委托的 commitData / closeEditor 信号再接到三个只读视图。
    def paint(self, painter, option, index):
        self.parent().table.itemDelegate().paint(painter, option, index)


class _Pane(QTableView):
    def __init__(self, table):
        super().__init__(table.viewport())
        self.table = table
        self.setObjectName("ReviewTable")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFrameShape(QFrame.NoFrame)
        self.setEditTriggers(QTableView.NoEditTriggers)
        self.setAutoScroll(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self.setModel(table.model())
        self.setSelectionModel(table.selectionModel())
        self.setItemDelegate(_PaintDelegate(self))
        for header in (self.horizontalHeader(), self.verticalHeader()):
            header.hide()
            header.setMinimumSectionSize(1)

    def scrollTo(self, index, hint=QTableView.EnsureVisible):
        # 共享 currentIndex 时不能让 Qt 在冻结方向自动滚动。
        return


class Divider(QWidget):
    def __init__(self, table, rows):
        super().__init__(table)
        self.table = table
        self.rows = rows
        self.header = table.verticalHeader() if rows else table.horizontalHeader()
        self.bar = table.verticalScrollBar() if rows else table.horizontalScrollBar()
        self.setCursor(Qt.SizeVerCursor if rows else Qt.SizeHorCursor)
        self.setToolTip("拖动冻结行，拖回顶部取消" if rows else "拖动冻结列，拖回左侧取消")
        self.preview = None
        self.near_corner = False
        table.setAttribute(Qt.WA_Hover)
        table.installEventFilter(self)
        self.hide()

    def limit(self):
        viewport = self.table.viewport()
        return (viewport.height() if self.rows else viewport.width()) - 24

    def _visible_edges(self):
        limit = self.limit()
        for i in self.table.grid.freeze_edges(self.rows):
            edge = self.header.sectionPosition(i)
            if i and edge > limit:
                break
            yield i, edge

    def fit(self, count):
        # 折叠卡片、改列宽或展开译文后，仍须能触及分界线和滚动区。
        if count and self.header.sectionPosition(count) > self.limit():
            return max(i for i, edge in self._visible_edges())
        return count

    def place(self, size):
        viewport = self.table.viewport().geometry()
        if self.preview is not None:
            size = self.header.sectionPosition(self.preview)
        full = size or self.preview is not None
        if self.rows:
            self.setGeometry(0, viewport.y() + size - 4, viewport.right() + 1 if full else viewport.x(), 8)
        else:
            self.setGeometry(viewport.x() + size - 4, 0, 8, viewport.bottom() + 1 if full else viewport.y())
        self.setVisible(self.header.count() > 1)
        self.raise_()
        self.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.HoverMove, QEvent.HoverLeave):
            corner = self.table.viewport().pos()
            near = (event.type() == QEvent.HoverMove and event.position().x() < corner.x() + T.SPACE_3
                    and event.position().y() < corner.y() + T.SPACE_3)
            if near != self.near_corner:
                self.near_corner = near
                self.update()
        return False

    def paintEvent(self, event):
        colors = T.THEMES[QApplication.instance().property("theme_mode") or "light"]
        active = self.underMouse() or self.preview is not None
        near = self.near_corner and not self.table.frozen[0 if self.rows else 1]
        color = QColor(colors["table_green" if active or near else "table_header_edge"])
        if near and not active:
            color.setAlphaF(.65)
        thickness = 4 if active else 2
        offset = 4 - thickness // 2
        painter = QPainter(self)
        if self.rows:
            painter.fillRect(0, offset, self.width(), thickness, color)
        else:
            painter.fillRect(offset, 0, thickness, self.height(), color)

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.table.setFocus(Qt.MouseFocusReason)
            self.preview = self.table.frozen[0 if self.rows else 1]
            self.offset = self.bar.value()
            self.edges = list(self._visible_edges())

    def mouseMoveEvent(self, event):
        if self.preview is None:
            return
        # 从表首量取冻结范围，滚动后仍可拖回任意较小的行列数。
        self.bar.setValue(0)
        viewport = self.table.viewport()
        point = viewport.mapFromGlobal(event.globalPosition().toPoint())
        pos = point.y() if self.rows else point.x()
        self.preview, edge = min(self.edges, key=lambda pair: (abs(pair[1] - pos), -pair[0]))
        self.place(edge)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.preview is not None:
            rows, columns = self.table.freeze_counts
            value, self.preview = self.preview, None
            self.table.set_frozen(value if self.rows else rows, columns if self.rows else value)

    def cancel(self):
        if self.preview is not None:
            self.preview = None
            self.bar.setValue(self.offset)
            self.table.layout_panes()
            return True
        return False

    def event(self, event):
        if event.type() in (QEvent.WindowDeactivate, QEvent.Hide, QEvent.UngrabMouse):
            self.cancel()
        return super().event(event)


class FrozenPanes:
    def __init__(self, table):
        self.table = table
        self.top, self.left, self.corner = (_Pane(table) for _ in range(3))
        self.views = self.top, self.left, self.corner
        self.row_header = self._header(table.verticalHeader())
        self.column_header = self._header(table.horizontalHeader())
        table.horizontalScrollBar().valueChanged.connect(self.top.horizontalScrollBar().setValue)
        table.verticalScrollBar().valueChanged.connect(self.left.verticalScrollBar().setValue)

    def _header(self, source):
        header = QHeaderView(source.orientation(), self.table)
        header.setModel(self.table.model())
        header.setSelectionModel(self.table.selectionModel())
        self.table.connect_header_menu(header)
        header.setSectionsClickable(True)
        header.setHighlightSections(True)
        header.setMinimumSectionSize(1)
        header.sectionPressed.connect(source.sectionPressed.emit)
        header.sectionEntered.connect(source.sectionEntered.emit)
        header.sectionHandleDoubleClicked.connect(source.sectionHandleDoubleClicked.emit)
        header.sectionResized.connect(lambda i, old, size: source.resizeSection(i, size))
        return header

    def sync(self, grid):
        for view in self.views:
            view.clearSpans()
            for merge in grid.merges:
                view.setSpan(merge.top, merge.left, merge.bottom - merge.top, merge.right - merge.left)
        for source, copy in ((self.table.verticalHeader(), self.row_header),
                             (self.table.horizontalHeader(), self.column_header)):
            copy.setCursor(source.cursor())
            for i in range(source.count()):
                self.resize_section(source, i, source.sectionSize(i))

    def resize_section(self, header, index, size):
        if header.orientation() == Qt.Vertical:
            self.row_header.resizeSection(index, size)
            for view in self.views:
                view.setRowHeight(index, size)
        else:
            self.column_header.resizeSection(index, size)
            for view in self.views:
                view.setColumnWidth(index, size)

    def layout(self, width, height):
        rect = self.table.viewport().geometry()
        self.row_header.setGeometry(0, rect.y(), rect.x(), height)
        self.column_header.setGeometry(rect.x(), 0, width, rect.y())
        self.row_header.setVisible(height > 0)
        self.column_header.setVisible(width > 0)
        for view, w, h in ((self.top, rect.width(), height), (self.left, width, rect.height()),
                           (self.corner, width, height)):
            view.setGeometry(0, 0, w, h)
            view.setVisible(w > 0 and h > 0)
        self.top.horizontalScrollBar().setValue(self.table.horizontalScrollBar().value())
        self.left.verticalScrollBar().setValue(self.table.verticalScrollBar().value())

    def clip_editor(self, editor, index):
        # 冻结层允许鼠标穿透。同步裁剪编辑器的绘制和命中区域，露出的部分仍能正常选字。
        rows, columns = self.table.frozen
        area = self.table.viewport().rect()
        if index.row() >= rows:
            area.setTop(self.top.height())
        if index.column() >= columns:
            area.setLeft(self.left.width())
        if not (rows or columns) or area.contains(editor.geometry()):
            editor.clearMask()
            return
        # Qt 将空蒙版解释为取消裁剪，故保留整个可用视口，即使它与编辑器完全错开。
        editor.setMask(QRegion(area.translated(-editor.pos())))

    def scrolled(self):
        # QTableView 滚动时会把 viewport 的子控件一起搬走。
        for view in self.views:
            view.move(QPoint())
