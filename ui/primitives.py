"""与 Qt Quick 共用尺寸和调色板的 Widgets 胶囊控件。"""

from math import ceil

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, QStringListModel, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QButtonGroup, QHBoxLayout, QLabel, QListView, QSizePolicy, QStyle, QStyledItemDelegate, QWidget,
)

from styles import tokens as T
from .icons import paint_svg
from .motion import tween

M = T.GEMINI_METRICS
HEIGHT = M["control"]
SHADOW_SPACE = M["small"] + M["tiny"]


def _colors():
    return T.GEMINI[QApplication.instance().property("theme_mode") or "light"]


class StatusLabel(QLabel):
    def __init__(self, *, compact_text=""):
        super().__init__()
        self._compact_text = compact_text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(HEIGHT)

    def paintEvent(self, event):
        text = self.text().replace("\n", " ")
        metrics = self.fontMetrics()
        if self._compact_text and metrics.horizontalAdvance(text) > self.width():
            text = self._compact_text
        line = metrics.elidedText(text, Qt.ElideMiddle, self.width())
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            painter.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, line)

    def setText(self, message):
        super().setText(message)
        self.setToolTip(message)


class _Pill(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(HEIGHT)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)
        font = self.font()
        font.setPixelSize(M["buttonSize"])
        font.setWeight(QFont.Medium)
        self.setFont(font)
        self._hover = tween(self)
        self._hover.setStartValue(0.)
        self._hover.setEndValue(1.)
        # Qt 的零时长动画初值是终点，关闭系统动画时要先回到未悬停的起点。
        if not self._hover.duration():
            self._hover.setDirection(self._hover.Direction.Backward)
            self._hover.start()
        self._hover.valueChanged.connect(self.update)

    def enterEvent(self, event):
        self._hover.setDirection(self._hover.Direction.Forward)
        self._hover.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover.setDirection(self._hover.Direction.Backward)
        self._hover.start()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def _background(self, painter, base, hover, border=M["clear"]):
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(.48)
        if self.hasFocus() and self.window().testAttribute(Qt.WA_KeyboardFocusChange):
            border = _colors()["workbenchFocus"]
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(base))
        radius = HEIGHT / 2
        painter.drawRoundedRect(self.rect(), radius, radius)
        painter.save()
        painter.setOpacity(painter.opacity() * (1 if self.isDown() or self.isChecked()
                                                else self._hover.currentValue()))
        painter.setBrush(QColor(hover))
        face = QRectF(self.rect())
        painter.drawRoundedRect(face, radius, radius)
        painter.restore()
        painter.setPen(QPen(QColor(border), T.HAIRLINE))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(face.adjusted(.5, .5, -.5, -.5), radius, radius)


