"""中心落在无屏区域时，提示和确认框按可见内容定位。"""

from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtTest import QTest

from pin import PinWindow
from styles import tokens as T
from ui import show_toast


@pytest.fixture
def desktop(qapp):
    screens = []
    for bounds in (QRect(0, 0, 1536, 960), QRect(1920, 0, 2560, 1440)):
        screen = Mock()
        screen.geometry.return_value = bounds
        screen.availableGeometry.return_value = bounds.adjusted(0, 0, 0, -40)
        screens.append(screen)
    source = QPixmap(400, 240)
    source.fill(T.LIGHT["background"])
    with (patch.object(QGuiApplication, "screens", return_value=screens),
          patch("ui.motion.motion_enabled", return_value=False)):
        pin = PinWindow(source)
        pin.show()
        yield pin, screens[0].availableGeometry(), screens[1].availableGeometry()
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_toast_follows_visible_image_through_gap(desktop):
    pin, left, right = desktop
    pin.move(1670, 200)
    toast = show_toast("已识别 3 处文字", anchor=pin, duration=0)
    for x, area in ((1670, right), (1440, left), (1930, right), (1100, left)):
        pin.move(x, 200)
        visible = QRect(x + 7, 207, 400, 240).intersected(area)
        assert toast.isVisible() and area.contains(toast.geometry())
        assert toast.y() == visible.bottom() + 1 + T.SPACE_2
        assert toast.geometry().center().x() in range(visible.left(), visible.right() + 1)


@pytest.mark.parametrize("x, y", [(1670, 200), (1440, 820), (1930, 1200), (1100, 300)])
def test_close_dialog_centers_on_visible_image_and_clamps(desktop, qapp, x, y):
    pin, left, right = desktop
    area = right if x >= 1670 else left
    pin.move(x, y)
    visible = QRect(x + 7, y + 7, 400, 240).intersected(area)
    shown = []

    def cancel():
        dialog = qapp.activeModalWidget()
        shown.append(dialog.geometry())
        dialog.reject()

    QTimer.singleShot(0, cancel)
    QTest.keyClick(pin, Qt.Key_Escape)
    rect, = shown
    assert pin.isVisible() and area.contains(rect)
    assert rect.center().x() == visible.center().x() or rect.left() == area.left() or rect.right() == area.right()
    assert rect.center().y() == visible.center().y() or rect.bottom() == area.bottom()
