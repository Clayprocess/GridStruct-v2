import pytest
from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QEnterEvent, QFont, QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListView, QScrollBar, QStackedWidget, QWidget

from styles import apply_theme, tokens as T
from ui import AppButton, AppDropdown, FramelessChrome


@pytest.fixture(params=["light", "dark"])
def window(qapp, request):
    previous = qapp.property("theme_preference") or "system"
    apply_theme(qapp, request.param)
    host = QWidget()
    host.resize(420, 260)
    host.show()
    yield host, T.GEMINI[request.param]
    host.close()
    host.deleteLater()
    apply_theme(qapp, previous)


def test_button(window, qapp):
    host, colors = window
    shortcut = ["Ctrl+C"]
    for kind in ("primary", "secondary", "icon"):
        button = AppButton("复制", host, kind=kind, icon="copy", shortcut=lambda: shortcut[0])
        button.move(96, 96)
        button.resize(button.sizeHint())
        button.show()
        assert button.height() == button.minimumHeight() == button.maximumHeight() == 32
        assert button.font().weight() == QFont.Medium and button.font().pixelSize() == 13
        if kind == "icon":
            assert button.minimumSize() == button.maximumSize() == QSize(32, 32)
        else:
            assert button.width() == button.fontMetrics().horizontalAdvance("复制") + 28 + 16 + 6
            shot = button.grab().toImage()
            assert shot.pixelColor(10, 16) == QColor(colors["copy" if kind == "primary" else "pill"])
        assert button.toolTip() == "复制 (Ctrl+C)"
        shortcut[0] = "F8"
        pos = button.rect().center()
        qapp.sendEvent(button, QHelpEvent(QEvent.ToolTip, pos, button.mapToGlobal(pos)))
        assert button.toolTip() == "复制 (F8)"
        shortcut[0] = "Ctrl+C"
        button.hide()
    with pytest.raises(ValueError):
        AppButton("错误", kind="outline")
    for key in ("copy", "copyHover"):
        channels = QColor(colors[key]).getRgbF()[:3]
        brightness = sum(weight * ((c + 0.055) / 1.055) ** 2.4
                         for weight, c in zip((0.2126, 0.7152, 0.0722), channels))
        assert 1.05 / (brightness + 0.05) >= 4.5


def test_button_without_motion(window, qapp, monkeypatch):
    host, colors = window
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    button = AppButton("复制", host, kind="primary")
    button.move(96, 96)
    button.show()

    def color():
        image = button.grab().toImage()
        return image.pixelColor(QPoint(10, 16) * image.devicePixelRatio())

    assert color() == QColor(colors["copy"])
    pos = button.rect().center()
    qapp.sendEvent(button, QEnterEvent(pos, button.mapTo(host, pos), button.mapToGlobal(pos)))
    assert color() == QColor(colors["copyHover"])
    qapp.sendEvent(button, QEvent(QEvent.Leave))
    assert color() == QColor(colors["copy"])


@pytest.mark.parametrize("direction", [Qt.Vertical, Qt.Horizontal])
def test_scrollbar(window, direction):
    host, colors = window
    bar = QScrollBar(direction, host)
    bar.setRange(0, 100)
    bar.setValue(50)
    bar.show()
    vertical = direction == Qt.Vertical
    assert (bar.sizeHint().width() if vertical else bar.sizeHint().height()) == 6
    bar.resize(QSize(6, 180) if vertical else QSize(180, 6))
    # 连同父背景采样，防止 Qt 默认的两段点状轨道从透明底透出来。
    bar.move(8, 8)
    surface = host.grab().toImage()
    for y in (*range(18), *range(162, 180)):
        for x in range(6):
            point = QPoint(x, y) if vertical else QPoint(y, x)
            pixel = (bar.pos() + point) * surface.devicePixelRatio()
            assert surface.pixelColor(pixel) == surface.pixelColor(0, 0)
    image = bar.grab().toImage()
    assert image.pixelColor(image.rect().center()) == QColor(colors["scrollThumb"])
    QTest.keyClick(bar, Qt.Key_Down)
    assert bar.value() == 51


