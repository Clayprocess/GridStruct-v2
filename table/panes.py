"""工作台专用控件。文字数据、撤销和排版确认仍由 OCR 面板负责。"""

from PySide6.QtCore import QEvent, Qt, QSignalBlocker, Signal, Slot
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QVBoxLayout, QWidget

from ocr import OCRReviewPane, LAYOUTS
from styles import tokens as T
from ui import AppButton, AppDropdown, topmost_button


class ModeBar(QWidget):
    modeRequested = Signal(str)

    def __init__(self, window, *, initial_mode, has_image):
        super().__init__(window)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(T.SPACE_1)
        group = QButtonGroup(self)
        self._buttons = {}
        for mode, label, icon in (("text", "文字", "mode-text"), ("table", "表格", "table")):
            button = AppButton(label, icon=icon)
            button.setCheckable(True)
            button.setToolTip(label + "识别 (Ctrl+Tab)")
            button.clicked.connect(lambda checked=False, key=mode: self.modeRequested.emit(key))
            button.installEventFilter(self)
            self._buttons[mode] = button
            group.addButton(button)
            row.addWidget(button)
        if not has_image:
            self._buttons["table"].setEnabled(False)
            self._buttons["table"].setToolTip("当前记录不含原图，无法切换至表格识别")
            self._buttons["text"].setToolTip("文字识别")
        self.set_mode(initial_mode)
        # 置顶菜单复用原来的 Win32 切换与设置持久化，不显示额外图钉。
        key = "window/ocr_topmost" if initial_mode == "text" else "window/table_topmost"
        self._pin = topmost_button(window, key)
        self._pin.setParent(self)
        self._pin.hide()

    def set_mode(self, mode):
        self._buttons[mode].setChecked(True)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Left, Qt.Key_Right):
            button = self._buttons["text" if event.key() == Qt.Key_Left else "table"]
            if button.isEnabled():
                button.setFocus()
                button.click()
            return True
        return False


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
