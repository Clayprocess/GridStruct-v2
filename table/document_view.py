"""按同一页面树排版文档和译文，单元格只在表格工作台编辑。"""

from math import ceil

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QGraphicsScene, QGraphicsView, QHBoxLayout, QHeaderView, QScrollArea,
    QSizePolicy, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from ocr import add_text_layer
from styles import tokens as T
from ui import AppButton, StatusLabel, WrappedCellDelegate, show_toast, subscribe_theme
from .document import has_header, page_text, with_blocks
from .layout import ColumnGroup, TableBlock, TextBlock
from .reference import link_color, markdown_button
from .result_view import total_mismatches


def word_button(row, before, scope, *others):
    button = AppButton("导出 Word")
    button.setToolTip(scope)
    row.insertWidget(row.indexOf(before), button)
    # 三卡同时展开时，优先压缩按钮内边距，避免截断 Markdown。
    row.setSpacing(T.SPACE_1)
    for item in (button, before, *others):
        item.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        item.setMinimumWidth(item.sizeHint().width() - 2 * (T.WORKBENCH_PILL_PADDING - T.SPACE_1))
    return button


class _Paragraph(QTextEdit):
    def __init__(self, block, readonly):
        super().__init__()
        self.setObjectName("DocumentParagraph")
        self.setProperty("role", block.role)
        self.setReadOnly(readonly)
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(T.SPACE_1)
        # 先让外层滚动区完成本轮宽度分配。同步改高会在滚动条显隐的临界宽度递归触发 resize。
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height, Qt.QueuedConnection)
        self.setPlainText(block.text)

    def _fit_height(self, size):
        height = ceil(size.height())
        if self.minimumHeight() != height:
            self.setFixedHeight(height)

    def wheelEvent(self, event):
        event.ignore()