def test_dropdown(window, qapp):
    host, colors = window
    dropdown = AppDropdown(host)
    dropdown.set_items([("自动", 0), ("分段", 1), ("原文", 2)])
    dropdown.resize(dropdown.sizeHint())
    dropdown.show()
    assert dropdown.current_value == 0 and dropdown.height() == 32
    changes = []
    dropdown.value_changed.connect(changes.append)
    QTest.mouseClick(dropdown, Qt.LeftButton)
    popup = qapp.activePopupWidget()
    view = popup.findChild(QListView)
    assert view.currentIndex().row() == 0
    shot = popup.grab().toImage()
    assert shot.pixelColor(0, 0).alpha() == 0
    assert shot.pixelColor(shot.rect().center()) == QColor(colors["popup"])
    item = view.visualRect(view.currentIndex())
    sample = view.viewport().mapTo(popup, QPoint(item.right() - 10, item.center().y()))
    assert shot.pixelColor(sample * shot.devicePixelRatio()) == QColor(colors["optionHighlight"])
    QTest.keyClick(view, Qt.Key_Down)
    assert view.currentIndex().row() == 1
    QTest.keyClick(view, Qt.Key_Escape)
    assert not popup.isVisible() and dropdown.current_value == 0 and changes == []
    QTest.keyClick(dropdown, Qt.Key_Down)
    assert popup.isVisible() and view.currentIndex().row() == 1
    QTest.keyClick(view, Qt.Key_Enter)
    assert not popup.isVisible() and changes == [1] and dropdown.text() == "分段"
    dropdown.click()
    QTest.keyClick(view, Qt.Key_Up)
    assert view.currentIndex().row() == 0
    row = view.visualRect(view.model().index(2, 0))
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=row.center())
    assert changes == [1, 2] and dropdown.current_value == 2
    dropdown.click()
    QTest.mouseClick(popup, Qt.LeftButton, pos=-popup.rect().center())
    assert not popup.isVisible() and changes == [1, 2]
    dropdown.set_items([])
    dropdown.click()
    assert dropdown.current_value is None and not popup.isVisible()


@pytest.mark.parametrize("action", ["hide", "switch", "close", "disable"])
def test_dropdown_cancel_on_interruption(window, qapp, action):
    host, _ = window
    stack = QStackedWidget(host)
    stack.resize(host.size())
    page = QWidget()
    stack.addWidget(page)
    stack.addWidget(QWidget())
    dropdown = AppDropdown(page)
    dropdown.set_items([("自动", 1), ("分段", 2)])
    changes = []
    dropdown.value_changed.connect(changes.append)
    stack.show()
    qapp.processEvents()
    QTest.mouseClick(dropdown, Qt.LeftButton)
    qapp.processEvents()
    popup = qapp.activePopupWidget()
    view = popup.findChild(QListView)
    QTest.keyClick(qapp.focusWindow(), Qt.Key_Down)
    assert view.currentIndex().row() == 1 and changes == []

    if action == "hide":
        dropdown.hide()
    elif action == "switch":
        stack.setCurrentIndex(1)
    elif action == "close":
        host.close()
    else:
        dropdown.setEnabled(False)
    qapp.processEvents()
    assert not popup.isVisible() and qapp.activePopupWidget() is None
    assert not view.currentIndex().isValid()
    if qapp.focusWindow() is not None:
        QTest.keyClick(qapp.focusWindow(), Qt.Key_Return)
    # 弹层收起前已经排队的按键仍可能送到旧列表。
    QTest.keyClick(view, Qt.Key_Enter)
    QTest.keyClick(dropdown, Qt.Key_Down)
    assert changes == [] and dropdown.current_value == 1
    assert not popup.isVisible() and qapp.activePopupWidget() is None

    host.show()
    stack.setCurrentIndex(0)
    dropdown.setEnabled(True)
    dropdown.show()
    qapp.processEvents()
    QTest.mouseClick(dropdown, Qt.LeftButton)
    qapp.processEvents()
    assert qapp.activePopupWidget() is popup and view.currentIndex().row() == 0
    QTest.keyClick(qapp.focusWindow(), Qt.Key_Down)
    QTest.keyClick(qapp.focusWindow(), Qt.Key_Return)
    assert changes == [2] and dropdown.current_value == 2


def test_dropdown_bounds(window, qapp):
    host, _ = window
    area = host.screen().availableGeometry()
    host.move(area.bottomRight() - host.rect().bottomRight())
    dropdown = AppDropdown(host)
    dropdown.move(host.width() - 110, host.height() - 40)
    dropdown.resize(110, 32)
    dropdown.set_items([("很长的选项" * 50, i) for i in range(80)], current=79)
    dropdown.show()
    dropdown.click()
    popup = qapp.activePopupWidget()
    assert area.contains(popup.frameGeometry())
    QTest.keyClick(popup.focusWidget(), Qt.Key_Up)
    QTest.keyClick(popup.focusWidget(), Qt.Key_Return)
    assert dropdown.current_value == 78


