"""合成像素走真实框选、后台解码和剪贴板，不启动外部浏览器。"""

import cv2
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame, ScreenManager, ScreenshotFlow
from capture.qrcode import decode_qr, web_url
from tools.check_capture_overlay import Detector
from ui import AppButton


def qr_image(text):
    code = cv2.QRCodeEncoder_create().encode(text)
    pixels = cv2.resize(code, None, fx=7, fy=7, interpolation=cv2.INTER_NEAREST)
    return QImage(pixels.data, *pixels.shape, pixels.strides[0], QImage.Format_Grayscale8).copy()


@pytest.mark.parametrize("text", ["https://example.org/?a=1&b=2", "你好，离线识别", "   "])
def test_decode(text):
    assert decode_qr(qr_image(text)) == text.strip()


@pytest.mark.parametrize("text", [
    "file:///C:/run.exe", "javascript:alert(1)", "C:\\run.exe", "https:example.org",
    "https://", "https://example.org\nfile:///run", "https://example.org@evil.org",
])
def test_unsafe_link(text):
    assert web_url(text) is None


@pytest.fixture
def selection(qapp, monkeypatch):
    screen = qapp.primaryScreen()
    image = QPixmap(780, 500)
    image.fill(Qt.white)
    source = ScreenFrame(screen, image.rect(), image, image.rect().topLeft())
    monkeypatch.setattr(ScreenManager.instance(), "_records", {screen: (image.rect(), image.rect(), 1)})
    monkeypatch.setattr("capture.overlay.RegionDetector", Detector)
    monkeypatch.setattr("capture.flow.capture_virtual_desktop", lambda: DesktopCapture([source]))
    flow = ScreenshotFlow(qapp)

    def select(text):
        with QPainter(source.pixmap) as painter:
            painter.drawImage(30, 30, qr_image(text))
        flow.start()
        flow._win._set_selection(QRect(10, 10, 300, 300))
        size = flow._panel.size()
        for _ in range(150):
            QTest.qWait(20)
            if flow._qr_actions:
                break
        assert flow._qr_actions.isVisible()
        assert flow._panel.size() == size
        return flow

    yield select
    flow.cancel()
    flow.deleteLater()
    QTest.qWait(1)
    assert screen.geometry().isValid()


def test_copy(selection, qapp):
    text = "file:///tmp/<img src='x'>"
    flow = selection(text)
    copy, = flow._qr_actions.findChildren(AppButton)
    assert "&lt;img" in copy.toolTip()
    QTest.mouseClick(copy, Qt.LeftButton)
    assert qapp.clipboard().text() == text
    assert flow.idle


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_click_to_open(selection, monkeypatch, scheme):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    text = f"{scheme}://example.org/test"
    flow = selection(text)
    assert not opened
    copy, link = flow._qr_actions.findChildren(AppButton)
    QTest.mouseClick(link, Qt.LeftButton)
    assert [url.toString() for url in opened] == [text]
    assert flow.idle


def test_blank_and_stale_result(selection):
    flow = selection("纯文本")
    revision = flow._qr_revision
    blank = QRect(390, 10, 300, 300)
    assert decode_qr(flow._win.capture.crop(blank).toImage()) == ""
    flow._win._set_selection(blank)
    flow._show_qr(revision, "过期")
    assert flow._qr_actions is None
    QTest.qWait(300)
    assert flow._qr_actions is None
