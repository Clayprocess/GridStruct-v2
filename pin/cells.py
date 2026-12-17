"""贴图选格跟随原图坐标，不改 OCR 文档、图片或会话。"""

import logging
from threading import Event

from PySide6.QtCore import QMimeData, QObject, QRect, QRectF, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QApplication, QFrame, QWidget
from shiboken6 import isValid

from styles import tokens as T
from ui import floating_window_type


class _Result(QObject):
    ready = Signal(object, object)


class _Scan(QRunnable):
    def __init__(self, document):
        super().__init__()
        self.image = document.image
        self.results = document.raw_results
        self.cancelled = Event()
        self.result = _Result()

    def run(self):
        if self.cancelled.is_set():
            return
        try:
            from table import capture_tables
            blocks = capture_tables(self.image, self.results, self.cancelled)
        except Exception:
            logging.exception("贴图表格分析失败")
            blocks = ()
        if not self.cancelled.is_set() and isValid(self.result):
            self.result.ready.emit(self.cancelled, blocks)


def scan_tables(document, callback):
    scan = _Scan(document)
    scan.result.ready.connect(callback)
    QThreadPool.globalInstance().start(scan)
    return scan.cancelled


def hit_table(blocks, point):
    for block in blocks:
        rect = block.rect
        if rect.left <= point.x() < rect.right and rect.top <= point.y() < rect.bottom:
            return block


class CellSelection:
    def __init__(self, block):
        self.block = block
        self.grid = block.document.grid
        self.anchor = None
        self.selected = set()
        self.press = None

    def cell_at(self, point):
        rect = self.block.rect
        return self.grid.cell_at(point.x() - rect.left, point.y() - rect.top)

    def begin(self, point, toggle):
        cell = self.cell_at(point)
        if toggle:
            anchor = self.grid.anchor(*cell)
            self.selected.symmetric_difference_update({anchor})
            self.anchor = cell if anchor in self.selected else min(self.selected, default=None)
            self.press = None
        else:
            self.press = self.last = cell
            self.extend(cell)

    def drag(self, point):
        cell = self.cell_at(point)
        if cell == self.last:
            return False
        # 单击从已有锚点扩选；真正跨格拖动时以本次按下处为起点。
        self.anchor = self.press
        self.last = cell
        self.extend(cell)
        return True

    def extend(self, cell):
        if self.anchor is None:
            self.anchor = cell
        top, bottom = sorted((self.anchor[0], cell[0]))
        left, right = sorted((self.anchor[1], cell[1]))
        self.selected = {self.grid.anchor(r, c) for r in range(top, bottom + 1)
                         for c in range(left, right + 1)}

    def paint(self, painter, dpr, theme):
        painter.save()
        painter.scale(1 / dpr, 1 / dpr)
        painter.translate(self.block.rect.left, self.block.rect.top)
        painter.setPen(QPen(QColor(theme["table_green"]), 0))
        painter.setBrush(QColor(theme["table_tint"]))
        for cell in self.selected:
            rect = self.grid.cell_rect(*cell)
            painter.drawRect(QRectF(rect.left, rect.top, rect.width, rect.height))
        painter.restore()

    def copy(self, clean=False):
        from table import selection_document, to_html, to_tsv

        document = selection_document(self.block.document, self.selected, clean=clean)
        mime = QMimeData()
        mime.setText(to_tsv(document).removesuffix("\r\n"))
        mime.setHtml(to_html(document, excel_clipboard=True, literal_formulas=True))
        QApplication.clipboard().setMimeData(mime)


class SummaryBar(QWidget):
    def __init__(self, owner):
        from table import SelectionSummary

        flags = floating_window_type() | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
        super().__init__(owner, flags | (owner.windowFlags() & Qt.WindowStaysOnTopHint))
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self.card = QFrame(self)
        self.card.setObjectName("PinSummary")
        self.row = SelectionSummary(self.card)
        self.row.total.setCursor(Qt.PointingHandCursor)
        self.row.move(T.SPACE_3, 0)

    def display(self, summary, area):
        padding = 2 * T.SPACE_3
        self.row.ensurePolished()
        self.row.resize(area.width() - padding, self.row.height())
        self.row.display(summary)
        width = min(area.width(), self.row.sizeHint().width() + padding)
        self.resize(width, self.row.height())
        self.card.setGeometry(self.rect())
        self.row.resize(width - padding, self.height())

    def place(self, area, anchor, qr):
        gap = T.SPACE_1
        x = max(area.left(), min(anchor.center().x() - self.width() // 2, area.right() + 1 - self.width()))
        bottom = area.bottom() + 1 - self.height()
        below = anchor.bottom() + 1 + gap
        positions = [below]
        if qr.intersects(QRect(x, below, self.width(), self.height())):
            positions.append(qr.bottom() + 1 + gap)
        positions.extend([anchor.top() - gap - self.height(), bottom, area.top()])
        for y in positions:
            rect = QRect(x, y, self.width(), self.height())
            if area.contains(rect) and not qr.intersects(rect):
                self.move(rect.topLeft())
                self.show()
                return
        self.hide()
