import pytest
from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QEnterEvent, QFont, QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QListView, QPlainTextEdit, QPushButton, QScrollBar, QStackedWidget, QWidget

from styles import apply_theme, tokens as T
from ui import AppButton, AppDropdown, AppSegmented, AppToast, FramelessChrome, MessageDialog, show_toast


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
    for kind in ("primary", "secondary", "outline", "icon"):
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
            background = {"primary": "copy", "secondary": "pill", "outline": "hover"}[kind]
            assert shot.pixelColor(10, 16) == QColor(colors[background])
        assert button.toolTip() == "复制 (Ctrl+C)"
        shortcut[0] = "F8"
        pos = button.rect().center()
        qapp.sendEvent(button, QHelpEvent(QEvent.ToolTip, pos, button.mapToGlobal(pos)))
        assert button.toolTip() == "复制 (F8)"
        shortcut[0] = "Ctrl+C"
        button.hide()
    with pytest.raises(ValueError):
        AppButton("错误", kind="unknown")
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
    idle = dropdown.grab().toImage()
    assert idle.pixelColor(idle.width() // 2, 0) == QColor(colors["pill"])
    assert dropdown.current_value == 0 and dropdown.height() == 32
    changes = []
    dropdown.value_changed.connect(changes.append)
    QTest.mouseClick(dropdown, Qt.LeftButton)
    popup = qapp.activePopupWidget()
    view = popup.findChild(QListView)
    assert view.currentIndex().row() == 0
    opened = dropdown.grab().toImage()
    assert opened.pixelColor(opened.width() // 2, 0) == QColor(colors["selected"])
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


def test_segmented_single(window, qapp):
    host, _ = window
    shortcut = ["Ctrl+Tab"]
    bar = AppSegmented([("文字", "text"), ("表格", "table")], host,
                       shortcuts={"text": lambda: shortcut[0]}, icons={"table": "table"})
    bar.move(64, 64)
    bar.show()
    qapp.processEvents()
    text, table = bar.button("text"), bar.button("table")
    assert text.isChecked() and not table.isChecked()
    assert text.toolTip() == "文字 (Ctrl+Tab)"
    shortcut[0] = "F8"
    pos = text.rect().center()
    qapp.sendEvent(text, QHelpEvent(QEvent.ToolTip, pos, text.mapToGlobal(pos)))
    assert text.toolTip() == "文字 (F8)"
    events = []
    bar.activated.connect(lambda *args: events.append(args))
    QTest.keyClick(text, Qt.Key_Right)
    assert table.hasFocus() and table.isChecked() and not text.isChecked()
    assert events == [("table", True)]
    QTest.mouseClick(table, Qt.LeftButton)
    assert table.isChecked()
    text.setChecked(True)
    table.setDisabled(True)
    QTest.keyClick(text, Qt.Key_Right)
    QTest.mouseClick(table, Qt.LeftButton)
    assert text.isChecked() and not table.isChecked()
    assert events == [("table", True), ("table", True)]


def test_segmented_surface(window, qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    host, colors = window
    bar = AppSegmented([("文字", "text"), ("表格", "table")], host)
    bar.move(64, 64)
    bar.show()
    qapp.processEvents()
    text, table = bar.button("text"), bar.button("table")

    def pixel(x, y=16):
        shot = bar.grab().toImage()
        return shot.pixelColor(QPoint(x, y) * shot.devicePixelRatio())

    assert text.geometry().right() + 1 == table.x()
    assert bar.height() == 32
    track = QColor(colors["segmentTrack"])
    assert pixel(9) == QColor(colors["segmentActive"])
    assert pixel(text.width() // 2, 1) != QColor(colors["segmentActive"])
    assert pixel(text.width() - 3, 3) == track
    assert all(pixel(table.x(), y) == track for y in (4, 12, 16, 24))
    assert pixel(table.x() + 8) == track
    pos = table.rect().center()
    qapp.sendEvent(table, QEnterEvent(pos, table.mapTo(host, pos), table.mapToGlobal(pos)))
    assert pixel(table.x() + 8) == QColor(colors["segmentHover"])
    assert pixel(table.x() + 5, 5) == track
    assert pixel(9) == QColor(colors["segmentActive"])
    qapp.sendEvent(table, QEvent(QEvent.Leave))
    assert pixel(table.x() + 8) == track
    table.setChecked(True)
    assert pixel(9) == track
    assert pixel(table.x() + 8) == QColor(colors["segmentActive"])
    assert pixel(table.x() + 1) != QColor(colors["segmentActive"])


def test_segmented_multiple(window, qapp):
    host, _ = window
    bar = AppSegmented([("原图", 0), ("结果", 1), ("译文", 2)], host, multiple=True)
    bar.show()
    qapp.processEvents()
    buttons = [bar.button(i) for i in range(3)]
    assert not any(b.isChecked() for b in buttons)
    events = []
    bar.activated.connect(lambda *args: events.append(args))
    QTest.mouseClick(buttons[0], Qt.LeftButton)
    QTest.keyClick(buttons[0], Qt.Key_Right)
    assert buttons[1].hasFocus() and not buttons[1].isChecked()
    QTest.keyClick(buttons[1], Qt.Key_Space)
    QTest.keyClick(buttons[2], Qt.Key_Return)
    assert all(b.isChecked() for b in buttons)
    for button in buttons:
        QTest.mouseClick(button, Qt.LeftButton)
    assert not any(b.isChecked() for b in buttons)
    assert events == [(i, checked) for checked in (True, False) for i in range(3)]
    with pytest.raises(ValueError):
        AppSegmented([("原图", 1), ("译文", 1)], host)


def test_rounded_chrome(window, qapp):
    host, colors = window
    dialog = MessageDialog(host, "退出截图", "还有未保存的标注。", cancel_text="取消")
    dialog.show()
    qapp.processEvents()
    assert dialog.testAttribute(Qt.WA_TranslucentBackground)
    assert dialog.windowFlags() & Qt.NoDropShadowWindowHint
    inset = dialog.contentsMargins().top()
    assert inset > 0

    def check_panel():
        img = dialog.grab().toImage()
        mid = img.width() // 2
        assert img.pixelColor(0, 0).alpha() == 0
        assert img.pixelColor(QPoint(inset, inset) * img.devicePixelRatio()).alpha() < 100
        assert img.pixelColor(mid, round((inset + 4) * img.devicePixelRatio())) == QColor(colors["canvas"])
        assert 0 < img.pixelColor(mid, img.height() - round(inset / 2 * img.devicePixelRatio())).alpha() < 255

    check_panel()
    dialog.showMaximized()
    qapp.processEvents()
    assert dialog.contentsMargins().isNull()
    assert dialog.grab().toImage().pixelColor(0, 0) == QColor(colors["canvas"])
    dialog.showNormal()
    qapp.processEvents()
    check_panel()
    QTest.keyClick(dialog, Qt.Key_Return)
    assert dialog.result() == QDialog.Rejected and not dialog.isVisible()


def test_long_message_margins(window, qapp):
    host, _ = window
    dialog = MessageDialog(host, "警告", "项目归档/" * 100, cancel_text="取消")
    dialog.show()
    qapp.processEvents()
    body = dialog.findChild(QPlainTextEdit).geometry()
    panel = dialog.contentsRect()
    assert body.left() - panel.left() == panel.right() - body.right() == T.GEMINI_METRICS["margin"]
    assert dialog.width() <= dialog.screen().availableGeometry().width() - 2 * T.SPACE_4
    dialog.close()


def test_toast(window, qapp):
    host, colors = window
    notice = show_toast("复制成功")
    assert isinstance(notice, AppToast)
    assert notice.windowFlags() & Qt.WindowTransparentForInput
    assert notice.testAttribute(Qt.WA_ShowWithoutActivating)
    area = notice.screen().availableGeometry()
    assert abs(area.center().x() - notice.geometry().center().x()) <= 1
    assert area.bottom() - notice.height() - T.TOAST_BOTTOM == notice.y()
    shot = notice.grab().toImage()
    assert shot.pixelColor(0, 0).alpha() == 0
    assert shot.pixelColor(round(8 * shot.devicePixelRatio()), shot.height() // 2) == QColor(colors["popup"])
    notice.close()
    clicks = []
    action = show_toast("已保存", ("复制路径", lambda: clicks.append(True)))
    assert not action.windowFlags() & Qt.WindowTransparentForInput
    QTest.mouseClick(action.findChild(QPushButton), Qt.LeftButton)
    assert clicks == [True] and not action.isVisible()
    first = show_toast("100%", anchor=host, duration=0)
    last = show_toast("150%", anchor=host, duration=0)
    assert not first.isVisible() and last.isVisible()
    for corner in (area.topLeft(), area.bottomRight() - host.rect().bottomRight()):
        host.move(corner)
        assert not first.isVisible()
        assert area.contains(last.geometry()) and not last.geometry().intersects(host.geometry())
    host.hide()
    assert not last.isVisible()
    host.show()
    assert last.isVisible()
    last.close()
    short = show_toast("已复制", duration=10)
    closed = []
    short.destroyed.connect(lambda: closed.append(True))
    QTest.qWait(60)
    assert closed


@pytest.mark.parametrize("mode,minimum", [("light", 2), ("dark", 3)])
def test_table_grid_contrast(mode, minimum):
    def luminance(value):
        def linear(c):
            return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
        return .05 + sum(w * linear(c) for w, c in zip((.2126, .7152, .0722), QColor(value).getRgbF()))

    grid = luminance(T.THEMES[mode]["table_grid"])
    for role, threshold in (("sheet", minimum), ("selected", 1.5)):
        surface = luminance(T.GEMINI[mode][role])
        assert max(grid, surface) / min(grid, surface) >= threshold