class _Table(QTableWidget):
    def __init__(self, document, readonly):
        super().__init__()
        self._refit = QTimer(self, singleShot=True)
        self._refit.timeout.connect(self.fit)
        self.horizontalScrollBar().rangeChanged.connect(self._schedule_fit)
        self.setObjectName("DocumentGrid")
        self.setItemDelegate(WrappedCellDelegate(self))
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionMode(QTableWidget.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.verticalHeader().hide()
        self.horizontalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.horizontalHeader().setMinimumSectionSize(72)
        self.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if not readonly:
            self.setToolTip("点击进入表格校对")
            self.viewport().setCursor(Qt.PointingHandCursor)
        self.load(document)

    def load(self, document):
        self.clearSpans()
        self.setRowCount(document.grid.row_count)
        self.setColumnCount(document.grid.column_count)
        for merge in document.grid.merges:
            self.setSpan(merge.top, merge.left, merge.bottom - merge.top, merge.right - merge.left)
        header = has_header(document)
        for r, row in enumerate(document.rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                if r == 0 and header:
                    font = self.font()
                    font.setBold(True)
                    item.setFont(font)
                self.setItem(r, c, item)
        self._measured = None
        self.fit()

    def clear_text(self):
        for row in range(self.rowCount()):
            for column in range(self.columnCount()):
                self.item(row, column).setText("")
        self._measured = None
        self._schedule_fit()

    def fit(self):
        # Stretch 受最小列宽约束，视口变宽并不一定改变换行位置。
        widths = tuple(self.columnWidth(c) for c in range(self.columnCount()))
        key = widths, self.font(), self.logicalDpiY(), self.devicePixelRatioF()
        if self._measured != key:
            self._measured = key
            self.resizeRowsToContents()
        self._fit_height()

    def fit_row(self, row):
        self.resizeRowToContents(row)
        self._fit_height()

    def _fit_height(self):
        bar = self.horizontalScrollBar()
        # 横滚条的占位变化只改外框高度，不重新量行。
        height = self.contentsMargins().top() + self.verticalHeader().length()
        if bar.maximum():
            height += bar.sizeHint().height()
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def _schedule_fit(self):
        if self.isVisible():
            self._refit.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_fit()

    def hideEvent(self, event):
        self._refit.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # QAbstractScrollArea 转发的是视口事件，不能和含边框的外表宽比较。
        if event.oldSize().width() != event.size().width():
            self._schedule_fit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange, QEvent.DevicePixelRatioChange):
            self._schedule_fit()

    def wheelEvent(self, event):
        if event.angleDelta().x():
            super().wheelEvent(event)
        else:
            event.ignore()


class BlockView(QScrollArea):
    activated = Signal(int)
    edited = Signal(int, str)

    def __init__(self, page, readonly=False):
        super().__init__()
        self.setObjectName("DocumentBody")
        self.views = []
        self.active = None
        self.setWidgetResizable(True)
        content = QWidget()
        self.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, T.SPACE_2, 0, T.SPACE_2)
        layout.setSpacing(T.SPACE_3)
        for block in page.blocks:
            if isinstance(block, ColumnGroup):
                row = QHBoxLayout()
                row.setSpacing(T.SPACE_2)
                layout.addLayout(row)
                for column in block.columns:
                    column_layout = QVBoxLayout()
                    row.addLayout(column_layout, column.width)
                    for child in column.blocks:
                        self._add(column_layout, child, readonly)
                    column_layout.addStretch()
            else:
                self._add(layout, block, readonly)
        layout.addStretch(1)

    def _add(self, layout, block, readonly):
        index = len(self.views)
        if isinstance(block, TextBlock):
            view = _Paragraph(block, readonly)
            if not readonly:
                view.textChanged.connect(lambda: self.edited.emit(index, view.toPlainText()))
                view.cursorPositionChanged.connect(lambda: self._follow(view))
        else:
            view = _Table(block.document, readonly)
        view.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        view.viewport().installEventFilter(self)
        self.views.append(view)
        layout.addWidget(view)
        if isinstance(view, _Table) and not readonly:
            view.warning = AppButton("")
            view.warning.hide()
            view.warning.clicked.connect(lambda: self.activated.emit(index))
            layout.addWidget(view.warning, 0, Qt.AlignRight)

    def _follow(self, view):
        if view.hasFocus():
            pt = view.viewport().mapTo(self.widget(), view.cursorRect().center())
            self.ensureVisible(pt.x(), pt.y(), 0, view.fontMetrics().height())

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            view = obj.parentWidget()
            self.activated.emit(self.views.index(view))
            return isinstance(view, _Table)
        return super().eventFilter(obj, event)

    def clear(self):
        for view in self.views:
            if isinstance(view, QTextEdit):
                view.clear()
            else:
                view.clear_text()

    def _highlight(self, index, active):
        view = self.views[index]
        view.setProperty("linked", active)
        view.style().unpolish(view)
        view.style().polish(view)
        view.viewport().update()

    def locate(self, index, *, reveal=True):
        if self.active != index:
            if self.active is not None:
                self._highlight(self.active, False)
            self._highlight(index, True)
            self.active = index
        if reveal:
            view = self.views[index]
            self.ensureVisible(0, view.mapTo(self.widget(), QPoint()).y() + min(30, view.height() // 2), 0, 30)


class DocumentPane(QWidget):
    changed = Signal()
    openTable = Signal(str)

    def __init__(self, document, pixmap, page, *, compact=False):
        super().__init__()
        self.setObjectName("OCRReview")
        self._document = document
        self._locating = False
        self.layout_page = page
        self.preview = QGraphicsView()
        self.preview.setScene(QGraphicsScene(self.preview))
        self.preview.setFocusPolicy(Qt.TabFocus)
        self.preview.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.preview.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.preview.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.preview.setRenderHint(QPainter.SmoothPixmapTransform)
        self.set_source_pixmap(pixmap)
        self.body = BlockView(page)
        self.body.activated.connect(self._activate)
        self.body.edited.connect(self._edit)
        document.focused.connect(self._from_source)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_2)
        layout.addWidget(self.body, 1)
        self.status = StatusLabel(compact_text="待核")
        self.status.setObjectName("OCRStatus")
        self.notice = buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        # 混合来源和待核提示同时出现时，先缩短按钮并省去重复图标，保留完整来源。
        self._copy = AppButton("复制", kind="primary", icon="" if compact else "copy", shortcut="Ctrl+Shift+C")
        self._copy.clicked.connect(self.copy_page)
        self.markdown = markdown_button(lambda: self.copy_page(True))
        if compact:
            self.markdown.setText("Markdown")
        buttons.addWidget(self.markdown)
        buttons.addWidget(self._copy)
        self.word = word_button(buttons, self.markdown, "导出整份原文为 Word 文档（全部页）",
                                self._copy)
        layout.addLayout(buttons)
        QShortcut("Ctrl+Shift+C", self, self._copy.click)
        QShortcut("F8", self, self.next_pending)
        self.refresh(page)
        subscribe_theme(self._theme)

    def set_source_pixmap(self, pixmap):
        self._pixmap = pixmap
        scene = self.preview.scene()
        scene.clear()
        if pixmap is None:
            return
        scene.addPixmap(pixmap).setTransformationMode(Qt.SmoothTransformation)
        size = pixmap.deviceIndependentSize()
        scene.setSceneRect(0, 0, size.width(), size.height())
        mode = QApplication.instance().property("theme_mode") or "light"
        self.layer = add_text_layer(scene, self._document, mode, dpr=pixmap.devicePixelRatio())
        self.mark = scene.addRect(QRectF())
        self.mark.setAcceptedMouseButtons(Qt.NoButton)
        self._theme(mode)

    def _theme(self, mode):
        if self._pixmap is not None:
            self.layer.mode = mode
            self.mark.setPen(QPen(QColor(T.GEMINI[mode]["note"]), 0))
            color = link_color()
            color.setAlphaF(.22)
            self.mark.setBrush(color)

    def refresh(self, page):
        old = self.layout_page
        self.layout_page = page
        for before, block, view in zip(old.reading_order(), page.reading_order(), self.body.views):
            if isinstance(block, TableBlock) and before.document is not block.document:
                view.load(block.document)
        self.low = {r.item_id for r in self._document.results if r.score < .8}
        notes = []
        if page.pending_regions:
            notes.append("有重叠或待确认的表格未纳入文档")
        if self.low or page.pending_sources:
            notes.append("有文字待核对 (F8)")
        self.status.setText(" · ".join(notes))
        self.status.setMinimumWidth(self.status.fontMetrics().horizontalAdvance("待核") if notes else 0)

    def show_totals(self, reviews):
        for block, view in zip(self.layout_page.reading_order(), self.body.views):
            if isinstance(block, TableBlock):
                items = total_mismatches(reviews[block.region_id].findings)
                view.warning.setText(f"合计不符 {len(items)}" if items else "")
                view.warning.setToolTip("\n".join(item.message for item in items))
                view.warning.setVisible(bool(items))

    def next_pending(self):
        pending = self.low | {s.item_id for s in self.layout_page.pending_sources}
        targets = [i for i, b in enumerate(self.layout_page.reading_order())
                   if any(s.item_id in pending for s in b.sources)]
        if targets:
            self.locate(next((i for i in targets if self.body.active is None or i > self.body.active), targets[0]))

    def _activate(self, index):
        block = self.locate(index)
        if isinstance(block, TableBlock):
            self.openTable.emit(block.region_id)

    def _from_source(self, ids):
        if self.preview.isVisible() and ids and not self._locating:
            for i, block in enumerate(self.layout_page.reading_order()):
                if any(s.item_id in ids for s in block.sources):
                    self.locate(i, from_source=True)
                    break

    def locate(self, index, *, from_source=False):
        block = list(self.layout_page.reading_order())[index]
        if not from_source:
            self._locating = True
            self._document.focus(tuple(dict.fromkeys(s.item_id for s in block.sources)))
            self._locating = False
        self.body.locate(index, reveal=self.sender() is not self.body)
        panel = self.window().space.panel
        if panel:
            panel.output.locate(index, reveal=self.sender() is not panel.output)
        r, dpr = block.rect, self._pixmap.devicePixelRatio()
        rect = QRectF(r.left / dpr, r.top / dpr, r.width / dpr, r.height / dpr)
        self.mark.setRect(rect)
        self.preview.ensureVisible(rect, T.SPACE_2, T.SPACE_2)
        return block

    def _edit(self, index, text):
        blocks = list(self.layout_page.reading_order())
        if text != blocks[index].text:
            blocks[index] = blocks[index].with_text(text)
            self.layout_page = with_blocks(self.layout_page, blocks)
            self.changed.emit()

    def copy_page(self, markdown=False):
        if not self.window().space.composing:
            from .document_reference import _block_html

            data = QMimeData()
            data.setText(page_text(self.layout_page, markdown=markdown, clipboard=True))
            if not markdown and any(isinstance(b, TableBlock) for b in self.layout_page.reading_order()):
                data.setHtml("".join(_block_html(block) for block in self.layout_page.blocks))
            QApplication.clipboard().setMimeData(data)
            show_toast("已复制当前页")

    def cancel_selection(self):
        for view in self.body.views:
            if isinstance(view, QTextEdit) and view.textCursor().hasSelection():
                cursor = view.textCursor()
                cursor.clearSelection()
                view.setTextCursor(cursor)