def test_chrome(window, qapp):
    host, colors = window
    chrome = FramelessChrome(host)
    host.show()
    qapp.processEvents()
    assert host.windowFlags() & Qt.FramelessWindowHint
    shot = host.grab().toImage()
    assert shot.pixelColor(0, shot.height() // 2) == QColor(colors["edge"])
    start = QPoint(60, 18)
    assert host.childAt(start) is chrome
    before = host.pos()
    delta = QPoint(30, 20)
    QTest.mousePress(chrome, Qt.LeftButton, pos=start)
    QTest.mouseMove(chrome, start + delta)
    QTest.mouseRelease(chrome, Qt.LeftButton, pos=start)
    assert host.pos() == before + delta
    corner = chrome.rect().bottomRight()
    size = host.size()
    QTest.mousePress(chrome, Qt.LeftButton, pos=corner)
    QTest.mouseMove(chrome, corner + delta)
    QTest.mouseRelease(chrome, Qt.LeftButton, pos=corner + delta)
    assert host.size() == size + QSize(30, 20)
    QTest.mouseDClick(chrome, Qt.LeftButton, pos=start)
    assert host.isMaximized()
    controls = {b.text(): b for b in chrome.findChildren(AppButton)}
    assert set(controls) == {"最小化", "还原", "关闭"}
    QTest.mouseClick(controls["还原"], Qt.LeftButton)
    assert not host.isMaximized()
    assert controls["还原"].text() == "最大化"
    QTest.mouseClick(controls["最小化"], Qt.LeftButton)
    assert host.isMinimized()
    host.showNormal()
    QTest.mouseClick(controls["关闭"], Qt.LeftButton)
    assert not host.isVisible()


def test_chrome_over_qml(window, qapp):
    from qml import GeminiView

    host, _ = window
    view = GeminiView("components/GeminiPillButton.qml", host)
    view.setGeometry(host.rect())
    view.show()
    chrome = FramelessChrome(host, drag_left=120)
    host.show()
    qapp.processEvents()
    assert host.childAt(QPoint(30, 18)) is view
    assert host.childAt(QPoint(150, 18)) is chrome
    assert host.childAt(host.rect().center()) is view
    assert isinstance(host.childAt(QPoint(host.width() - 24, 24)), AppButton)


def test_replace_open_dropdown(window, qapp):
    host, _ = window
    dropdown = AppDropdown(host)
    dropdown.set_items([("自动", 0), ("分段", 1)], current=1)
    dropdown.show()
    dropdown.click()
    popup = qapp.activePopupWidget()
    dropdown.set_items([("新选项", 2)])
    assert not popup.isVisible() and dropdown.current_value == 2
    with pytest.raises(ValueError):
        dropdown.set_items([("无效", 3)], current=4)
    assert dropdown.text() == "新选项" and dropdown.current_value == 2


def test_chrome_resize_limits(window, qapp):
    host, _ = window
    host.setMinimumSize(380, 240)
    host.setMaximumSize(440, 280)
    chrome = FramelessChrome(host)
    host.show()
    qapp.processEvents()
    initial = host.geometry()
    corner = QPoint(1, 1)
    QTest.mousePress(chrome, Qt.LeftButton, pos=corner)
    QTest.mouseMove(chrome, QPoint(-80, -80))
    QTest.mouseRelease(chrome, Qt.LeftButton, pos=corner)
    assert host.size() == host.maximumSize()
    assert host.geometry().bottomRight() == initial.bottomRight()
    QTest.mousePress(chrome, Qt.LeftButton, pos=corner)
    QTest.mouseMove(chrome, QPoint(100, 100))
    QTest.mouseRelease(chrome, Qt.LeftButton, pos=corner)
    assert host.size() == host.minimumSize()
    assert host.geometry().bottomRight() == initial.bottomRight()


def test_caption_hover(window, qapp):
    host, colors = window
    chrome = FramelessChrome(host)
    host.show()
    buttons = chrome.findChildren(AppButton)
    for button in buttons:
        pos = button.rect().center()
        qapp.sendEvent(button, QEnterEvent(pos, button.mapTo(host, pos), button.mapToGlobal(pos)))
    QTest.qWait(T.MOTION_BASE + 60)
    for button in buttons:
        image = button.grab().toImage()
        role = "closeHover" if button.text() == "关闭" else "hover"
        assert image.pixelColor(round(5 * image.devicePixelRatio()), image.height() // 2) == QColor(colors[role])
