"""录制边界与浮动控制条。"""
from PySide6.QtCore import QEvent, Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget, QHBoxLayout, QLabel, QPushButton

from styles import tokens as T
from ui import floating_window_type, subscribe_theme, tinted_icon
from .capture import exclude

M = T.GEMINI_METRICS


def clock_text(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes:02}:{seconds:02}"


class Boundary(QWidget):
    def __init__(self, rect):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setGeometry(rect.adjusted(-2, -2, 2, 2))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), 2))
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
        self.pause = Pill(self, "暂停", "暂停 (Space)")
        self.stop = Pill(self, "停止", "停止 (Enter)", "stop", primary=True)
        self.start = Pill(self, "立即开始", "立即开始 (Enter)", "record", primary=True)
        self.cancel = Pill(self, "", "取消 (Esc)", "x")
        for widget in (self.clock, self.start, self.pause, self.stop, self.cancel):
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
