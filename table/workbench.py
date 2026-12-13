"""表格校对的表格切换和金额预览；不持有校对文档。"""

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QPushButton, QScrollArea, QStyle, QStyleOptionButton, QStyleOptionToolButton,
    QStyleOptionViewItem, QStyledItemDelegate, QTabBar, QToolButton,
)

from styles import tokens as T
from ui import MultilineDelegate, paint_svg, round_corners, subscribe_theme, workbench_icon
from .reference import draw_link_frame, link_color

AMOUNT_ROLE = Qt.UserRole + 17
PENDING_ROLE = Qt.UserRole + 18


class WorkbenchDropdown(QStyledItemDelegate):
    """保留原生下拉的键盘、焦点、模型和 activated 信号，只替换外观与弹层留白。"""

    def __init__(self, combo):
        super().__init__(combo)
        self.combo = combo
        combo.setItemDelegate(self)
        combo.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        view = combo.view()
        view.setMouseTracking(True)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.popup = popup = round_corners(view.window())
        popup.setObjectName("WorkbenchPopup")
        popup.setFrameShape(QFrame.NoFrame)
        popup.layout().setContentsMargins(12, 12, 12, 16)
        popup.installEventFilter(self)
        combo.installEventFilter(self)

    def sizeHint(self, option, index):
        font = QFont(self.combo.font())
        font.setPixelSize(T.FONT_MD)
        return QSize(QFontMetrics(font).horizontalAdvance(index.data()) + 2 * T.SPACE_3, T.WORKBENCH_PILL_HEIGHT)

    def paint(self, painter, option, index):
        g = T.GEMINI[self.combo.window()._mode]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            painter.setBrush(QColor(g["selected" if self.combo.window()._mode == "dark" else "hover"]))
            painter.setPen(Qt.NoPen)
            radius = T.GEMINI_METRICS["navRadius"]
            painter.drawRoundedRect(option.rect, radius, radius)
        font = option.font
        font.setPixelSize(T.FONT_MD)
        painter.setFont(font)
        painter.setPen(QColor(g["text"]))
        painter.drawText(option.rect.adjusted(T.SPACE_3, 0, 0, 0), Qt.AlignVCenter, index.data())
        painter.restore()

    def _position(self):
        combo = self.combo
        popup = self.popup
        width = max(combo.width() - 8, combo.view().sizeHintForColumn(0), T.GEMINI_METRICS["comboMin"] - 8)
        # 部分平台在弹层上下额外插入菜单间隔，去除后首尾项都能完整显示。
        layout = popup.layout()
        for i in range(layout.count()):
            spacer = layout.itemAt(i).spacerItem()
            if spacer:
                spacer.changeSize(0, 0)
        layout.invalidate()
        popup.resize(width + 24, combo.count() * T.WORKBENCH_PILL_HEIGHT + 28)
        bounds = combo.screen().availableGeometry()
        point = combo.mapToGlobal(QPoint(-8, combo.height() - T.SPACE_1))
        if point.y() + popup.height() > bounds.bottom():
            point.setY(combo.mapToGlobal(QPoint()).y() - popup.height() + T.SPACE_2)
        popup.move(max(bounds.left(), min(point.x(), bounds.right() - popup.width() + 1)),
                   max(bounds.top(), point.y()))

    def eventFilter(self, widget, event):
        if widget is self.popup and event.type() == QEvent.Show:
            self._position()
        if event.type() != QEvent.Paint:
            return False
        mode = self.combo.window()._mode
        g = T.GEMINI[mode]
        with QPainter(widget) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            if widget is self.combo:
                scale = widget.height() / T.WORKBENCH_PILL_HEIGHT
                painter.scale(scale, scale)
                width = round(widget.width() / scale)
                rect = QRect(0, 0, width, T.WORKBENCH_PILL_HEIGHT)
                painter.setPen(QPen(QColor(g["workbenchFocus" if widget.hasFocus() else "comboBorder"]), 1))
                painter.setBrush(QColor(g["selected" if widget.underMouse() or self.popup.isVisible() else "pill"]))
                radius = T.WORKBENCH_PILL_HEIGHT // 2
                painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), radius, radius)
                painter.setPen(QColor(g["text" if widget.isEnabled() else "note"]))
                font = widget.font()
                font.setPixelSize(T.FONT_MD)
                painter.setFont(font)
                if width < T.GEMINI_METRICS["comboMin"] and widget.objectName() == "TableScheme":
                    widget.itemIcon(widget.currentIndex()).paint(painter, QRect(12, 8, 16, 16))
                else:
                    painter.drawText(rect.adjusted(8, 0, -28, 0), Qt.AlignCenter, widget.currentText())
                workbench_icon("chevron-down", mode).paint(painter, QRect(width - 25, 8, 16, 16))
            else:
                draw_popup(painter, widget.rect(), g)
        return True


