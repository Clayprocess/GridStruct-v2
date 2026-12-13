"""共享识别工作台内的文字校对面板；每页保留编辑器与原生撤销历史。"""

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, Qt, Slot
from PySide6.QtGui import QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QGraphicsScene, QGraphicsTextItem, QGraphicsView,
    QHBoxLayout, QLabel, QFileDialog, QToolButton, QWidget,
)
from styles import tokens as T
from ui import (
    TranslationPreview, paint_svg, save_error_hint, show_toast, show_message,
    subscribe_theme, tinted_icon, workbench_icon,
)
from .editor import OCRTextEdit
from .layer import add_text_layer
from .layout import LAYOUTS


class _ImagePreview(QGraphicsView):
    """原图及其可命中的文字层共用图像变换。。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("OCRPreview")
        self.setScene(QGraphicsScene(self))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignCenter)
        # 缩小显示时不开平滑，文字笔画会被隔行丢掉，看着发虚、锯齿。
        self.setRenderHint(QPainter.SmoothPixmapTransform)

class _ReadingEditor(OCRTextEdit):
    """阅读缩放只改变文档默认字体，不给正文写入字号格式。"""

    def __init__(self, mode):
        self.scale = 1.
        super().__init__(mode)
        self.setProperty("review", True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._apply_font()

    def set_scale(self, scale):
        if scale != self.scale:
            self.scale = scale
            self._apply_font()

    def _apply_font(self):
        font = self.font()
        font.setPointSizeF(T.FONT_LG * self.scale * 72 / self.logicalDpiY())
        self.document().setDefaultFont(font)

    def changeEvent(self, event):
        super().changeEvent(event)
        # Qt 在重新应用全局 QSS 时会把控件字体同步回 QTextDocument。
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._apply_font()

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
        self._preview = _ImagePreview()
        self._preview.setParent(self)
        self._text = _ReadingEditor(self._mode)
        self._text.setParent(self)
        self._tools = QWidget(self)
        row = QHBoxLayout(self._tools)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(T.SPACE_1)
        self._pending = QLabel()
        self._pending.setObjectName("TablePending")
        self._pending.setToolTip("识别把握较低的文字，建议核对；无误可忽略")
        self._next = self._button("下一处", "arrow-right", "跳到下一处待核对文字 (F8)")
        self._next.clicked.connect(self._text.next_pending)
        row.addWidget(self._pending)
        row.addWidget(self._next)
        self._layouts = QComboBox()
        self._layouts.setAccessibleName("文字排版")
        for mode, label, tip in LAYOUTS:
            self._layouts.addItem(label, mode)
            self._layouts.setItemData(self._layouts.count() - 1, tip, Qt.ToolTipRole)
        self._layouts.currentIndexChanged.connect(self._choose_layout)
        self._no_spaces = self._button("去空格", "eraser", "复制时自动去除空格，不影响当前正文", _CopySpaceButton)
        self._no_spaces.setCheckable(True)
        self._translate = self._button("翻译", "languages", "离线翻译 (Ctrl+Shift+T)")
        self._translate.clicked.connect(self._translate_text)
        row.addWidget(self._layouts)
        row.addWidget(self._no_spaces)
        row.addStretch()
        self._translate.setParent(self)
        self._translate.setCheckable(True)
        self._translate.setProperty("class", "outline")

        self.footer = QWidget(self)
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(T.SPACE_2)
        self._status = QLabel()
        self._status.setObjectName("OCRStatus")
        self._status.setParent(self)
        footer.addStretch()
        self._status.setMinimumWidth(0)
        self._export = self._button("导出", "export", "导出文字为 TXT (Ctrl+S)")
        self._export.setProperty("class", "outline")
        self._export.clicked.connect(self._export_text)
        footer.addWidget(self._export)
        self._copy = self._button("复制文字", "copy", "复制全部文字 (Ctrl+Shift+C)")
        self._copy.setProperty("class", "primary")
        self._copy.clicked.connect(self._copy_all)
        footer.addWidget(self._copy)
        QShortcut("Ctrl+S", self, self._export.click)
        QShortcut("Ctrl+Shift+T", self, self._translate.click)
        self._next_shortcut = QShortcut(QKeySequence("F8"), self, self._text.next_pending)
        self._copy_shortcut = QShortcut(QKeySequence("Ctrl+Shift+C"), self, self._copy_all)
        for shortcut in (self._next_shortcut, self._copy_shortcut):
            shortcut.setContext(Qt.WindowShortcut)
        self._text.marksChanged.connect(self._update_status)
        document.changed.connect(self._show_layout)
        document.focused.connect(self._scroll_preview)
        self._text.set_document(document)
        self._show_layout()
        self.set_source_pixmap(pixmap)
        subscribe_theme(self._refresh_theme)

    @Slot(str)
    def _refresh_theme(self, mode):
        self._mode = mode
        self._text.set_mode(mode)
        for button, name in self._icons:
            if button is self._copy:
                button.setIcon(tinted_icon(name, T.GEMINI_METRICS["white"]))
            else:
                button.setIcon(workbench_icon(name, mode))

    def set_source_pixmap(self, pixmap):
        """文件页离开时卸载原图，回来重渲；不重绑全文以保留原生撤销栈。"""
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

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_shortcuts()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_shortcuts()

    @property
    def preview(self):
        return self._preview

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
        item = self._preview.scene().focusItem()
        if isinstance(item, QGraphicsTextItem):
            cursor = item.textCursor()
            cursor.clearSelection()
            item.setTextCursor(cursor)
        cursor = self._text.textCursor()
        cursor.clearSelection()
        self._text.setTextCursor(cursor)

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
            message = "未识别到文字，可直接输入"
        else:
            message = "已修改，复制时将以此内容为准" if self._document.draft is not None else "可直接修改文字"
            if self._layer is not None:
                self._status.setToolTip("点原图上的字，定位到这里")
        self._status.setText(self._page_prefix + message)
        count = len(self._text.pending_spans())
        self._pending.setText(f"待核对 {count} 处")
        self._pending.setVisible(count > 0)
        self._next.setVisible(count > 0)
        self._sync_shortcuts()

    @Slot(object)
    def _scroll_preview(self, ids):
        if self.isVisible():
            self.window().space.reveal_cursor()

    def _export_text(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出文字", "识别文字.txt", "文本文件 (*.txt)")
        if path:
            try:
                Path(path).write_text(self._document.text(), encoding="utf-8")
            except OSError as exc:
                logging.exception("导出识别文字失败")
                show_message(self, "无法导出文字", save_error_hint(exc))
            else:
                show_toast("已导出文字")

    def _translate_text(self):
        if TranslationPreview.dismiss(self):
            return
        item = self._preview.scene().focusItem()
        selected = item.textCursor().selectedText().replace("\u2029", "\n") if isinstance(item, QGraphicsTextItem) else ""
        panel = TranslationPreview.from_editor(self, self._text, selected)
        self.window().space.open_panel(panel, self._translate)

    def _copy_all(self):
        text = self._document.text()
        if self._no_spaces.isChecked():
            text = text.replace(" ", "").replace("\u3000", "")
        QApplication.clipboard().setText(text)
        show_toast("已复制全文")
