"""合成像素走真实框选、后台解码和剪贴板，不启动外部浏览器。"""

from threading import Event

import cv2
import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame, ScreenManager, ScreenshotFlow
from capture.qrcode import decode_qr, web_url
from pin import PinWindow
from styles import apply_theme, tokens as T
from tools.check_capture_overlay import Detector
from ui import AppButton


def qr_image(text, scale=7, tight=False):
    code = cv2.QRCodeEncoder_create().encode(text)
    if tight:
        code = code[2:-2, 2:-2]
    pixels = cv2.resize(code, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    return QImage(pixels.data, *pixels.shape, pixels.strides[0], QImage.Format_Grayscale8).copy()


@pytest.mark.parametrize("text", ["https://example.org/?a=1&b=2", "你好，离线识别", "   "])
def test_decode(text):
    assert decode_qr(qr_image(text))[0] == text.strip()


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

    def select(text, image=None, *, wait=True):
        with QPainter(source.pixmap) as painter:
            painter.drawImage(30, 30, image if image is not None else qr_image(text))
        flow.start()
        rect = image.rect().translated(30, 30) if image is not None else QRect(10, 10, 300, 300)
        flow._win._set_selection(rect)
        if not wait:
            return flow
        size = flow._panel.size()
        for _ in range(150):
            QTest.qWait(20)
            if flow._qr_actions:
                break
        assert flow._qr_actions.isVisible()
        assert flow._panel.size() == size
        row = flow._panel._button_row
        assert row.width() <= 622 and row.height() == 44
        assert not flow._qr_actions.geometry().intersects(flow._panel.geometry())
        return flow

    yield select
    flow.cancel()
    flow.deleteLater()
    QTest.qWait(1)
    assert screen.geometry().isValid()


@pytest.mark.parametrize("text", ["纯文本", "file:///tmp/<img src='x'>", "javascript:alert(1)", "cmd://run"])
def test_copy(selection, qapp, monkeypatch, text):
    opened, notices = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    monkeypatch.setattr("capture.qrcode.show_toast", lambda message, **kw: notices.append(message))
    flow = selection(text)
    copy, = flow._qr_actions.findChildren(AppButton)
    if "<img" in text:
        assert "&lt;img" in copy.toolTip()
    QTest.mouseClick(copy, Qt.LeftButton)
    assert qapp.clipboard().text() == text
    assert flow.idle and not opened and notices == ["已复制二维码内容"]


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_click_to_open(selection, monkeypatch, scheme):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    text = f"{scheme}://example.org/test"
    flow = selection(text)
    assert not opened
    link, = flow._qr_actions.findChildren(AppButton)
    QTest.mouseClick(link, Qt.LeftButton)
    assert [url.toString() for url in opened] == [text]
    assert flow.idle


def test_blank_and_stale_result(selection):
    flow = selection("纯文本")
    revision = flow._qr_revision
    blank = QRect(390, 10, 300, 300)
    assert decode_qr(flow._win.capture.crop(blank).toImage()) == ("", QRect())
    flow._win._set_selection(blank)
    flow._show_qr(revision, "过期", QRect())
    assert flow._qr_actions is None
    QTest.qWait(300)
    assert flow._qr_actions is None


@pytest.mark.parametrize("scale,inverted", [(7, False), (1, False), (7, True)])
def test_tight_selection(selection, scale, inverted):
    text = "https://example.org"
    image = qr_image(text, scale, tight=True)
    if inverted:
        image.invertPixels()
    flow = selection(text, image)
    assert flow._qr_actions._text == text
    _, bounds = decode_qr(image)
    assert abs(bounds.width() - image.width()) <= 2
    assert bounds.topLeft().manhattanLength() <= 2
    assert flow._qr_actions.y() > flow._panel.geometry().bottom()


@pytest.mark.parametrize("text", ["", "cmd://run", "javascript:alert(1)", "file:///tmp/a",
                                  "https://example.org", "http://example.org"])
def test_pin_menu(qapp, monkeypatch, text):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    image = qr_image(text or "blank", tight=True)
    if not text:
        image.fill(Qt.white)
    pin = PinWindow(QPixmap.fromImage(image))
    try:
        pin.show()
        pin._rotate(90)
        pin.zoom(1.2)
        assert QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        menu = pin._build_menu()
        actions = {a.text(): a for a in menu.actions() if "二维码" in a.text()}
        assert not opened
        assert ("复制二维码内容" in actions) == bool(text)
        assert bool(pin._qr_actions) == bool(text)
        if text:
            preview, = pin._qr_actions.findChildren(AppButton)
            if text.startswith(("https://", "http://")):
                assert "点击打开 · 右键复制" in preview.toolTip()
                preview.customContextMenuRequested.emit(QPoint())
                assert not opened and qapp.clipboard().text() == text
            else:
                assert "点击复制" in preview.toolTip()
            QTest.mouseClick(preview, Qt.LeftButton)
            assert pin.isVisible()
            if text.startswith(("https://", "http://")):
                assert [url.toString() for url in opened] == [text]
                opened.clear()
            else:
                assert not opened and qapp.clipboard().text() == text
        if text:
            actions["复制二维码内容"].trigger()
            assert qapp.clipboard().text() == text
        if text.startswith(("https://", "http://")):
            actions["打开二维码链接"].trigger()
            assert [url.toString() for url in opened] == [text]
        else:
            assert "打开二维码链接" not in actions
    finally:
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.mark.parametrize("capture", [True, False])
def test_close_during_decode(selection, qapp, monkeypatch, capture):
    started, resume = Event(), Event()

    def delayed(image):
        started.set()
        resume.wait(3)
        return "late", QRect()

    monkeypatch.setattr("capture.qrcode.decode_qr", delayed)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    try:
        if capture:
            flow = selection("late", wait=False)
            QTest.qWait(150)
            flow.cancel()
        else:
            pin = PinWindow(QPixmap.fromImage(qr_image("late")))
            pin._allow_close = True
            pin.close()
        assert started.wait(1)
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    finally:
        resume.set()
        assert QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()


def test_result_deleted_before_emit(qapp):
    from capture.qrcode import _QRScan

    scan = _QRScan(1, qr_image("late"))
    scan.result.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    scan.run()


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_preview_position(selection, qapp, mode):
    apply_theme(qapp, mode)
    flow = selection("hello")
    bar = flow._qr_actions
    # 码左上为 30 + 2 个模块的静区，正文 21 个模块，每模块 7 像素。
    assert abs(bar.geometry().center().x() - (44 + 73)) <= 2
    assert abs(bar.y() - (44 + 147 + T.SPACE_1)) <= 2
    assert flow._panel._button_row.size().toTuple() == (622, 44)
    flow._panel.move(bar.pos())
    assert not bar.geometry().intersects(flow._panel.geometry())


def test_pin_preview_tracks_view(qapp, monkeypatch):
    from shiboken6 import isValid

    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    image = QPixmap(600, 420)
    image.fill(Qt.white)
    text = "long preview <img> & more\n" + "w" * 40
    with QPainter(image) as painter:
        painter.drawImage(60, 30, qr_image(text, 5, tight=True))
    image.setDevicePixelRatio(1.5)
    pin = PinWindow(image)
    pin.move_content_to(QPoint(120, 180))
    pin.show()
    try:
        assert QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        bar = pin._qr_actions
        button, = bar.findChildren(AppButton)
        assert "…" in button.text() and "\n" not in button.text()
        assert "&lt;img&gt;" in button.toolTip() and "&amp;" in button.toolTip()
        start = bar.pos()
        pin.move_content_to(pin.content_position() + QPoint(30, 15))
        assert bar.pos() == start + QPoint(30, 15)
        pin.zoom(1.2)
        pin._rotate(90)
        # 顺时针旋转后下边对应原图的右边。
        origin = pin.content_position()
        side = qr_image(text, 5, tight=True).width()
        assert abs(bar.y() - origin.y() - (60 + side) * 1.2 / pin.devicePixelRatioF() - T.SPACE_1) <= 2
        pin._toggle_thumbnail()
        assert not bar.isVisible() and pin._qr_actions is None
        pin._toggle_thumbnail()
        bar = pin._qr_actions
        assert bar.isVisible()
    finally:
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not isValid(bar)


def test_long_link_width(selection, qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    text = "https://example.org/".ljust(150, "w")
    image = qr_image(text, 5)
    flow = selection(text, image)
    pin = PinWindow(QPixmap.fromImage(image))
    pin.show()
    try:
        assert QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        for bar in (flow._qr_actions, pin._qr_actions):
            button, = bar.findChildren(AppButton)
            assert bar.width() <= 280
            assert "…" in button.text() and text in button.toolTip()
    finally:
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.mark.parametrize("late", [False, True])
def test_pin_qr_after_rotated_ocr(qapp, monkeypatch, late):
    from unittest.mock import Mock

    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    image = QPixmap(600, 420)
    image.fill(Qt.white)
    with QPainter(image) as painter:
        painter.drawImage(60, 30, qr_image("hello", 5, tight=True))
    image.setDevicePixelRatio(1.5)
    pin = PinWindow(image)
    pin.move_content_to(QPoint(120, 180))
    pin.show()
    try:
        pin._rotate(90)
        if not late:
            assert QThreadPool.globalInstance().waitForDone(3000)
            qapp.processEvents()
        pin._ocr_controller = Mock(running=False)
        pin._ocr_controller.start.side_effect = lambda _: pin._show_text_layer(None)
        menu = pin._build_menu()
        next(a for a in menu.actions() if a.text() == "文字识别").trigger()
        assert pin._rotation == 0
        assert QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        origin = pin.content_position()
        bar = pin._qr_actions.geometry()
        assert abs(bar.center().x() - origin.x() - (420 - 30 - 52.5) / pin.devicePixelRatioF()) <= 2
        assert abs(bar.y() - origin.y() - (60 + 105) / pin.devicePixelRatioF() - T.SPACE_1) <= 2
    finally:
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_pin_qr_flips_above_work_edge(qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    source = QPixmap(160, 100)
    source.fill(Qt.white)
    pin = PinWindow(source)
    area = qapp.primaryScreen().availableGeometry()
    pin.move_content_to(QPoint(180, area.bottom() - 99))
    pin.show()
    try:
        pin._set_qr_text(0, "bottom", QRect(40, 60, 80, 40))
        bar = pin._qr_actions.geometry()
        assert area.contains(bar)
        assert bar.bottom() + 1 + T.SPACE_1 == area.bottom() - 39
    finally:
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
