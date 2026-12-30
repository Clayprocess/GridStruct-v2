# 对话框基类（AGENTS.md 约定）。统一样式由 styles/theme.py 的全局 QSS 提供，
# 这里不写任何样式。

import ctypes
from ctypes import wintypes
import errno
from html import escape
import sys

from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox, QPlainTextEdit
from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor, QGuiApplication
from styles import tokens as T
from .chrome import FramelessChrome, native_corners
from .motion import animation
from .primitives import AppButton
from .toast import anchor_geometry, centered_position


class BaseDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("GridStruct-V2")
        # 截图遮罩和贴图始终置顶，提示必须在它们上方才能完成当前操作。
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self._fade = animation(self, b"windowOpacity", T.MOTION_BASE)

    def inherit_topmost(self, caller):
        # 调用者可能是卡片内的子控件，只有所在顶层窗口的标志决定层级。
        on = caller is not None and bool(caller.window().windowFlags() & Qt.WindowStaysOnTopHint)
        if on != bool(self.windowFlags() & Qt.WindowStaysOnTopHint):
            set_topmost(self, on)

    def nativeEvent(self, kind, message):
        if native_corners() and self.windowFlags() & Qt.FramelessWindowHint:
            msg = wintypes.MSG.from_address(int(message))
            # WM_NCCALCSIZE：保留 WS_THICKFRAME 的系统能力，不让非客户区挤出白边。
            # 最大化时系统已将缩放框扩到工作区之外，让系统自行扣除这部分。
            if msg.message == 0x0083 and not ctypes.windll.user32.IsZoomed(wintypes.HWND(msg.hWnd)):
                return True, 0
        return super().nativeEvent(kind, message)

    def _install_chrome(self, *, rounded=False):
        # QDialog 默认附带系统标题和菜单标志。只保留对话框身份与置顶，让内容铺到最上沿。
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self._chrome = FramelessChrome(self, rounded=rounded)
        for button in self._chrome.findChildren(AppButton):
            button.setFocusPolicy(Qt.NoFocus)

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


class _DialogButton(QPushButton):
    """QDialog 只识别 QPushButton 的默认键，外观和鼠标交互交给 AppButton。"""

    def __init__(self, text, kind):
        super().__init__(text)
        self.face = AppButton(text, self, kind=kind)
        self.face.setFocusPolicy(Qt.NoFocus)
        self.face.setFocusProxy(self)
        self.face.clicked.connect(self.click)
        self.setFixedHeight(T.GEMINI_METRICS["control"])

    def resizeEvent(self, event):
        self.face.setGeometry(self.rect())

    def paintEvent(self, event):
        # 避免原生默认按钮的底色和文字与胶囊重复绘制。
        pass


