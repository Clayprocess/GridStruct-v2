"""文字与表格复核共用的悬浮工具组。"""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QToolButton

from styles import tokens as T
from .zoom import ZoomBar


class FloatingTools(QFrame):
    """工具组按内容收紧；窄面板改为图标按钮，始终保持一排。"""

    def __init__(self, area, bottom=False):
        super().__init__(area)
        self.setObjectName("ZoomBar" if bottom else "TableFloatingTools")
        self._area = area
        self._zoom_bar = None
        self._bottom = bottom
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(*( (2, 2, 2, 2) if bottom else (4, 4, 4, 4) ))
        self.row.setSpacing(6)
        area.viewport().installEventFilter(self)

    def group(self, *widgets):
        group = QFrame(self)
        group.setObjectName("TableToolGroup")
        row = QHBoxLayout(group)
        row.setContentsMargins(*( (0, 0, 0, 0) if self._bottom else (2, 2, 2, 2) ))
        row.setSpacing(2)
        for widget in widgets:
            row.addWidget(widget)
        self.row.addWidget(group)
        return group

    def set_area(self, area):
        """页码条随文字/表格模式移动，保留输入框与翻页信号连接。"""
        self._area.viewport().removeEventFilter(self)
        if self._zoom_bar is not None:
            self._zoom_bar.removeEventFilter(self)
        self._area = area
        self._zoom_bar = area.findChild(ZoomBar, options=Qt.FindDirectChildrenOnly)
        if self._zoom_bar is not None:
            self._zoom_bar.installEventFilter(self)
        self.setParent(area)
        area.viewport().installEventFilter(self)
        self.show()
        self.place()

    def place(self):
        buttons = [b for b in self.findChildren(QToolButton) if b.property("labelled")]
        def measure():
            for i in range(self.row.count()):
                group = self.row.itemAt(i).widget()
                group.layout().invalidate()
                group.layout().activate()
            self.row.invalidate()
            self.row.activate()
            # frame的QSS边框也占空间，不能只用子layout的sizeHint。
            return self.sizeHint()
        scheme = self.findChild(QComboBox, "TableScheme")
        if scheme is not None:
            scheme.setFixedWidth(T.WORKBENCH_SCHEME_WIDTH)
        labels = [label for label in self.findChildren(QLabel) if label.property("optional")]
        for label in labels:
            label.show()
        for button in buttons:
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        inset = T.SPACE_2 if self._bottom else T.SPACE_3
        if not self._bottom and self._area.viewportMargins().top():
            inset = 0
        available = self._area.viewport().width() - 2 * inset
        for button in reversed(buttons):
            if measure().width() <= available:
                break
            button.setToolButtonStyle(Qt.ToolButtonIconOnly)
        if scheme is not None and measure().width() > available:
            scheme.setFixedWidth(T.WORKBENCH_SCHEME_COMPACT)
        for label in labels:
            if measure().width() <= available:
                break
            label.hide()
        self.resize(measure())
        self.row.activate()
        viewport = self._area.viewport().geometry()
        if self._bottom:
            y = viewport.bottom() + 1 - self.height() - T.SPACE_2
            if self._zoom_bar is not None:
                zoom = self._zoom_bar.sizeHint()
                if self.width() + zoom.width() + 3 * T.SPACE_2 > viewport.width():
                    y -= zoom.height() + T.SPACE_2
        elif self._area.viewportMargins().top():
            y = viewport.top() - self._area.viewportMargins().top()
        else:
            y = viewport.top() + T.SPACE_3
        self.move(viewport.left() + inset, y)
        self.raise_()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.Show):
            self.place()
        return False
