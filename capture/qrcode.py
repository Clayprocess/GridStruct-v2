"""框选停稳后在本机识别二维码，只有用户点击才交给浏览器。"""

from html import escape

from shiboken6 import isValid
from PySide6.QtCore import QEvent, QObject, QRect, QRunnable, QThreadPool, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from styles import tokens as T
from ui import AppButton, floating_window_type, show_toast


def decode_qr(image: QImage) -> tuple[str, QRect]:
    # RapidOCR 已带 OpenCV，首次导入也留在后台线程。
    import cv2
    import numpy as np

    if image.isNull():
        return "", QRect()
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    pixels = np.ndarray((gray.height(), gray.width()), np.uint8, gray.constBits(),
                        strides=(gray.bytesPerLine(), 1))
    if pixels.min() == pixels.max():
        return "", QRect()
    detector = cv2.QRCodeDetector()

    try:
        for candidate, margin, shape in _candidates(cv2, pixels):
            text, points, _ = detector.detectAndDecode(candidate)
            if text.strip():
                if points is None:
                    return text, QRect()
                # 先去掉补白，再按实际采样尺寸还原原图像素，避免缩放取整造成偏移。
                x, y, w, h = cv2.boundingRect(points)
                sx, sy = gray.width() / shape[1], gray.height() / shape[0]
                return text, QRect(round((x - margin) * sx), round((y - margin) * sy),
                                   round(w * sx), round(h * sy)).intersected(image.rect())
    except (cv2.error, UnicodeDecodeError):
        # 损坏的码和无法解为文字的二进制载荷不提供操作。
        return "", QRect()
    return "", QRect()


def _candidates(cv2, source):
    yield source, 0, source.shape
    # 原图保留高分屏上的小码，只限制整屏和长截图的重试成本。
    size = max(source.shape)
    if size > 2048:
        scale = 2048 / size
        source = cv2.resize(source, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    def padded(data):
        margin = max(8, min(data.shape) // 8)
        bordered = cv2.copyMakeBorder(data, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=255)
        return bordered, margin, data.shape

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
    ready = Signal(int, str, QRect)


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
        text, bounds = decode_qr(self.image)
        # 应用退出时 Qt 可能先于后台解码销毁信号源。
        if isValid(self.result):
            self.result.ready.emit(self.revision, text, bounds)


class QRActions(QWidget):
    finished = Signal()

    def __init__(self, owner, text, *, avoid_panel=False):
        flags = floating_window_type() | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
        super().__init__(owner, flags | (owner.windowFlags() & Qt.WindowStaysOnTopHint))
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self._text = text
        self._url = web_url(text)
        self._avoid_panel = avoid_panel
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        button = AppButton("", icon="open-wb" if self._url else "mode-text")
        preview = " ".join(text.split())
        text_width = T.QR_PREVIEW_MAX_WIDTH - button.sizeHint().width()
        button.setText(button.fontMetrics().elidedText(preview, Qt.ElideRight, text_width))
        button.setCursor(Qt.PointingHandCursor)
        # Qt 会自动识别富文本，不能把码里的标签当作图片等资源加载。
        tip = escape(text).replace("\n", "<br>")
        button.setToolTip(f"<qt>{tip}</qt>")
        button.clicked.connect(self._activate)
        layout.addWidget(button)
        self.setFixedSize(self.sizeHint())
        if avoid_panel:
            owner.installEventFilter(self)

    def _activate(self):
        if self._url:
            self.finished.emit()
            QDesktopServices.openUrl(self._url)
        else:
            QApplication.clipboard().setText(self._text)
            self.finished.emit()
            show_toast("已复制二维码内容", duration=T.PIN_HUD_MS)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize) and self.isVisible():
            self.place(self._anchor)
        return False

    def place(self, anchor):
        self._anchor = anchor
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        bar = self.parentWidget().geometry() if self._avoid_panel else QRect()
        x = min(anchor.center().x() - self.width() // 2, area.right() + 1 - self.width())
        x = max(area.left(), x)
        gap = T.SPACE_1
        positions = [anchor.bottom() + 1 + gap]
        if self._avoid_panel and bar.bottom() >= anchor.bottom():
            positions.append(bar.bottom() + 1 + gap)
        positions.append(anchor.top() - gap - self.height())
        if self._avoid_panel:
            positions.extend([bar.top() - gap - self.height(), bar.bottom() + 1 + gap])
        # 选区或贴图占满屏幕时，最后再向工作区内侧收拢。
        positions.extend([area.bottom() + 1 - self.height(), area.top()])
        for y in positions:
            rect = QRect(x, y, self.width(), self.height())
            if area.contains(rect) and not bar.intersects(rect):
                self.move(rect.topLeft())
                return
