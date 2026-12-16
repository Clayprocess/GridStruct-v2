"""录制边界与浮动控制条。"""
from PySide6.QtCore import QEvent, Qt, QRect, QRectF, QSettings, QSize, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget, QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton

from capture import ScreenManager
from settings import get_settings
from styles import tokens as T
from ui import floating_window_type, show_toast, subscribe_theme, tinted_icon
from .capture import exclude, screen_pixels

M = T.GEMINI_METRICS


def clock_text(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes:02}:{seconds:02}"


class Boundary(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)

    def place(self, rect):
        screen = ScreenManager.instance().screen_at(rect.center())
        self.setGeometry(rect if rect == screen.geometry() else rect.adjusted(-2, -2, 2, 2))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(QPen(QColor(T.LIGHT["destructive"]), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))


class Pill(QPushButton):
    def __init__(self, parent, text, tip, icon="", *, primary=False):
        super().__init__(text, parent)
        self.setProperty("class", "primary" if primary else "secondary")
        self.setToolTip(tip)
        self.setAccessibleName(text or tip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.ensurePolished()
        self.setFixedHeight(M["control"])
        width = 2 * M["buttonPadding"] + self.fontMetrics().horizontalAdvance(text)
        if icon:
            # 布局单独放图文，避开不同平台原生按钮的图文间距。
            self.setText("")
            row = QHBoxLayout(self)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(M["iconGap"])
            row.setAlignment(Qt.AlignCenter)
            self.symbol = QLabel()
            self.symbol.setFixedSize(M["iconSize"], M["iconSize"])
            row.addWidget(self.symbol)
            if text:
                label = QLabel(text)
                label.setFont(self.font())
                label.setObjectName("RecordPrimary" if primary else "RecordLabel")
                row.addWidget(label)
            width += M["iconSize"] + M["iconGap"]
            self.icon_name = icon
            subscribe_theme(self._theme)
        self.setFixedWidth(width if text else M["control"])

    def _theme(self, mode):
        ink = M["white"] if self.property("class") == "primary" else T.GEMINI[mode]["text"]
        icon = tinted_icon(self.icon_name, ink)
        self.symbol.setPixmap(icon.pixmap(self.symbol.size(), self.devicePixelRatioF()))


class Card(QWidget):
    def __init__(self, title):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self.setWindowTitle(title)
        self.setObjectName("RecordCard")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        subscribe_theme(self._theme)

    def _theme(self, mode):
        self.mode = mode
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            pad, radius = T.SPACE_1, M["cardRadius"]
            rect = QRectF(self.rect()).adjusted(pad, pad, -pad, -pad)
            layers = T.FLOAT_PANEL_SHADOW_ALPHAS[self.mode]
            for spread, alpha in enumerate(reversed(layers), 1):
                painter.setBrush(QColor(*T.CAPTURE_BACKGROUND, alpha))
                painter.drawRoundedRect(rect.adjusted(-spread, -spread, spread, spread),
                                        radius + spread, radius + spread)
            painter.setBrush(QColor(T.GEMINI[self.mode]["popup"]))
            painter.drawRoundedRect(rect, radius, radius)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.windowHandle().startSystemMove()


def screen_choices():
    manager = ScreenManager.instance()
    # Qt 将主屏排在 screens() 首位。
    for index, screen in enumerate(manager.screens, 1):
        label = "录制全屏" if len(manager.screens) == 1 else f"屏幕 {index}"
        if index == 1 and len(manager.screens) > 1:
            label += "（主屏）"
        size = screen_pixels(manager, screen).size()
        yield label, f"{size.width()} × {size.height()}", screen.geometry()


class ScreenPicker(Card):
    selected = Signal(QRect)

    def __init__(self):
        super().__init__("选择录制屏幕")
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(T.SPACE_3, T.SPACE_3, T.SPACE_3, T.SPACE_3)
        row.setSpacing(T.SPACE_2)
        for label, tip, rect in screen_choices():
            button = Pill(self, label, tip)
            button.clicked.connect(lambda checked=False, area=rect: self.selected.emit(area))
            row.addWidget(button)
        self.adjustSize()
        manager = ScreenManager.instance()
        screen = manager.screen_at(manager.cursor_position()).availableGeometry()
        self.move(screen.center().x() - self.width() // 2, screen.top() + M["margin"])
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton
                and isinstance(watched, QWidget) and watched.window() is not self):
            self.hide()
        return False

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)


class CursorButton(QToolButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setProperty("class", "ghost")
        self.setFixedSize(M["control"], M["control"])
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCheckable(True)
        self.settings = get_settings()
        self.setIconSize(QSize(M["iconSize"], M["iconSize"]))
        self.setChecked(self.settings.value("record/capture_cursor", True, type=bool))
        self._tip(self.isChecked())
        self.toggled.connect(self._save)
        subscribe_theme(self._theme)

    def _theme(self, mode):
        self.setIcon(tinted_icon("mouse-pointer-2", T.GEMINI[mode]["text"]))

    def _tip(self, enabled):
        text = "录制鼠标光标：" + ("开" if enabled else "关")
        self.setToolTip(text)
        self.setAccessibleName(text)

    def _save(self, enabled):
        self._tip(enabled)
        self.settings.setValue("record/capture_cursor", enabled)
        self.settings.sync()
        if self.settings.status() != QSettings.NoError:
            show_toast("本次光标设置已生效，但未能保存")


class RecordBar(Card):
    dismissed = Signal()

    def __init__(self):
        super().__init__("录制区域")
        row = QHBoxLayout(self)
        row.setContentsMargins(M["inset"], T.SPACE_3, T.SPACE_3, T.SPACE_3)
        row.setSpacing(T.SPACE_2)
        self.clock = QLabel("3")
        self.clock.setObjectName("RecordClock")
        self.clock.setAlignment(Qt.AlignCenter)
        self.clock.setMinimumWidth(M["control"] * 2)
        self.cursor_button = CursorButton(self)
        self.fullscreen = Pill(self, "全屏", "录制全屏")
        self.screen_menu = QMenu(self)
        self.screen_menu.setToolTipsVisible(True)
        self.pause = Pill(self, "暂停", "暂停 (Space)")
        self.stop = Pill(self, "停止", "停止 (Enter)", "stop", primary=True)
        self.start = Pill(self, "立即开始", "立即开始 (Enter)", "record", primary=True)
        self.cancel = Pill(self, "", "取消 (Esc)", "x")
        for widget in (self.clock, self.cursor_button, self.fullscreen, self.start,
                       self.pause, self.stop, self.cancel):
            row.addWidget(widget)
        self.pause.hide()
        self.stop.hide()
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, watched, event):
        # Qt 的提示和展开动画各有独立 HWND，不继承控制条的录屏排除属性。
        if event.type() == QEvent.Show and isinstance(watched, QWidget) and watched.windowType() == Qt.ToolTip:
            try:
                exclude(watched)
            except OSError:
                watched.hide()
        return False

    def place(self, region, screen):
        self.adjustSize()
        gap = T.SPACE_2
        x = min(region.right() - self.width() + 1, screen.right() - self.width() + 1)
        y = region.bottom() + gap
        if y + self.height() > screen.bottom():
            y = region.top() - gap - self.height()
            if y < screen.top():
                y = screen.bottom() - gap - self.height()
        self.move(max(screen.left(), x), y)

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.dismissed.emit()