class AppButton(_Pill):
    """icon 使用资产名。shortcut 可传文字或每次悬停时读取当前快捷键的函数。"""

    _padding = M["buttonPadding"]

    def __init__(self, text, parent=None, *, kind="secondary", icon="", shortcut=""):
        if kind not in ("primary", "secondary", "outline", "icon") or (kind == "icon" and not icon):
            raise ValueError("按钮只支持 primary、secondary、outline 或带图标的 icon")
        super().__init__(parent)
        self.kind = kind
        self._symbol = icon
        self._shortcut = shortcut
        self.setText(text)
        if kind == "icon":
            self.setFixedWidth(HEIGHT)
        if shortcut or kind == "icon":
            self._refresh_tip()

    def set_symbol(self, text, icon):
        self._symbol = icon
        self.setText(text)
        self._refresh_tip()
        self.updateGeometry()
        self.update()

    def _refresh_tip(self):
        key = self._shortcut() if callable(self._shortcut) else self._shortcut
        self.setToolTip(f"{self.text()} ({key})" if key else self.text())

    def event(self, event):
        if event.type() in (QEvent.Enter, QEvent.ToolTip) and callable(self._shortcut):
            self._refresh_tip()
        return super().event(event)

    def sizeHint(self):
        if self.kind == "icon":
            return QSize(HEIGHT, HEIGHT)
        width = self.fontMetrics().horizontalAdvance(self.text()) + 2 * self._padding
        if self._symbol:
            width += M["iconSize"] + M["iconGap"]
        return QSize(width, HEIGHT)

    def paintEvent(self, event):
        g = _colors()
        with QPainter(self) as p:
            if self.kind == "primary":
                self._background(p, g["copy"], g["copyHover"])
                color = M["white"]
            else:
                if self.kind == "icon":
                    hover = g["closeHover"] if self.objectName() == "ChromeClose" else g["hover"]
                    self._background(p, M["clear"], hover)
                elif self.kind == "outline":
                    self._background(p, g["hover"], g["selected"], g["off"])
                else:
                    self._background(p, g["pill"], g["selected"])
                color = g["text"]
            self._draw_label(p, color)

    def _draw_label(self, p, color):
        size = M["iconSize"]
        x = (self.width() - self.sizeHint().width()) / 2 + self._padding
        if self.kind == "icon":
            x = (self.width() - size) / 2
        if self._symbol:
            paint_svg(p, self._symbol, color, QRectF(x, (HEIGHT - size) / 2, size, size))
            x += size + M["iconGap"]
        if self.kind != "icon":
            p.setPen(QColor(color))
            p.drawText(QRectF(x, 0, self.width() - x, HEIGHT), Qt.AlignVCenter, self.text())


class _Segment(AppButton):
    _padding = M["large"]

    def keyPressEvent(self, event):
        if event.key() not in (Qt.Key_Left, Qt.Key_Right):
            super().keyPressEvent(event)
            return
        buttons = self.group().buttons()
        step = 1 if event.key() == Qt.Key_Right else -1
        index = buttons.index(self) + step
        while 0 <= index < len(buttons):
            target = buttons[index]
            if target.isEnabled():
                target.setFocus(Qt.TabFocusReason)
                if self.group().exclusive():
                    target.click()
                break
            index += step

    def paintEvent(self, event):
        g = _colors()
        inset = T.WORKBENCH_TRACK_INSET
        radius = T.WORKBENCH_SEGMENT_HEIGHT / 2
        pill = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            if self.isChecked():
                # 浅色选中块和底槽同色，用逐层变淡的阴影区分，不压缩实际点击范围。
                p.setBrush(QColor(M["shadow"]))
                for spread in range(inset, 0, -1):
                    p.setOpacity((inset + 1 - spread) / (inset * 4))
                    p.drawRoundedRect(pill.adjusted(-spread, -spread, spread, spread),
                                      radius + spread, radius + spread)
                p.setOpacity(1)
                p.setBrush(QColor(g["segmentActive"]))
                p.drawRoundedRect(pill, radius, radius)
            elif self.isEnabled():
                p.setOpacity(1 if self.isDown() else self._hover.currentValue())
                p.setBrush(QColor(g["segmentHover"]))
                p.drawRoundedRect(pill, radius, radius)
                p.setOpacity(1)
            if self.hasFocus() and self.window().testAttribute(Qt.WA_KeyboardFocusChange):
                p.setPen(QPen(QColor(g["workbenchFocus"]), T.HAIRLINE))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(pill, radius, radius)
            if not self.isEnabled():
                p.setOpacity(.48)
            self._draw_label(p, g["text" if self.isChecked() else "note"])


