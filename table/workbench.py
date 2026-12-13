"""表格校对的表格切换和金额预览；不持有校对文档。"""

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QScrollArea, QStyle, QStyleOptionToolButton,
    QStyleOptionViewItem, QTabBar, QToolButton,
)

from styles import tokens as T
from ui import MultilineDelegate, subscribe_theme, workbench_icon
from .reference import draw_link_frame, link_color

AMOUNT_ROLE = Qt.UserRole + 17
PENDING_ROLE = Qt.UserRole + 18


class PillLabel(QObject):
    """保留原按钮的状态、快捷键和 QSS 背景，统一绘制图文。"""

    def __init__(self, button, *, segment=False):
        super().__init__(button)
        if not segment:
            button.setProperty("workbenchPill", True)
        button.ensurePolished()
        width = button.fontMetrics().horizontalAdvance(button.text()) + T.ICON_SIZE + T.WORKBENCH_PILL_GAP
        button.setFixedSize(width + 2 * T.WORKBENCH_PILL_PADDING,
                            T.WORKBENCH_SEGMENT_HEIGHT if segment else T.WORKBENCH_PILL_HEIGHT)
        button.installEventFilter(self)

    def eventFilter(self, button, event):
        if event.type() != QEvent.Paint:
            return False
        # 原生 ToolButtonTextBesideIcon 的间距和左对齐由平台样式决定，QSS 无法指定图文间距。
        option = QStyleOptionToolButton()
        button.initStyleOption(option)
        option.text, option.icon = "", QIcon()
        with QPainter(button) as painter:
            button.style().drawComplexControl(QStyle.CC_ToolButton, option, painter, button)
            icon = QRect(T.WORKBENCH_PILL_PADDING, (button.height() - T.ICON_SIZE) // 2, T.ICON_SIZE, T.ICON_SIZE)
            button.icon().paint(painter, icon, Qt.AlignCenter,
                                QIcon.Normal if button.isEnabled() else QIcon.Disabled,
                                QIcon.On if button.isChecked() else QIcon.Off)
            label = button.rect().adjusted(icon.right() + 1 + T.WORKBENCH_PILL_GAP, 0, -T.WORKBENCH_PILL_PADDING, 0)
            color = option.palette.buttonText().color()
            if button.isChecked():
                color = QColor(T.GEMINI[button.window()._mode]["text"])
            painter.setPen(color)
            painter.drawText(label, Qt.AlignCenter, button.text())
        return True


class TableTabs(QTabBar):
    """表格标签槽宽不随选中、加粗或分析状态变化。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("TableTabs")
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.setElideMode(Qt.ElideNone)
        self.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.setAccessibleName("当前页的表格")

    def tabSizeHint(self, index):
        return QSize(80 + max(0, len(str(self.count())) - 2) * 8, 28)

    def minimumTabSizeHint(self, index):
        return self.tabSizeHint(index)


class TablePicker(QFrame):
    """结果卡顶栏的工作表标签；独立滚动，不挤占复核工具。"""

    def __init__(self, area, tabs):
        super().__init__(area)
        self.setObjectName("TablePicker")
        self._tabs = tabs
        self.available = 180
        self._layout_signature = None
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(2, 2, 2, 2)
        self._row.setSpacing(2)
        self._back = self._arrow("向左滚动工作表标签", -1)
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("TableTabViewport")
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFixedHeight(28)
        self._scroll.setWidget(tabs)
        self._row.addWidget(self._scroll, 1)
        self._forward = self._arrow("向右滚动工作表标签", 1)
        self._scroll.horizontalScrollBar().valueChanged.connect(self._sync_arrows)
        self._scroll.horizontalScrollBar().rangeChanged.connect(self._sync_arrows)
        tabs.currentChanged.connect(lambda _index: QTimer.singleShot(0, self.reveal_current))
        self.hide()

        subscribe_theme(self._refresh_icons)

    @Slot(str)
    def _refresh_icons(self, mode):
        self._back.setIcon(workbench_icon("chevron-left", mode))
        self._forward.setIcon(workbench_icon("chevron-right", mode))

    def _arrow(self, label, direction):
        button = QToolButton(self)
        button.setObjectName("TableTabArrow")
        button.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        button.setFixedSize(24, 28)
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.clicked.connect(lambda: self._scroll_by(direction))
        self._row.addWidget(button)
        return button

    def _scroll_by(self, direction):
        bar = self._scroll.horizontalScrollBar()
        bar.setValue(bar.value() + direction * max(80, round(self._scroll.viewport().width() * .8)))

    def _sync_arrows(self, *_args):
        bar = self._scroll.horizontalScrollBar()
        self._back.setEnabled(bar.value() > bar.minimum())
        self._forward.setEnabled(bar.value() < bar.maximum())

    def refresh(self, reveal=False):
        if self._tabs.count() < 2:
            self.hide()
            return
        self.show()
        available = self.available
        tab_width = self._tabs.tabSizeHint(0).width()
        content_width = tab_width * self._tabs.count()
        self._tabs.setFixedSize(content_width, 28)
        overflow = content_width + 6 > available
        self._back.setVisible(overflow)
        self._forward.setVisible(overflow)
        width = min(available, content_width + 6 + (52 if overflow else 0))
        self.resize(max(1, width), 34)
        self._row.activate()
        signature = (self._tabs.count(), available, tab_width)
        if reveal or signature != self._layout_signature:
            QTimer.singleShot(0, self.reveal_current)
        self._layout_signature = signature
        self._sync_arrows()

    def reveal_current(self):
        index = self._tabs.currentIndex()
        if index < 0:
            return
        rect = self._tabs.tabRect(index)
        bar = self._scroll.horizontalScrollBar()
        width = self._scroll.viewport().width()
        if rect.left() < bar.value():
            bar.setValue(rect.left())
        elif rect.right() >= bar.value() + width:
            bar.setValue(rect.right() - width + 1)
        self._sync_arrows()


class AmountDelegate(MultilineDelegate):
    linked = ()
    editing = Signal(bool)

    def eventFilter(self, editor, event):
        # 选词键交给原生编辑器，跳过父委托的提交、换格与取消。
        if (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape)
                and editor.window().space.composing):
            return False
        return super().eventFilter(editor, event)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        font = option.font
        font.setPointSizeF(T.GEMINI_METRICS["bodySize"] * self.parent().scale * 72 / self.parent().logicalDpiY())
        option.font = font

    def updateEditorGeometry(self, editor, option, index):
        font = option.font
        font.setPointSizeF(T.GEMINI_METRICS["bodySize"] * self.parent().scale * 72 / editor.logicalDpiY())
        editor.document().setDefaultFont(font)
        super().updateEditorGeometry(editor, option, index)
        # 末行没有下方空间时向上展开，仍在原生视口内。
        height = min(editor.parentWidget().height(), max(option.rect.height(), round(60 * self.parent().scale)))
        editor.resize(editor.width(), height)
        editor.move(editor.x(), min(editor.y(), editor.parentWidget().height() - height))

    def createEditor(self, parent, option, index):
        self.editing.emit(True)
        return super().createEditor(parent, option, index)

    def destroyEditor(self, editor, index):
        super().destroyEditor(editor, index)
        self.editing.emit(False)

    def paint(self, painter, option, index):
        mode = QApplication.instance().property("theme_mode") or "light"
        colors = T.THEMES[mode]
        preview = index.data(AMOUNT_ROLE)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        current = bool(opt.state & QStyle.State_HasFocus)
        opt.state &= ~QStyle.State_HasFocus
        text = opt.text
        opt.text = ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setClipRect(option.rect)
        pad = round(6 * self.parent().scale)
        rect = option.rect.adjusted(pad, 2, -pad, -2)
        if preview is None or preview.status not in ("changed", "ambiguous"):
            selected = bool(opt.state & QStyle.State_Selected)
            foreground = T.GEMINI[mode]["text"]
            linked = any(area.contains(index.column(), index.row()) for area in self.linked)
            if selected and mode == "dark":
                foreground = colors["table_selection_text"]
            elif not selected and linked:
                painter.fillRect(option.rect, link_color())
            elif not selected and index.data(PENDING_ROLE):
                painter.fillRect(option.rect, QColor(colors["table_pending"]))
                foreground = colors["table_pending_foreground"]
            painter.setPen(QColor(foreground))
            painter.setFont(opt.font)
            painter.drawText(rect, int(opt.displayAlignment) | int(Qt.TextWordWrap), text)
            if selected and linked:
                draw_link_frame(painter, option.rect)
            if current:
                painter.setPen(QPen(QColor(T.GEMINI[mode]["note"]), 1))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(option.rect.adjusted(0, 0, -1, -1))
        elif preview.status == "ambiguous":
            painter.fillRect(option.rect, QColor(colors["table_pending"]))
            painter.setPen(QColor(colors["table_pending_foreground"]))
            painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, preview.before + " ?")
        else:
            font = QFont(option.font)
            font.setPixelSize(T.FONT_SM)
            painter.setFont(font)
            half = rect.height() // 2
            before = rect.adjusted(0, 0, 0, -half)
            after = rect.adjusted(0, half, 0, 0)
            painter.setPen(QColor(colors["table_muted"]))
            painter.drawText(before, Qt.AlignRight | Qt.AlignVCenter, preview.before)
            painter.setPen(QColor(colors["table_foreground"]))
            painter.drawText(after, Qt.AlignRight | Qt.AlignVCenter, "→ " + preview.after)
        painter.restore()
