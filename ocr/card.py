"""截图卡片专用编辑器。汇总放在滚动区下沿，随原文一起收起。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QScrollArea

from number_summary import summarize_text
from styles import tokens as T
from ui import show_toast
from .editor import OCRTextEdit as TextEditor


class OCRTextEdit(TextEditor):
    def __init__(self, mode="light", parent=None):
        super().__init__(mode, parent)
        self._footer = QScrollArea(self)
        self._footer.setFrameShape(QFrame.NoFrame)
        self._footer.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._footer.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._footer.setAttribute(Qt.WA_NoSystemBackground)
        self._footer.viewport().setAttribute(Qt.WA_NoSystemBackground)
        self._summary = QLabel()
        self._summary.setTextFormat(Qt.RichText)
        self._summary.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._summary.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
        self._summary.setFocusPolicy(Qt.TabFocus)
        self._summary.linkActivated.connect(self._copy_total)
        self._footer.setWidget(self._summary)
        self._summary.setAutoFillBackground(False)
        self._footer.hide()
        self.marksChanged.connect(self._update_summary)
        self.selectionChanged.connect(self._update_summary)

    def _summary_text(self):
        cursor = self.textCursor()
        if not cursor.hasSelection():
            # setPlainText 期间窗口光标尚未归位，直接读当前文档。
            cursor = QTextCursor(self.document())
            cursor.select(QTextCursor.Document)
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        # 智能分段可能把相邻行的金额拼成一串。只在仍能定位的原文边界分开，不改正文和选区。
        parts = []
        for left, right in zip(self.spans, self.spans[1:]):
            boundary = right[0]
            if start < boundary < end and left[1] == boundary:
                cursor.setPosition(start)
                cursor.setPosition(boundary, QTextCursor.KeepAnchor)
                parts.append(cursor.selectedText())
                start = boundary
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        parts.append(cursor.selectedText())
        return "\n".join(parts)

    def _update_summary(self):
        self._numbers = summarize_text(self._summary_text())
        self._footer.setVisible(self._numbers is not None)
        self._fit_summary()

    def _summary_height(self, width):
        numbers = self._numbers
        label = self._summary
        text = f"计数 {numbers.count}"
        if numbers.total:
            text += f' · <a href="sum">求和 {numbers.total}</a>'
            average = f"均值 {numbers.average}"
            label.setText(f"{text} · {average}")
            if label.sizeHint().width() > width:
                label.setText(f"{text}<br>{average}")
        else:
            label.setText(text)
        label.setToolTip("点击复制求和结果" if numbers.total else "数字和百分数仅计数")
        label.resize(label.sizeHint())
        height = label.height() + T.SPACE_2
        # 单个金额已超过整行时才允许横向滚动，不能省略决定金额大小的数位。
        if label.width() > width:
            height += self._footer.horizontalScrollBar().sizeHint().height()
        return height

    def _fit_summary(self):
        height = 0
        if not self._footer.isHidden():
            width = self.viewport().width()
            height = self._summary_height(width)
            self._footer.setGeometry(0, self.height() - height, width, height)
        if self.viewportMargins().bottom() != height:
            self.setViewportMargins(0, 0, 0, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_summary()

    def content_height(self, width):
        height = super().content_height(width)
        if self._footer.isHidden():
            return height
        # 卡片按三行正文定最小高度。首次展开时汇总另计，避免刚好两行的金额被挤出视口。
        minimum = self.fontMetrics().lineSpacing() * 1.4 * T.OCR_SOURCE_LINES + 2 * self.document().documentMargin()
        return max(height, minimum) + self._summary_height(width)

    def _copy_total(self):
        total = self._numbers.total
        QApplication.clipboard().setText(total.replace(",", ""))
        show_toast(f"已复制求和：{total}")
