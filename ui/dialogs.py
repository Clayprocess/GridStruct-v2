# 对话框基类（AGENTS.md 约定）。统一样式由 styles/theme.py 的全局 QSS 提供，
# 这里不写任何样式。

import errno
import sys

from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox, QPlainTextEdit
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter
from styles import tokens as T
from .motion import animation


class BaseDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("GridStruct-V2")
        # 截图遮罩和贴图始终置顶，提示必须在它们上方才能完成当前操作。
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self._fade = animation(self, b"windowOpacity", T.MOTION_BASE)

    def showEvent(self, event):
        super().showEvent(event)
        # 从最小化还原也会收到（系统发的）显示事件，那时不再淡入，否则像闪了一下。
        if event.spontaneous():
            return
        self._fade.stop()
        if not self._fade.duration():
            self.setWindowOpacity(1)
            return
        self.setWindowOpacity(0)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()


class MessageDialog(BaseDialog):
    def __init__(self, parent, title, text, *, confirm_text="确定",
                 cancel_text=None, checkbox_text=None, destructive=False):
        super().__init__(parent)
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._drag_offset = None
        self.setObjectName("MessageDialog")
        self.setWindowTitle(title)
        center = parent.mapToGlobal(parent.rect().center()) if parent else QCursor.pos()
        area = (QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()).availableGeometry()
        available = area.width() - 2 * T.SPACE_4
        layout = QVBoxLayout(self)
        margin = T.GEMINI_METRICS["margin"]
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(T.SPACE_4)
        width = min(480, available - 2 * margin)
        message = QLabel(text, self)
        message.setTextFormat(Qt.PlainText)
        message.setWordWrap(True)
        message.ensurePolished()
        metrics = message.fontMetrics()
        # Qt 自动定宽会限制到屏宽的 2/3。用实际分配给标签的宽度量行高，避免首尾行被裁。
        label_width = min(width, max(360 - 2 * margin, message.sizeHint().width()))
        height = message.heightForWidth(label_width)
        if height > min(metrics.lineSpacing() * 6, area.height() // 2) or message.minimumSizeHint().width() > width:
            message.setParent(None)
            # 多文件错误与无空格的长路径允许逐字折行、滚动和复制，操作始终留在底部。
            details = QPlainTextEdit(self)
            details.setAccessibleName(title)
            details.setReadOnly(True)
            details.setTabChangesFocus(True)
            details.setPlainText(text)
            details.ensurePolished()
            margins = details.contentsMargins()
            # QPlainTextEdit 的文档高度以行计，用普通文档按相同折行规则测算像素高度。
            measure = details.document().clone()
            measure.setTextWidth(width - margins.left() - margins.right() - details.verticalScrollBar().sizeHint().width())
            limit = metrics.lineSpacing() * 10 + 2 * measure.documentMargin()
            limit = min(limit, area.height() // 2)
            height = int(min(measure.size().height(), limit))
            details.setFixedSize(width, height + margins.top() + margins.bottom() + T.SPACE_1)
            layout.addWidget(details)
        else:
            message.setFixedSize(label_width, height)
            layout.addWidget(message)
        heading = QLabel(title, self)
        heading.setTextFormat(Qt.PlainText)
        heading.setProperty("class", "title")
        heading.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.insertWidget(0, heading)
        self.setMinimumWidth(layout.minimumSize().width())
        self.checkbox = QCheckBox(checkbox_text, self) if checkbox_text else None
        if self.checkbox is not None:
            layout.addWidget(self.checkbox)
        actions = QHBoxLayout()
        actions.setSpacing(T.SPACE_2)
        actions.addStretch()
        if destructive and not cancel_text:
            cancel_text = "取消"
        if cancel_text:
            cancel = QPushButton(cancel_text)
            cancel.setProperty("class", "outline")
            cancel.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
            cancel.clicked.connect(self.reject)
            actions.addWidget(cancel)
        confirm = QPushButton(confirm_text)
        confirm.setProperty("class", "destructive" if destructive else "primary")
        confirm.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        confirm.clicked.connect(self.accept)
        actions.addWidget(confirm)
        layout.addLayout(actions)
        # 按钮加入对话框后再指定焦点，否则勾选项或详情框会先拿到焦点。
        default = cancel if cancel_text else confirm
        default.setToolTip(default.text() + (" (Enter / Esc)" if cancel_text else " (Enter)"))
        default.setDefault(True)
        default.setFocus()

    def paintEvent(self, event):
        mode = QGuiApplication.instance().property("theme_mode") or "light"
        colors = T.GEMINI[mode]
        radius = T.GEMINI_METRICS["cardRadius"]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QColor(colors["edge"]))
            painter.setBrush(QColor(colors["canvas"]))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), radius, radius)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = None
        super().mouseReleaseEvent(event)