class AppSegmented(QWidget):
    """items 为 (文字, 唯一值) 序列。单选默认首项，多选默认全关。

    button(value) 可读写选中状态、设置禁用提示。activated 仅在用户触发时报告值和开关状态。
    """

    activated = Signal(object, bool)

    def __init__(self, items, parent=None, *, multiple=False, shortcuts=None, icons=None):
        super().__init__(parent)
        self.setFixedHeight(HEIGHT)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        group = QButtonGroup(self)
        group.setExclusive(not multiple)
        self._buttons = {}
        for text, value in items:
            if value in self._buttons:
                raise ValueError("分段值不能重复")
            button = _Segment(text, self, shortcut=(shortcuts or {}).get(value, ""),
                              icon=(icons or {}).get(value, ""))
            button.setCheckable(True)
            button.clicked.connect(lambda checked, key=value: self.activated.emit(key, checked))
            group.addButton(button)
            row.addWidget(button)
            self._buttons[value] = button
        if not self._buttons:
            raise ValueError("至少需要一个分段")
        if not multiple:
            group.buttons()[0].setChecked(True)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(_colors()["segmentTrack"]))
            p.drawRoundedRect(self.rect(), HEIGHT / 2, HEIGHT / 2)

    def button(self, value):
        return self._buttons[value]


class _Option(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, HEIGHT)

    def paint(self, painter, option, index):
        g = _colors()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(g["optionHighlight"]))
            painter.drawRoundedRect(option.rect, HEIGHT / 2, HEIGHT / 2)
        text_rect = option.rect.adjusted(M["medium"], 0, -M["medium"], 0)
        painter.setPen(QColor(g["text"]))
        painter.drawText(text_rect, Qt.AlignVCenter,
                         option.fontMetrics.elidedText(index.data(), Qt.ElideRight, text_rect.width()))
        painter.restore()


