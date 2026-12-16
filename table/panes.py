"""工作台专用控件。文字数据、撤销和排版确认仍由 OCR 面板负责。"""

from PySide6.QtCore import Qt, QSignalBlocker, QSize, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPainterPathStroker
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from ocr import OCRReviewPane, LAYOUTS
from styles import tokens as T
from ui import AppButton, AppDropdown, tinted_icon
from .document import escape_text
from .reference import markdown_button


class TaskProgress(QWidget):
    """放在可拖动的公共顶栏，切换或折叠卡片时仍能看到后台任务。"""

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_4, 0, 0, 0)
        layout.setSpacing(T.SPACE_1)
        layout.setAlignment(Qt.AlignVCenter)
        self.label = QLabel()
        self.label.setProperty("class", "muted")
        self.bar = QProgressBar()
        self.bar.setProperty("class", "slim")
        self.bar.setTextVisible(False)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self.hide()

    def sync(self, action, finished, total, unit, running):
        text = f"{action}中 {finished}/{total} {unit}"
        self.label.setText(text)
        self.bar.setAccessibleName(text)
        self.bar.setRange(0, total)
        self.bar.setValue(finished)
        self.setVisible(running)


class UploadFrame(QWidget):
    def sizeHint(self):
        return QSize(T.WORKBENCH_SOURCE_MIN, T.WORKBENCH_IMAGE_MIN)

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


class _RecentFile(QPushButton):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.setObjectName("RecentFile")
        self.setProperty("class", "ghost")
        self.setAutoDefault(False)
        self.setAccessibleName(path.name)
        self.setToolTip(str(path))
        self.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.width() - 2 * T.SPACE_2 - T.ICON_SIZE - T.SPACE_2
        name = self.fontMetrics().elidedText(self.path.name, Qt.ElideMiddle, width)
        self.setText(name.replace("&", "&&"))


class RecentFiles(QWidget):
    opened = Signal(object)
    cleared = Signal()

    def __init__(self):
        super().__init__()
        self.hide()
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QHBoxLayout()
        header.addSpacing(T.SPACE_2)
        title = QLabel("最近打开")
        title.setProperty("class", "muted")
        header.addWidget(title)
        header.addStretch()
        clear = QToolButton()
        clear.setObjectName("ClearRecent")
        clear.setProperty("class", "ghost")
        clear.setText("清空")
        clear.clicked.connect(self.cleared)
        header.addWidget(clear)
        layout.addLayout(header)

    def set_paths(self, paths):
        for row in self.rows:
            row.hide()
            row.deleteLater()
        self.rows.clear()
        for path in paths:
            row = _RecentFile(path)
            row.clicked.connect(lambda checked=False, p=path: self.opened.emit(p))
            self.layout().addWidget(row)
            self.rows.append(row)
        self.refresh_icons()
        self.setVisible(bool(paths))

    def refresh_icons(self):
        color = T.GEMINI[self.window()._mode]["note"]
        for row in self.rows:
            row.setIcon(tinted_icon("description" if row.path.suffix.lower() == ".pdf" else "image", color))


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
        self._copy.setText("复制")
        self.markdown = markdown_button(lambda: QApplication.clipboard().setText(
            escape_text(document.text()).replace("\n", "  \n")))
        self.footer.layout().insertWidget(self.footer.layout().indexOf(self._copy), self.markdown)
        self.resolve = AppButton("改用文档版式")
        self.resolve.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_2)
        layout.addWidget(self._tools)
        layout.addWidget(self._text, 1)
        status = QHBoxLayout()
        self._status.setWordWrap(True)
        status.addWidget(self._status, 1)
        status.addWidget(self.resolve)
        status.addWidget(self._export)
        layout.addLayout(status)
        layout.addWidget(self.footer)

    def _button(self, text, icon, tip, button_type=None):
        kind = {"copy": "primary", "arrow-right": "icon", "export": "icon"}.get(icon, "secondary")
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