def save_error_hint(error):
    if error.errno == errno.ENOSPC or getattr(error, "winerror", None) in (39, 112):
        return "磁盘空间不足，请清理空间或更换保存位置。"
    return "请关闭已打开的文件，检查文件夹权限或更换保存位置。"


def show_message(parent, title, text, *, blocking=True):
    dialog = MessageDialog(parent, title, text)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    if blocking:
        return dialog.exec()
    # QML 发起的保存失败要立即反馈，但不能在点击栈中启动嵌套事件循环。
    dialog.open()


def ask_confirmation(parent, title, text, *, confirm_text="确定", cancel_text="取消", destructive=False):
    dialog = MessageDialog(parent, title, text, confirm_text=confirm_text, cancel_text=cancel_text,
                           destructive=destructive)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    return dialog.exec() == QDialog.Accepted


def standard_window(dialog):
    """识别窗口当普通窗口用：能最小化、最大化，任务栏有自己的图标（实测决定）。

    任务栏图标只给没有所有者的窗口，调用方要传 parent=None 并自己持有引用。
    """
    from PySide6.QtWidgets import QApplication
    from .icons import app_icon
    dialog.setWindowFlags(Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint
                          | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
    # 让 Qt 给这个 HWND 设置大小图标，Windows 任务栏缩略图可直接取到。
    dialog.setWindowIcon(app_icon(QApplication.instance().property("theme_mode") or "light"))


def set_topmost(window, on):
    """切换置顶而不重建原生窗口。

    setWindowFlag 会销毁重建原生窗口：窗口先隐藏再显示、淡入重放，看着闪一下。
    这里只改 QWindow 的标志（Windows 上 Qt 用 SetWindowPos 切换 TOPMOST），控件记录同步改，不重建。
    """
    flags = window.windowFlags()
    if on:
        flags |= Qt.WindowStaysOnTopHint
    else:
        # PySide6 6.12 的枚举取反会丢失工作台自定义标题栏和关闭按钮的高位标志。
        flags = Qt.WindowType(int(flags) & ~int(Qt.WindowStaysOnTopHint))
    handle = window.windowHandle()
    if handle is None:
        window.setWindowFlags(flags)
        return
    window.overrideWindowFlags(flags)
    handle.setFlags(flags)
    if sys.platform == "win32":
        # 个别 Qt 版本去掉置顶时不发 HWND_NOTOPMOST，直接告诉系统一次。
        import ctypes
        topmost, not_topmost = -1, -2
        no_size_move_activate = 0x0001 | 0x0002 | 0x0010
        ctypes.windll.user32.SetWindowPos(int(window.winId()), topmost if on else not_topmost,
                                          0, 0, 0, 0, no_size_move_activate)


def topmost_button(dialog, key):
    """识别窗口右上角的图钉：是否置顶由用户选，默认不置顶，记住上次选择（实测决定）。

    截图会话打开识别窗口后就结束，窗口不必再为压过截图遮罩而强制置顶。
    """
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QToolButton
    from settings import get_settings
    from .icons import tinted_icon
    settings = get_settings()
    t = T.THEMES[QApplication.instance().property("theme_mode") or "light"]
    button = QToolButton()
    button.setCheckable(True)
    button.setToolTip("窗口置顶")
    button.setAccessibleName("窗口置顶")
    icon = tinted_icon("pin", t["muted_foreground"], T.ICON_SIZE, QIcon(), QIcon.Normal, QIcon.Off)
    button.setIcon(tinted_icon("pin", t["foreground"], T.ICON_SIZE, icon, QIcon.Normal, QIcon.On))
    on = settings.value(key, False, type=bool)
    button.setChecked(on)
    dialog.setWindowFlag(Qt.WindowStaysOnTopHint, on)

    def toggle(value):
        settings.setValue(key, value)
        set_topmost(dialog, value)

    button.toggled.connect(toggle)
    return button
