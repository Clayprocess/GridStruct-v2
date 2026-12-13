"""全局短提示：截图会话结束后已没有窗口可承载反馈，复制、保存的结果由它告知。"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QWidget
from styles import tokens as T


def show_toast(text, action=None):
    """action 为 (按钮文字, 回调)：带按钮的提示要能点击，停留也更久。"""
    flags = Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowStaysOnTopHint
    toast = QWidget(None, flags | Qt.Tool)
    # 顶层窗口透明，圆角底色交给子控件 QFrame#Toast 的 QSS 画：顶层自己的 QSS 底色在透明窗口上不绘制。
    toast.setAttribute(Qt.WA_TranslucentBackground)
    toast.setAttribute(Qt.WA_ShowWithoutActivating)
    toast.setAttribute(Qt.WA_DeleteOnClose)
    outer = QHBoxLayout(toast)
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
    if action is not None:
        label, callback = action
        button = QPushButton(label)
        button.setObjectName("ToastAction")
        button.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        button.setFocusPolicy(Qt.NoFocus)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(callback)
        button.clicked.connect(toast.close)
        layout.addWidget(button)
    # 放在鼠标所在屏幕底部居中：不挡住刚操作的位置，也不会落到别的屏幕上。
    area = (QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
    toast.ensurePolished()
    margins = layout.contentsMargins()
    width = area.width() - 2 * T.SPACE_4 - margins.left() - margins.right() - 2 * body.frameWidth()
    if action is not None:
        width -= button.sizeHint().width() + layout.spacing()
    height = message.sizeHint().height()
    if message.sizeHint().width() > width:
        message.setWordWrap(True)
        height = message.heightForWidth(width)
        message.setFixedSize(width, height)
    limit = area.height() - 2 * T.SPACE_4 - margins.top() - margins.bottom() - 2 * body.frameWidth()
    if height > limit:
        # 极长的导出异常页码只滚动正文，右侧操作按钮始终留在屏内。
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
        toast.setWindowFlags(flags | Qt.ToolTip | Qt.WindowTransparentForInput)
    toast.resize(toast.sizeHint())
    toast.move(area.center().x() - toast.width() // 2, max(area.top(), area.bottom() - toast.height() - 48))
    toast.show()
    # 无父窗口，闭包持有提示直到超时；点击提前销毁时，Qt 按上下文取消回调。
    QTimer.singleShot(T.TOAST_MS if action is None else T.TOAST_ACTION_MS, toast, lambda: toast.close())
    return toast
