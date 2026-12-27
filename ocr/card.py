"""截图卡片专用编辑器。汇总放在滚动区下沿，随原文一起收起。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget

from number_summary import summarize_text
from styles import tokens as T
from ui import AppButton, show_toast
from .editor import OCRTextEdit as TextEditor, _index


class _TotalButton(AppButton):
    _padding = T.SPACE_2

    def paintEvent(self, event):
        mode = QApplication.instance().property("theme_mode") or "light"
        g = T.GEMINI[mode]
        with QPainter(self) as painter:
            self._background(painter, g["secondarySheet" if mode == "light" else "pill"], g["selected"])
            painter.setPen(QColor(g["text"]))
            painter.drawText(self.rect(), Qt.AlignCenter, self.text())


class _SummaryBar(QScrollArea):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("OCRSummary")
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        row = QWidget()
        row.setObjectName("OCRSummaryRow")
        self.setWidget(row)
        self.count = QLabel(row)
        self.total = _TotalButton("", row)
        self.total.setFixedHeight(T.SPACE_4 + T.SPACE_2)
        self.total.setFocusPolicy(Qt.TabFocus)
        self.total.setCursor(Qt.PointingHandCursor)
        self.total.setToolTip("点击复制求和结果")
        self.total.clicked.connect(self._copy_total)
        self.average = QLabel(row)
        for widget in (self.count, self.total, self.average):
            widget.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.hide()

    def display(self, numbers):
        if numbers is None:
            self.hide()
            return
        self._value = numbers.total
        self.count.setText(f"计数 {numbers.count}" + (" ·" if numbers.total else ""))
        self.count.setToolTip("" if numbers.total else "数字和百分数仅计数")
        self.total.setVisible(bool(numbers.total))
        self.average.setVisible(bool(numbers.total))
        if numbers.total:
            self.total.setText("求和 " + numbers.total)
            self._mean = "均值 " + numbers.average
        self.show()

    def fit(self, width):
        gap = T.SPACE_1
        self.count.adjustSize()
        self.count.move(0, (self.total.height() - self.count.height()) // 2)
        right, height = self.count.width(), self.total.height()
        if self._value:
            self.total.adjustSize()
            self.total.move(right + gap, 0)
            right += gap + self.total.width()
            self.average.setText("· " + self._mean)
            self.average.adjustSize()
            if right + gap + self.average.width() > width:
                self.average.setText(self._mean)
                self.average.adjustSize()
                right = max(right, self.average.width())
                self.average.move(right - self.average.width(), height)
                height += self.average.height()
            else:
                self.average.move(right + gap, (height - self.average.height()) // 2)
                right += gap + self.average.width()
        self.widget().resize(right, height)
        # 单个金额已超过整行时才允许横向滚动，不能省略决定金额大小的数位。
        if right > width:
            height += self.horizontalScrollBar().sizeHint().height()
        return height

    def _copy_total(self):
        QApplication.clipboard().setText(self._value.replace(",", ""))
        show_toast(f"已复制求和：{self._value}")


class OCRTextEdit(TextEditor):
    def __init__(self, mode="light", parent=None):
        super().__init__(mode, parent)
        self.viewport().setProperty("unfold", True)
        self.status = QLabel(self)
        self.status.setObjectName("OCRStatus")
        self.status.hide()
        self._footer = _SummaryBar(self)
        self._gutter = 0
        self._breaks = [(0, ())]
        self.marksChanged.connect(self._sync_summary)
        self.selectionChanged.connect(self._update_summary)

    def _sync_summary(self):
        # 换文档、重排和撤销回原文时，从原始识别框重新取出合行时消失的分界。
        if not self.isReadOnly() and not self.document().availableUndoSteps():
            spans = self.document_model.spans() if self.document_model is not None else []
            self._breaks = [(0, tuple(b[0] for a, b in zip(spans, spans[1:]) if a[1] == b[0]))]
        doc = self.document_model
        self.status.setVisible(doc is not None)
        if doc is not None:
            edited = doc.draft is not None
            self.status.setText(f"已识别 {len(doc)} 处文字" + (" · 已修改" if edited else ""))
            self.status.setToolTip("复制时将以修改后的内容为准" if edited else "")
        self._update_summary()

    def set_result_status(self, message):
        self.status.setText(message)
        self._fit_summary()

    def _apply_edit(self, text, start, before, after):
        # 汇总按原始替换范围移动分界。把“20”替换成“120”时，裁掉相同后缀会误把“1”接到前一笔。
        step = self.document().availableUndoSteps()
        if step < self._breaks[-1][0]:
            while self._breaks[-1][0] > step:
                self._breaks.pop()
        elif step and self._breaks[-1][1]:
            end = start + len(before)
            shift = len(after) - len(before)
            cuts = tuple(cut if cut < end else cut + shift
                         for cut in self._breaks[-1][1] if not start < cut < end)
            # Qt 会把连续键入合为一次撤销。
            if step == self._breaks[-1][0]:
                self._breaks.pop()
            self._breaks.append((step, cuts))
        super()._apply_edit(text, start, before, after)

    def _summary_text(self):
        text = self.toPlainText()
        cursor = self.textCursor()
        start, end = 0, len(text)
        if cursor.hasSelection():
            start, end = _index(text, cursor.selectionStart()), _index(text, cursor.selectionEnd())
        points = [start, *(cut for cut in self._breaks[-1][1] if start < cut < end), end]
        return "\n".join(text[a:b] for a, b in zip(points, points[1:]))

    def _numbers(self):
        return summarize_text(self._summary_text())

    def _update_summary(self):
        self._footer.display(self._numbers())
        self._fit_summary()

    def _footer_height(self, width):
        if self._footer.isHidden():
            return self.status.sizeHint().height()
        return self._footer.fit(width - self.status.sizeHint().width() - T.SPACE_2)

    def _fit_summary(self):
        margin = 0
        if not self.status.isHidden():
            width = self.viewport().width() + self.viewportMargins().right()
            height = self._footer_height(width)
            bar = self.horizontalScrollBar()
            top = self.height() - height - (bar.sizeHint().height() if bar.maximum() else 0)
            self.status.setGeometry(0, top, self.status.sizeHint().width(), height)
            left = self.status.width() + T.SPACE_2
            self._footer.setGeometry(left, top, width - left, height)
            margin = height + T.SPACE_2 + T.HAIRLINE
        if self.viewportMargins().bottom() != margin or self.viewportMargins().right() != self._gutter:
            # Qt 的竖滚动条独立于正文视口，底部同样要给状态栏让位。
            self.verticalScrollBar().parentWidget().setContentsMargins(0, 0, 0, margin)
            self.setViewportMargins(0, 0, self._gutter, margin)
            self.window().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_summary()

    def content_height(self, width, limit):
        height = super().content_height(width - self._gutter, limit)
        # 卡片按三行正文定最小高度。状态栏另计，避免刚好两行的金额被挤出视口。
        minimum = self.fontMetrics().lineSpacing() * 1.4 * T.OCR_SOURCE_LINES + 2 * self.document().documentMargin()
        return max(height, minimum) + self._footer_height(width) + T.SPACE_2 + T.HAIRLINE