class _Popup(QWidget):
    def __init__(self, trigger):
        super().__init__(trigger, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.view = QListView(self)
        self.view.setObjectName("AppOptions")
        self.view.setFont(trigger.font())
        self.view.setMouseTracking(True)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setEditTriggers(QListView.NoEditTriggers)
        self.view.setItemDelegate(_Option(self.view))
        self.view.setModel(QStringListModel(self.view))
        self.view.clicked.connect(self._choose)
        self.view.installEventFilter(self)
        trigger.installEventFilter(self)

    def _choose(self, index):
        if not self.isVisible():
            return
        self.hide()
        trigger = self.parentWidget()
        trigger.set_current_value(trigger.values[index.row()])

    def hideEvent(self, event):
        self.view.selectionModel().clear()
        super().hideEvent(event)
        self.parentWidget().update()
        self.parentWidget().popup_closed.emit()

    def eventFilter(self, watched, event):
        if watched is self.parentWidget():
            # Qt.Popup 是独立窗口，切页、关窗或禁用触发器时不会自动跟随。
            if (event.type() == QEvent.Hide
                    or (event.type() == QEvent.EnabledChange and not watched.isEnabled())):
                self.hide()
            return False
        if event.type() == QEvent.KeyPress:
            if not self.isVisible():
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                self._choose(self.view.currentIndex())
                return True
            if event.key() == Qt.Key_Escape:
                self.hide()
                return True
        return False

    def mousePressEvent(self, event):
        if not self.view.geometry().contains(event.position().toPoint()):
            self.setAttribute(Qt.WA_NoMouseReplay)
            self.hide()

    def open_at(self, row):
        trigger = self.parentWidget()
        if not trigger.isVisible() or not trigger.isEnabled():
            return
        anchor = QRect(trigger.mapToGlobal(trigger.rect().topLeft()), trigger.size())
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        padding, shadow = M["tiny"], SHADOW_SPACE
        inset = padding + shadow
        below = area.bottom() - anchor.bottom()
        above = anchor.top() - area.top()
        full_height = len(trigger.values) * HEIGHT + 2 * inset
        room = min(max(below, above), area.height())
        rows = max(1, (room - 2 * inset) // HEIGHT)
        height = min(full_height, rows * HEIGHT + 2 * inset, area.height())
        # elidedText 按小数宽度判断，整数测量向下取整时最后几个字仍会变成省略号。
        fm = QFontMetricsF(self.view.font())
        longest = ceil(max(fm.horizontalAdvance(text) for text in self.view.model().stringList()))
        if height < full_height:
            longest += self.view.verticalScrollBar().sizeHint().width()
        width = min(area.width(), max(trigger.width(), longest + 2 * (M["medium"] + padding))
                    + 2 * shadow)
        x = min(max(area.left(), anchor.left() - shadow), area.right() + 1 - width)
        # 阴影留在弹窗内，面板与触发器间距和 QML 一致。
        y = (anchor.bottom() + 1 + padding - shadow if below >= height else
             anchor.top() - height - padding + shadow)
        y = min(max(area.top(), y), area.bottom() + 1 - height)
        self.setGeometry(x, y, width, height)
        self.view.setGeometry(self.rect().adjusted(inset, inset, -inset, -inset))
        index = self.view.model().index(row, 0)
        self.view.setCurrentIndex(index)
        self.show()
        self.parentWidget().update()
        self.view.setFocus(Qt.PopupFocusReason)
        self.view.scrollTo(index)

    def paintEvent(self, event):
        _draw_panel(self, "popup", "line")


def _draw_panel(widget, fill, edge, *, inset=SHADOW_SPACE):
    g = _colors()
    shadow, radius = M["small"], M["cardRadius"]
    margin = inset or T.HAIRLINE / 2
    panel = QRectF(widget.rect()).adjusted(margin, margin, -margin, -margin)
    with QPainter(widget) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(M["shadow"]))
        for i in range(shadow if inset else 0):
            p.setOpacity((shadow - i) / (shadow * 4))
            p.drawRoundedRect(panel.adjusted(-i, -i, i, i).translated(0, M["tiny"]),
                              radius + i, radius + i)
        p.setOpacity(1)
        p.setPen(QPen(QColor(g[edge]), T.HAIRLINE))
        p.setBrush(QColor(g[fill]))
        p.drawRoundedRect(panel, radius, radius)


class AppDropdown(_Pill):
    """set_items 接收 (显示文字, 唯一值) 序列。重新装载不发 value_changed。"""

    value_changed = Signal(object)
    popup_closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._popup = _Popup(self)
        self.set_items([])
        self.clicked.connect(self._open)

    @property
    def current_value(self):
        return self.values[self._row] if self.values else None

    def set_items(self, items, *, current=None):
        items = tuple(items)
        values = tuple(value for _, value in items)
        row = 0 if current is None else values.index(current)
        self._popup.hide()
        self.values = values
        self._row = row
        self._popup.view.model().setStringList([label for label, _ in items])
        self.setText(items[row][0] if items else "")
        self.updateGeometry()

    def set_current_value(self, value):
        if value != self.current_value:
            self._row = self.values.index(value)
            self.setText(self._popup.view.model().index(self._row, 0).data())
            self.value_changed.emit(value)

    def _open(self):
        if self.values:
            self._popup.open_at(self._row)

    def keyPressEvent(self, event):
        if self.values and event.key() in (Qt.Key_Down, Qt.Key_Up):
            row = self._row + (1 if event.key() == Qt.Key_Down else -1)
            self._popup.open_at(max(0, min(len(self.values) - 1, row)))
        else:
            super().keyPressEvent(event)

    def sizeHint(self):
        label = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(max(M["comboMin"], label + M["large"] + HEIGHT + M["tiny"]), HEIGHT)

    def paintEvent(self, event):
        g = _colors()
        size = M["iconSize"]
        with QPainter(self) as p:
            base = g["selected"] if self._popup.isVisible() else g["pill"]
            self._background(p, base, g["selected"])
            p.setPen(QColor(g["text"]))
            area = self.rect().adjusted(M["large"], 0, -HEIGHT - M["tiny"], 0)
            p.drawText(area, Qt.AlignCenter, self.fontMetrics().elidedText(
                self.text(), Qt.ElideRight, area.width()))
            paint_svg(p, "chevron-down", g["text"],
                      QRectF(self.width() - M["medium"] - size, (HEIGHT - size) / 2, size, size))
