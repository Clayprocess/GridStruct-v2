"""文字与表格复核共用的悬浮工具组。"""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QToolButton


class FloatingTools(QFrame):
    """工具组按内容收紧；窄面板改为图标按钮，始终保持一排。"""

    def __init__(self, area, bottom=False):
        super().__init__(area)
        self.setObjectName("ZoomBar" if bottom else "TableFloatingTools")
        self._area = area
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
        self._area = area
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
        for button in buttons:
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        available = self._area.viewport().width() - (16 if self._bottom else 24)
        for button in reversed(buttons):
            if measure().width() <= available:
                break
            button.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.resize(measure())
        self.row.activate()
        viewport = self._area.viewport().geometry()
        y = viewport.bottom() - self.height() - 7 if self._bottom else viewport.top() + 12
        self.move(viewport.left() + (8 if self._bottom else 12), y)
        self.raise_()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.Show):
            self.place()
        return False