class MessageDialog(BaseDialog):
    Alternate = 2

    def __init__(self, parent, title, text, *, confirm_text="确定",
                 cancel_text=None, checkbox_text=None, destructive=False, alternate_text=None,
                 links=(), on_link=None, center_on_parent=False):
        super().__init__(parent)
        self.setObjectName("MessageDialog")
        self.setWindowTitle(title)
        if center_on_parent:
            rect, area = anchor_geometry(parent)
        else:
            center = parent.mapToGlobal(parent.rect().center()) if parent else QCursor.pos()
            area = (QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()).availableGeometry()
        # 先预留圆角阴影，正文测宽和布局自动计算的窗口最小宽度才会使用同一块内框。
        self._install_chrome(rounded=True)
        available = area.marginsRemoved(self.contentsMargins()).width() - 2 * T.SPACE_4
        layout = QVBoxLayout(self)
        margin = T.GEMINI_METRICS["margin"]
        layout.setContentsMargins(margin, 0, margin, margin)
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
        heading.setWordWrap(True)
        heading.setMinimumHeight(T.GEMINI_METRICS["control"] + 2 * T.GEMINI_METRICS["small"])
        header = QHBoxLayout()
        header.addWidget(heading)
        header.addSpacing(3 * T.GEMINI_METRICS["control"])
        layout.insertLayout(0, header)
        self.checkbox = QCheckBox(checkbox_text, self) if checkbox_text else None
        if self.checkbox is not None:
            layout.addWidget(self.checkbox)
        if links and on_link is not None:
            link_label = QLabel(self)
            link_label.setObjectName("FailedPagesLink")
            link_label.setTextFormat(Qt.RichText)
            link_label.setWordWrap(True)
            link_label.setOpenExternalLinks(False)
            link_label.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
            anchors = "、".join(
                f'<a href="{index}">{escape(label)}</a>' for index, (label, _value) in enumerate(links)
            )
            link_label.setText(f"定位页面：{anchors}")

            def follow(href):
                target = links[int(href)][1]
                self.reject()
                on_link(target)

            link_label.linkActivated.connect(follow)
            layout.addWidget(link_label)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.setSpacing(T.SPACE_2)
        # 三个操作并排时，Qt 在高缩放的小屏上会截掉区分选项的文字。
        if alternate_text:
            actions.setDirection(QHBoxLayout.BottomToTop)
        else:
            actions.addStretch()
        if destructive and not cancel_text:
            cancel_text = "取消"
        if cancel_text:
            cancel = _DialogButton(cancel_text, "secondary")
            cancel.clicked.connect(self.reject)
            actions.addWidget(cancel)
        if alternate_text:
            alternate = _DialogButton(alternate_text, "secondary")
            alternate.clicked.connect(lambda: self.done(self.Alternate))
            actions.addWidget(alternate)
        if destructive:
            # 危险操作保留红色警示，不能呈现为蓝色推荐按钮。
            confirm = QPushButton(confirm_text)
            confirm.setProperty("class", "destructive")
            confirm.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        else:
            confirm = _DialogButton(confirm_text, "primary")
        confirm.clicked.connect(self.accept)
        actions.addWidget(confirm)
        layout.addLayout(actions)
        # 按钮加入对话框后再指定焦点，否则勾选项或详情框会先拿到焦点。
        default = cancel if cancel_text else confirm
        default.setToolTip(default.text() + (" (Enter / Esc)" if cancel_text else " (Enter)"))
        default.setDefault(True)
        default.setFocus()
        if center_on_parent:
            self.adjustSize()
            self.move(centered_position(rect, area, self.size()))

    # 标题之外的对话框留白也允许拖动，沿用相同的系统移动与离屏回退。
    def mousePressEvent(self, event):
        self._chrome.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self._chrome.mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._chrome.mouseReleaseEvent(event)


def save_error_hint(error):
    if error.errno == errno.ENOSPC or getattr(error, "winerror", None) in (39, 112):
        return "磁盘空间不足，请清理空间或更换保存位置。"
    return "请关闭已打开的文件，检查文件夹权限或更换保存位置。"


def show_message(parent, title, text, *, blocking=True, links=(), on_link=None):
    dialog = MessageDialog(parent, title, text, links=links, on_link=on_link)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    if blocking:
        return dialog.exec()
    # QML 发起的保存失败要立即反馈，但不能在点击栈中启动嵌套事件循环。
    dialog.open()


def ask_confirmation(parent, title, text, *, confirm_text="确定", cancel_text="取消", destructive=False,
                     links=(), on_link=None):
    dialog = MessageDialog(parent, title, text, confirm_text=confirm_text, cancel_text=cancel_text,
                           destructive=destructive, links=links, on_link=on_link)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    return dialog.exec() == QDialog.Accepted


def standard_window(dialog):
    """识别窗口当普通窗口用：能最小化、最大化，任务栏有自己的图标（实测决定）。

    任务栏图标只给没有所有者的窗口，调用方要传 parent=None 并自己持有引用。
    """
    from PySide6.QtWidgets import QApplication
    dialog.setWindowFlags(Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint
                          | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
    # 让 Qt 给这个 HWND 设置大小图标，Windows 任务栏缩略图可直接取到。
    dialog.setWindowIcon(QApplication.windowIcon())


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
        if window.testAttribute(Qt.WA_TranslucentBackground):
            # Qt 重设分层窗口标志后，Windows 需要重新收到带 alpha 的像素才能命中内容区。
            window.update()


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
