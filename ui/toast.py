"""共用轻提示，默认在当前屏幕底部居中，贴图等有锚点的提示避让原图。"""

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QWidget
from styles import tokens as T


def _available_area(point):
    # PySide6 会把 QWidget.screen() 返回的包装对象归给窗口，关闭贴图会连带使截图缓存的 QScreen 失效。
    return (QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()).availableGeometry()


def anchor_geometry(anchor):
    """按可见内容选屏，屏缝中的中心点无法用 screenAt 定位。"""
    window = anchor.window()
    provider = getattr(window, "anchor_geometry", None)
    if provider is not None:
        return provider()
    rect = anchor.contentsRect().translated(window.geometry().topLeft() + anchor.mapTo(window, QPoint()))

    def rank(area):
        visible = rect.intersected(area)
        dx = max(area.left() - rect.right(), rect.left() - area.right(), 0)
        dy = max(area.top() - rect.bottom(), rect.top() - area.bottom(), 0)
        return visible.width() * visible.height(), -(dx * dx + dy * dy)

    area = max((screen.availableGeometry() for screen in QGuiApplication.screens()), key=rank)
    visible = rect.intersected(area)
    return (visible if not visible.isEmpty() else rect), area


def centered_position(rect, area, size):
    target = QRect(QPoint(), size)
    target.moveCenter(rect.center())
    return QPoint(max(area.left(), min(target.left(), area.right() + 1 - size.width())),
                  max(area.top(), min(target.top(), area.bottom() + 1 - size.height())))


_floating_toasts: set = set()


class AppToast(QWidget):
    def __init__(self, text, action=None, *, anchor=None):
        flags = (Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                 | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        super().__init__(anchor, flags | Qt.Tool)
        # 顶层窗口透明，圆角底色交给子控件 QFrame#Toast 的 QSS 画：顶层自己的 QSS 底色在透明窗口上不绘制。
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._action = action
        self._scrollable = False
        self._persistent = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QFrame()
        body.setObjectName("Toast")
        outer.addWidget(body)
        layout = QHBoxLayout(body)
        layout.setContentsMargins(T.SPACE_4, T.SPACE_2, T.SPACE_2 if action else T.SPACE_4, T.SPACE_2)
        layout.setSpacing(T.SPACE_2)
        message = QLabel(text)
        message.setTextFormat(Qt.PlainText)
        layout.addWidget(message)
        self._body = body
        self._layout = layout
        self._message = message
        self._action_button = None
        if action is not None:
            label, callback = action
            button = QPushButton(label)
            button.setObjectName("ToastAction")
            button.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(callback)
            button.clicked.connect(self.close)
            layout.addWidget(button)
            self._action_button = button
        area = anchor_geometry(anchor)[1] if anchor else _available_area(QCursor.pos())
        self.ensurePolished()
        width, height, limit = self._fit_message(text, area)
        if height > limit:
            # 极长的导出异常页码只滚动正文，右侧操作按钮始终留在屏内。
            self._scrollable = True
            scroll = QScrollArea(body)
            scroll.setFixedSize(width, limit)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
            message.setWordWrap(True)
            message.setFixedWidth(width - scroll.verticalScrollBar().sizeHint().width())
            message.setFixedHeight(message.heightForWidth(message.width()))
            scroll.setWidget(message)
            message.setAutoFillBackground(False)
            layout.insertWidget(0, scroll)
        elif action is None:
            # Windows 上 ToolTip 点击即收起，只让不需要操作或滚动的短提示穿透鼠标。
            self.setWindowFlags(flags | Qt.ToolTip | Qt.WindowTransparentForInput)
        self.resize(self.sizeHint())
        if anchor is None:
            self.move(area.center().x() - self.width() // 2,
                      max(area.top(), area.bottom() - self.height() - T.TOAST_BOTTOM))
        else:
            anchor.installEventFilter(self)

    def _fit_message(self, text, area):
        margins = self._layout.contentsMargins()
        width = area.width() - 2 * T.SPACE_4 - margins.left() - margins.right() - 2 * self._body.frameWidth()
        if self._action_button is not None:
            width -= self._action_button.sizeHint().width() + self._layout.spacing()
        message = self._message
        message.setWordWrap(False)
        message.setMinimumSize(0, 0)
        message.setMaximumSize(16777215, 16777215)
        message.setText(text)
        hint = message.sizeHint()
        height = hint.height()
        if hint.width() > width:
            message.setWordWrap(True)
            height = message.heightForWidth(width)
            message.setFixedSize(width, height)
        limit = area.height() - 2 * T.SPACE_4 - margins.top() - margins.bottom() - 2 * self._body.frameWidth()
        return width, height, limit

    def _try_reuse(self, text, duration):
        if (not duration or self._persistent or self._action is not None
                or self._scrollable or not self.isVisible()):
            return False
        area = anchor_geometry(self.parentWidget())[1]
        _, height, limit = self._fit_message(text, area)
        if height > limit:
            return False
        self._layout.invalidate()
        self.layout().invalidate()
        self._layout.activate()
        self.layout().activate()
        return True

    def _restart_timer(self, duration):
        if duration:
            self._timer.start(duration)
        else:
            self._timer.stop()

    def display(self):
        anchor = self.parentWidget()
        if anchor is None:
            self.show()
            return
        # 贴图可能只有几十像素，提示仍要完整可读，不能挡住需要核对的图像。
        rect, area = anchor_geometry(anchor)
        size = self.sizeHint()
        x, y = centered_position(rect, area, size).toTuple()
        gap = T.SPACE_2
        for pos in (QPoint(x, rect.bottom() + 1 + gap), QPoint(x, rect.top() - size.height() - gap),
                    QPoint(rect.right() + 1 + gap, y), QPoint(rect.left() - size.width() - gap, y)):
            if area.contains(QRect(pos, size)):
                self.setGeometry(QRect(pos, size))
                self.setVisible(anchor.isVisible())
                return
        self.hide()

    def event(self, event):
        result = super().event(event)
        # 提示也是顶层窗口，系统可能在锚点归位后才回送上一屏的位置和大小。
        if (event.type() in (QEvent.Move, QEvent.Resize) and event.spontaneous()
                and self.isVisible() and self.parentWidget()):
            self.display()
        return result

    def closeEvent(self, event):
        self._timer.stop()
        _floating_toasts.discard(self)
        # Qt 延迟销毁窗口。在此期间移动锚点，不应让已替换的提示再次出现。
        if anchor := self.parentWidget():
            anchor.removeEventFilter(self)
        super().closeEvent(event)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show,
                            QEvent.ScreenChangeInternal, QEvent.DevicePixelRatioChange):
            self.display()
        elif event.type() == QEvent.Hide:
            self.hide()
        return False


def show_toast(text, action=None, *, anchor=None, duration=None):
    """action 为 (按钮文字, 回调)。同一锚点刷新短提示，持续任务可传 duration=0 并在结束时关闭。"""
    if duration is None:
        duration = T.TOAST_MS if action is None else T.TOAST_ACTION_MS
    if anchor is not None:
        existing = anchor.findChildren(AppToast, options=Qt.FindDirectChildrenOnly)
        visible = [toast for toast in existing if toast.isVisible()]
        if action is None and duration and len(visible) == 1 and visible[0]._try_reuse(text, duration):
            toast = visible[0]
            toast.display()
            toast._restart_timer(duration)
            return toast
        for previous in existing:
            previous.close()
    toast = AppToast(text, action, anchor=anchor)
    toast._persistent = not duration
    if anchor is None:
        _floating_toasts.add(toast)
    toast.display()
    toast._restart_timer(duration)
    return toast
