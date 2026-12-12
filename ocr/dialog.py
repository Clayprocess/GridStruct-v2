"""共享识别工作台内的文字校对面板；每页保留编辑器与原生撤销历史。"""

from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, QSize, Qt, Slot
from PySide6.QtGui import QKeySequence, QPainter, QShortcut, QTransform
from PySide6.QtWidgets import (
    QApplication, QComboBox, QGraphicsScene, QGraphicsTextItem, QGraphicsView,
    QHBoxLayout, QLabel, QSizePolicy, QSplitter, QToolButton, QVBoxLayout, QWidget,
)
from styles import tokens as T
from ui import (
    FloatingTools, PreviewZoom, TranslationPreview, ZoomBar, paint_svg, show_toast,
    subscribe_theme, tinted_icon, workbench_icon,
)
from ui.motion import animation
from .editor import OCRTextEdit
from .layer import add_text_layer
from .layout import LAYOUTS


class _ImagePreview(QGraphicsView):
    """原图预览，缩放与拖动交给 ui.zoom（同表格识别）。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("OCRPreview")
        self.setScene(QGraphicsScene(self))
        self.zoom = PreviewZoom(self, self, self, shortcut=False)
        self.setAlignment(Qt.AlignCenter)
        # 缩小显示时不开平滑，文字笔画会被隔行丢掉，看着发虚、锯齿。
        self.setRenderHint(QPainter.SmoothPixmapTransform)

    def zoom_scale(self):
        return self.transform().m11()

    def set_zoom_scale(self, scale):
        self.setTransform(QTransform.fromScale(scale, scale))
        margin = self.zoom.vertical_margin / scale
        self.setSceneRect(self.scene().sceneRect().adjusted(0, -margin, 0, margin))

    def fit_zoom_scale(self, size):
        rect = self.scene().sceneRect()
        # 历史纯文字结果没有原图，预览隐藏，场景为空。
        if rect.isEmpty():
            return 1.0
        return min(size.width() / rect.width(), size.height() / rect.height())

    def to_content(self, point):
        return self.mapToScene(point)

    def from_content(self, point):
        return QPointF(self.mapFromScene(point))

    def pans_at(self, point):
        return not isinstance(self.itemAt(point), QGraphicsTextItem)


class _ReadingEditor(OCRTextEdit):
    """阅读缩放只改变文档默认字体，不给正文写入字号格式。"""

    def __init__(self, mode):
        self.scale = 1.
        super().__init__(mode)
        self.setProperty("review", True)
        self._bar = ZoomBar(self, self, reading=True)
        self._bar.update_state()
        self._apply_font()

    @property
    def fitted(self):
        return self.scale == 1.

    def fit(self):
        self.set_scale(1.)

    def zoom_by(self, factor):
        self.set_scale(self.scale * factor)

    def set_scale(self, scale):
        self.scale = max(.5, min(4., scale))
        self._apply_font()
        self._bar.update_state()
        self.setFocus()
        self.ensureCursorVisible()

    def _apply_font(self):
        font = self.font()
        font.setPointSizeF(T.FONT_LG * self.scale * 72 / self.logicalDpiY())
        self.document().setDefaultFont(font)

    def changeEvent(self, event):
        super().changeEvent(event)
        # Qt 在重新应用全局 QSS 时会把控件字体同步回 QTextDocument。
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._apply_font()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier and event.angleDelta().y():
            self.zoom_by(ZoomBar.STEP ** (event.angleDelta().y() / 120))
            event.accept()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._bar.place()


class _CopySpaceButton(QToolButton):
    def sizeHint(self):
        return super().sizeHint() + QSize(20, 0)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            color = T.THEMES[QApplication.instance().property("theme_mode") or "light"]["table_selected_foreground"]
            painter = QPainter(self)
            paint_svg(painter, "check", color, QRectF(self.width() - 16, (self.height() - 12) / 2, 12, 12))
            painter.end()


class OCRReviewPane(QWidget):
    def __init__(self, document, pixmap, parent=None, *, page_prefix=""):
        super().__init__(parent)
        self.setObjectName("OCRReview")
        self._page_prefix = page_prefix
        self._document, self._pixmap = document, pixmap
        self._mode = QApplication.instance().property("theme_mode") or "light"
        self._icons = []
        self._layer = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_2)
        self._preview = _ImagePreview()
        self._preview.setMinimumWidth(200)
        self._zoom = self._preview.zoom
        self._text = _ReadingEditor(self._mode)
        self._text.setMinimumWidth(T.WORKBENCH_RESULT_MIN)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._preview)
        self.splitter.addWidget(self._text)
        self.splitter.setSizes([450, 550])
        self._body = QHBoxLayout()
        self._body.setSpacing(T.SPACE_2)
        self._body.addWidget(self.splitter, 2)
        layout.addLayout(self._body, 1)

        self._tools = FloatingTools(self._text)
        self._pending = QLabel()
        self._pending.setObjectName("TablePending")
        self._pending.setToolTip("模型置信度较低，仅供参考；文字正确时无需修改")
        self._next = self._button("下一处", "arrow-right", "下一处低置信度文字 (F8)")
        self._next.clicked.connect(self._text.next_pending)
        self._pending_group = self._tools.group(self._pending, self._next)
        self._layouts = QComboBox()
        self._layouts.setAccessibleName("文字排版")
        for mode, label, tip in LAYOUTS:
            self._layouts.addItem(label, mode)
            self._layouts.setItemData(self._layouts.count() - 1, tip, Qt.ToolTipRole)
        self._layouts.currentIndexChanged.connect(self._choose_layout)
        self._no_spaces = self._button("去空格", "eraser", "仅复制时去掉普通和全角空格，不修改正文", _CopySpaceButton)
        self._no_spaces.setCheckable(True)
        self._translate = self._button("翻译", "languages", "离线翻译选中文字，未选中时翻译全文")
        self._translate.clicked.connect(self._translate_text)
        self._tools.group(self._layouts, self._no_spaces, self._translate)

        footer = QHBoxLayout()
        self._status = QLabel()
        self._status.setObjectName("OCRStatus")
        footer.addWidget(self._status, 1)
        self._copy = self._button("复制全文", "copy", "复制全部文字 (Ctrl+Shift+C)")
        self._copy.setProperty("class", "primary")
        self._copy.clicked.connect(self._copy_all)
        footer.addWidget(self._copy)
        layout.addLayout(footer)
        self._next_shortcut = QShortcut(QKeySequence("F8"), self, self._text.next_pending)
        self._copy_shortcut = QShortcut(QKeySequence("Ctrl+Shift+C"), self, self._copy_all)
        self._fit_shortcut = QShortcut(QKeySequence("Ctrl+0"), self, self._fit_active)
        for shortcut in (self._next_shortcut, self._copy_shortcut, self._fit_shortcut):
            shortcut.setContext(Qt.WindowShortcut)
        self._text.marksChanged.connect(self._update_status)
        document.changed.connect(self._show_layout)
        document.focused.connect(self._scroll_preview)
        self._text.set_document(document)
        self._show_layout()
        self.set_source_pixmap(pixmap)
        self._zoom.fit()
        subscribe_theme(self._refresh_theme)

    @Slot(str)
    def _refresh_theme(self, mode):
        self._mode = mode
        self._text.set_mode(mode)
        for button, name in self._icons:
            if button is self._copy:
                button.setIcon(tinted_icon(name, T.THEMES[mode]["primary_foreground"]))
            else:
                button.setIcon(workbench_icon(name, mode))

    def set_source_pixmap(self, pixmap):
        """文件页离开时卸载原图，回来重渲；不重绑全文以保留原生撤销栈。"""
        self._zoom.stop_pan()
        self._pixmap = pixmap
        self._layer = None
        scene = self._preview.scene()
        scene.clear()
        scene.setSceneRect(0, 0, 0, 0)
        if pixmap is not None:
            scene.addPixmap(pixmap).setTransformationMode(Qt.SmoothTransformation)
            self._layer = add_text_layer(scene, self._document, self._mode, dpr=pixmap.devicePixelRatio())
            size = pixmap.deviceIndependentSize()
            scene.setSceneRect(0, 0, size.width(), size.height())
        self._preview.setVisible(pixmap is not None)
        self._update_status()

    def _sync_shortcuts(self):
        visible = self.isVisible()
        self._next_shortcut.setEnabled(visible and bool(self._text.pending_spans()))
        self._copy_shortcut.setEnabled(visible)
        self._fit_shortcut.setEnabled(visible)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_shortcuts()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_shortcuts()

    @property
    def preview(self):
        return self._preview

    @property
    def zoom(self):
        return self._zoom

    def _button(self, text, icon, tip, button_type=QToolButton):
        button = button_type()
        button.setText(text)
        self._icons.append((button, icon))
        button.setIcon(workbench_icon(icon, self._mode))
        button.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        button.setProperty("class", "ghost")
        button.setProperty("labelled", True)
        button.setToolTip(tip)
        return button

    def cancel_selection(self):
        self._zoom.stop_pan()
        item = self._preview.scene().focusItem()
        if isinstance(item, QGraphicsTextItem):
            cursor = item.textCursor()
            cursor.clearSelection()
            item.setTextCursor(cursor)
        cursor = self._text.textCursor()
        cursor.clearSelection()
        self._text.setTextCursor(cursor)

    def _fit_active(self):
        if self._preview.hasFocus() or self._preview.isAncestorOf(QApplication.focusWidget()):
            self._zoom.fit()
        else:
            self._text.fit()

    def _choose_layout(self, index):
        self._text.choose_layout(self._layouts.itemData(index))
        self._show_layout()

    @Slot()
    def _show_layout(self):
        with QSignalBlocker(self._layouts):
            self._layouts.setCurrentIndex(self._layouts.findData(self._document.layout))

    @Slot()
    def _update_status(self):
        if not self._document.text():
            message = "未检测到文字，可直接输入"
        else:
            message = "已修改，复制以这里为准" if self._document.draft is not None else "可直接修改文字"
            if self._layer is not None:
                message += " · 点原图上的字，定位到这里"
        self._status.setText(self._page_prefix + message)
        count = len(self._text.pending_spans())
        self._pending.setText(f"低置信度 {count} 处")
        self._pending_group.setVisible(count > 0)
        self._sync_shortcuts()
        self._tools.place()
        self._text.setViewportMargins(0, self._tools.height() + T.SPACE_2,
                                      0, self._text._bar.sizeHint().height() + T.SPACE_2)

    @Slot(object)
    def _scroll_preview(self, ids):
        wanted = set(ids)
        if self._layer is not None:
            margin = self._zoom.vertical_margin
            safe = self._preview.viewport().rect().adjusted(0, margin, 0, -margin)
            visible = self._preview.mapToScene(safe).boundingRect()
            for item in self._layer.childItems():
                rect = item.sceneBoundingRect()
                if wanted.intersection(item._ids) and not visible.contains(rect):
                    rect.setWidth(min(rect.width(), visible.width() / 2))
                    self._preview.ensureVisible(rect, T.SPACE_4, margin)

    def _translate_text(self):
        item = self._preview.scene().focusItem()
        selected = item.textCursor().selectedText().replace("\u2029", "\n") if isinstance(item, QGraphicsTextItem) else ""
        panel = TranslationPreview.from_editor(self, self._text, selected)
        # 小窗口先让原图缩窄，正文仍保留工具条和可编辑区。
        minimum = self._preview.minimumWidth()
        self._preview.setMinimumWidth(T.TRANSLATION_SOURCE_MIN)
        panel.dismissed.connect(lambda: self._preview.setMinimumWidth(minimum))
        panel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self._body.addWidget(panel, 1)
        expand = animation(panel, b"maximumWidth")
        expand.setStartValue(0)
        expand.setEndValue(T.TRANSLATION_WIDTH)
        expand.start()
        panel.show()

    def _copy_all(self):
        text = self._document.text()
        if self._no_spaces.isChecked():
            text = text.replace(" ", "").replace("\u3000", "")
        QApplication.clipboard().setText(text)
        show_toast("已复制全文")
