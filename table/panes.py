"""工作台专用控件。文字数据、撤销和排版确认仍由 OCR 面板负责。"""

from PySide6.QtCore import Qt, QSignalBlocker, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPainterPathStroker
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ocr import OCRReviewPane, LAYOUTS
from styles import tokens as T
from ui import AppButton, AppDropdown


class UploadFrame(QWidget):
    def paintEvent(self, event):
        # QSS 分边画虚线，在转角处会拼成长实线。镜像同一段弧线，让四角节奏相同。
        x = (self.width() - T.HAIRLINE) / 2
        y = (self.height() - T.HAIRLINE) / 2
        radius = T.GEMINI_METRICS["cardRadius"]
        path = QPainterPath()
        path.moveTo(0, -y)
        path.lineTo(x - radius, -y)
        path.arcTo(x - 2 * radius, -y, 2 * radius, 2 * radius, 90, -90)
        path.lineTo(x, 0)
        # 整数个周期，两端都停在间隙中央，缩窗时边线中点不会叠笔。
        length = path.length()
        period = length / round(length / T.SPACE_2) / T.HAIRLINE
        stroke = QPainterPathStroker()
        stroke.setWidth(T.HAIRLINE)
        stroke.setCapStyle(Qt.RoundCap)
        stroke.setDashPattern([period / 2, period / 2])
        stroke.setDashOffset(period * .75)
        outline = stroke.createStroke(path)
        color = QColor(T.GEMINI[self.window()._mode]["scrollThumb"])
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.translate(self.width() / 2, self.height() / 2)
            for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                painter.save()
                painter.scale(sx, sy)
                painter.fillPath(outline, color)
                painter.restore()


class TextPane(OCRReviewPane):
    def __init__(self, document, pixmap, *, page_prefix):
        super().__init__(document, pixmap, page_prefix=page_prefix)
        # 只替换工作台使用的排版控件，保留 OCR 对草稿与排版确认的处理。
        document.changed.disconnect(self._show_layout)
        old = self._layouts
        self._layouts = AppDropdown()
        self._layouts.setAccessibleName(old.accessibleName())
        self._layouts.set_items([(label, mode) for mode, label, _ in LAYOUTS], current=document.layout)
        self._tools.layout().setSpacing(2)
        self._tools.layout().replaceWidget(old, self._layouts)
        old.hide()
        old.deleteLater()
        self._layouts.value_changed.connect(self._select_layout)
        document.changed.connect(self._sync_layout)
        self.preview.setFocusPolicy(Qt.TabFocus)
        self.preview.setTransformationAnchor(self.preview.ViewportAnchor.NoAnchor)
        self._text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._text.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._translate.clicked.disconnect(self._translate_text)
        self.footer.layout().insertWidget(0, self._translate)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_2)
        layout.addWidget(self._tools)
        layout.addWidget(self._text, 1)
        layout.addWidget(self._status)
        layout.addWidget(self.footer)

    def _button(self, text, icon, tip, button_type=None):
        kind = {"copy": "primary", "arrow-right": "icon"}.get(icon, "secondary")
        button = AppButton(text, kind=kind, icon=icon)
        button.setToolTip(tip)
        return button

    @Slot()
    def _update_status(self):
        super()._update_status()
        count = len(self._text.pending_spans())
        if count >= 10:
            self._pending.setText(f"待核 {count}")

    @Slot()
    def _sync_layout(self):
        with QSignalBlocker(self._layouts):
            self._layouts.set_current_value(self._document.layout)

    def _select_layout(self, mode):
        self._text.choose_layout(mode)
        self._sync_layout()
