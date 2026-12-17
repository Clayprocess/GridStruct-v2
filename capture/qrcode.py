"""框选停稳后在本机识别二维码，只有用户点击才交给浏览器。"""

from html import escape

from shiboken6 import isValid
from PySide6.QtCore import QEvent, QObject, QRunnable, QThreadPool, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from styles import tokens as T
from ui import AppButton, floating_window_type


def decode_qr(image: QImage) -> str:
    # RapidOCR 已带 OpenCV，首次导入也留在后台线程。
    import cv2
    import numpy as np

    if image.isNull():
        return ""
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    pixels = np.ndarray((gray.height(), gray.width()), np.uint8, gray.constBits(),
                        strides=(gray.bytesPerLine(), 1))
    if pixels.min() == pixels.max():
        return ""
    detector = cv2.QRCodeDetector()

    try:
        for candidate in _candidates(cv2, pixels):
            text, _, _ = detector.detectAndDecode(candidate)
            if text.strip():
                return text
    except (cv2.error, UnicodeDecodeError):
        # 损坏的码和无法解为文字的二进制载荷不提供操作。
        return ""
    return ""


def _candidates(cv2, source):
    yield source
    # 原图保留高分屏上的小码，只限制整屏和长截图的重试成本。
    size = max(source.shape)
    if size > 2048:
        scale = 2048 / size
        source = cv2.resize(source, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    def padded(data):
        margin = max(8, min(data.shape) // 8)
        return cv2.copyMakeBorder(data, margin, margin, margin, margin,
                                  cv2.BORDER_CONSTANT, value=255)

    yield padded(source)
    if size < 160:
        factor = min(6, 320 // size)
        source = cv2.resize(source, None, fx=factor, fy=factor, interpolation=cv2.INTER_NEAREST)
    _, binary = cv2.threshold(source, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    yield padded(binary)
    yield padded(cv2.bitwise_not(binary))


def web_url(text: str) -> QUrl | None:
    if not text.lower().startswith(("https://", "http://")) or not text.isprintable():
        return None
    url = QUrl(text, QUrl.StrictMode)
    if url.isValid() and url.host() and not url.userInfo():
        return url
    return None


class _Result(QObject):
    ready = Signal(int, str)


def scan_qr(image, callback, revision=0):
    scan = _QRScan(revision, image)
    scan.result.ready.connect(callback)
    QThreadPool.globalInstance().start(scan)


class _QRScan(QRunnable):
    def __init__(self, revision, image):
        super().__init__()
        self.result = _Result()
        self.revision = revision
        self.image = image

    def run(self):
        text = decode_qr(self.image)
        # 应用退出时 Qt 可能先于后台解码销毁信号源。
        if isValid(self.result):
            self.result.ready.emit(self.revision, text)


class QRActions(QWidget):
    finished = Signal()

    def __init__(self, panel, selection, text):
        super().__init__(panel, floating_window_type() | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self._selection = selection
        self._text = text
        self._url = web_url(text)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_1)
        copy = AppButton("复制二维码")
        copy.clicked.connect(self._copy)
        layout.addWidget(copy)
        if self._url:
            link = AppButton("打开链接")
            link.clicked.connect(self._open)
            layout.addWidget(link)
        # Qt 会自动识别富文本，不能把码里的标签当作图片等资源加载。
        for button in self.findChildren(AppButton):
            button.setToolTip(f"<qt>{escape(text)}</qt>")
        self.resize(self.sizeHint())
        self._place()
        panel.installEventFilter(self)

    def _copy(self):
        QApplication.clipboard().setText(self._text)
        self.finished.emit()

    def _open(self):
        self.finished.emit()
        QDesktopServices.openUrl(self._url)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Move:
            self._place()
        return False

    def _place(self):
        bar = self.parentWidget().geometry()
        # QWidget.screen() 在离屏平台会让短命的浮窗接管共享的 QScreen。
        screen = QApplication.screenAt(bar.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        above = bar.top() - self.height()
        below = bar.bottom() + 1
        y = below if bar.center().y() >= self._selection.center().y() else above
        if y < area.top() or y + self.height() > area.bottom() + 1:
            y = below if y == above else above
        x = min(bar.right() - T.SPACE_2, area.right()) - self.width() + 1
        self.move(max(area.left(), x), y)