def draw_popup(painter, rect, colors):
    # 阴影完全留在透明窗口内，避免系统给圆角另套一层矩形阴影。
    m = T.GEMINI_METRICS
    rect = rect.adjusted(8, 8, -8, -12)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(m["shadow"]))
    for i in range(m["small"]):
        painter.setOpacity((m["small"] - i) / (4 * m["small"]))
        r = m["cardRadius"] + i
        painter.drawRoundedRect(rect.adjusted(-i, 4 - i, i, i + 4), r, r)
    painter.setOpacity(1)
    painter.setBrush(QColor(colors["popup"]))
    painter.drawRoundedRect(rect, m["cardRadius"], m["cardRadius"])


class ScaledTool(QObject):
    """Qt 的 QSS 会在绘制按钮时重新套用原字号，按原坐标绘制图文再整体变换。"""

    def __init__(self, widget, *, check=False):
        super().__init__(widget)
        self.check = check
        widget.installEventFilter(self)

    def eventFilter(self, button, event):
        if event.type() != QEvent.Paint:
            return False
        scale = button.window().space.scale
        if scale == 1:
            return False
        with QPainter(button) as painter:
            painter.scale(scale, scale)
            if isinstance(button, QFrame):
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(T.GEMINI[button.window()._mode]["pill"]))
                radius = T.WORKBENCH_PILL_HEIGHT // 2
                painter.drawRoundedRect(QRect(QPoint(), button.size() / scale), radius, radius)
                return True
            push = isinstance(button, QPushButton)
            option = QStyleOptionButton() if push else QStyleOptionToolButton()
            button.initStyleOption(option)
            option.rect.setSize(button.size() / scale)
            option.iconSize = QSize(T.ICON_SIZE, T.ICON_SIZE)
            if push:
                button.style().drawControl(QStyle.CE_PushButton, option, painter, button)
            else:
                button.style().drawComplexControl(QStyle.CC_ToolButton, option, painter, button)
                if self.check and button.isChecked():
                    color = T.THEMES[button.window()._mode]["table_selected_foreground"]
                    mark = QRectF(option.rect.width() - T.ICON_SIZE, (option.rect.height() - T.CARET_SIZE) / 2,
                                  T.CARET_SIZE, T.CARET_SIZE)
                    paint_svg(painter, "check", color, mark)
        return True


class PillLabel(QObject):
    """保留原按钮的状态、快捷键和 QSS 背景，统一绘制图文。"""

    def __init__(self, button, *, segment=False):
        super().__init__(button)
        if not segment:
            button.setProperty("workbenchPill", True)
        button.ensurePolished()
        width = button.fontMetrics().horizontalAdvance(button.text()) + T.ICON_SIZE + T.WORKBENCH_PILL_GAP
        self.size = QSize(width + 2 * T.WORKBENCH_PILL_PADDING,
                          T.WORKBENCH_SEGMENT_HEIGHT if segment else T.WORKBENCH_PILL_HEIGHT)
        button.setFixedSize(self.size)
        button.installEventFilter(self)

    def eventFilter(self, button, event):
        if event.type() != QEvent.Paint:
            return False
        # 原生 ToolButtonTextBesideIcon 的间距和左对齐由平台样式决定，QSS 无法指定图文间距。
        option = QStyleOptionToolButton()
        button.initStyleOption(option)
        option.text, option.icon = "", QIcon()
        with QPainter(button) as painter:
            painter.scale(button.width() / self.size.width(), button.height() / self.size.height())
            option.rect.setSize(self.size)
            button.style().drawComplexControl(QStyle.CC_ToolButton, option, painter, button)
            icon = QRect(T.WORKBENCH_PILL_PADDING, (self.size.height() - T.ICON_SIZE) // 2, T.ICON_SIZE, T.ICON_SIZE)
            button.icon().paint(painter, icon, Qt.AlignCenter,
                                QIcon.Normal if button.isEnabled() else QIcon.Disabled,
                                QIcon.On if button.isChecked() else QIcon.Off)
            label = option.rect.adjusted(icon.right() + 1 + T.WORKBENCH_PILL_GAP, 0, -T.WORKBENCH_PILL_PADDING, 0)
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
        self.scale = 1.
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.setElideMode(Qt.ElideNone)
        self.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.setAccessibleName("当前页的表格")

    def tabSizeHint(self, index):
        return QSize(80 + max(0, len(str(self.count())) - 2) * 8, 28) * self.scale

    def minimumTabSizeHint(self, index):
        return self.tabSizeHint(index)


class TablePicker(QFrame):
    """结果卡左下角的工作表标签；独立滚动，不挤占复核工具。"""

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
        scale = self.window().space.scale
        # 表号仍由原生标签按常规字号绘制，缩小时保留双位数字的空间，超宽靠滚动。
        self._tabs.scale = max(.75, scale)
        self._tabs.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE) * self._tabs.scale)
        for button in (self._back, self._forward):
            button.setFixedSize(QSize(24, 28) * scale)
            button.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE) * scale)
        tab_size = self._tabs.tabSizeHint(0)
        self._scroll.setFixedHeight(tab_size.height())
        tab_width = tab_size.width()
        content_width = tab_width * self._tabs.count()
        self._tabs.setFixedSize(content_width, tab_size.height())
        overflow = content_width + 6 > available
        self._back.setVisible(overflow)
        self._forward.setVisible(overflow)
        width = min(available, content_width + 6 + (round(52 * scale) if overflow else 0))
        self.resize(max(1, width), tab_size.height() + 2 * self._row.contentsMargins().top())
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
        font.setPixelSize(T.GEMINI_METRICS["bodySize"])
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

    def _amount_font(self):
        # 小倍率仍须能读清负号、小数点与前导数字。
        font = self.parent().font()
        font.setPixelSize(round(T.FONT_SM * max(1., self.parent().scale)))
        return font

    @staticmethod
    def _amount_lines(preview):
        if preview.status == "ambiguous":
            return (preview.before + " ?",)
        return preview.before, "→ " + preview.after

    def amount_size(self, preview):
        metrics = QFontMetrics(self._amount_font())
        lines = self._amount_lines(preview)
        width = max(metrics.horizontalAdvance(text) for text in lines)
        return QSize(width + 2 * T.SPACE_1, (metrics.height() + T.SPACE_1) * len(lines))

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
            # 直接变换矢量绘制坐标，避免字体像素取整让临界宽度的字跳到下一行。
            view = self.parent()
            painter.save()
            painter.translate(option.rect.topLeft())
            painter.scale(view.scale, view.scale)
            logical = QRect(0, 0, round(view.cell_width(index)), round(option.rect.height() / view.scale))
            painter.drawText(logical.adjusted(6, 2, -6, -2), int(opt.displayAlignment) | int(Qt.TextWordWrap), text)
            painter.restore()
            if selected and linked:
                draw_link_frame(painter, option.rect)
            if current:
                painter.setPen(QPen(QColor(T.GEMINI[mode]["note"]), 1))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(option.rect.adjusted(0, 0, -1, -1))
        else:
            ambiguous = preview.status == "ambiguous"
            background = colors["table_pending"] if ambiguous else T.GEMINI[mode]["selected"]
            painter.fillRect(option.rect, QColor(background))
            painter.setFont(self._amount_font())
            lines = self._amount_lines(preview)
            rect = option.rect.adjusted(T.SPACE_1, 0, -T.SPACE_1, 0)
            rect.setHeight(rect.height() // len(lines))
            for i, line in enumerate(lines):
                color = "table_pending_foreground" if ambiguous else ("table_foreground" if i else "table_muted")
                painter.setPen(QColor(colors[color]))
                painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, line)
                rect.translate(0, rect.height())
        painter.restore()
