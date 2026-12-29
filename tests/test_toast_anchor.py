"""先比较物理可见面积，再在同一屏的 DIP 内定位提示与确认框。"""

from fractions import Fraction
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest

from pin import PinWindow
from pin.desktop import FakeDesktop, QtDesktop
from pin.geometry import Anchor, Desktop, Monitor, Rect
from styles import tokens as T
from ui import show_toast
from ui.toast import anchor_geometry


@pytest.fixture
def desktop(qapp):
    left = Monitor("left", Rect(0, 0, 1920, 1200), Rect(0, 0, 1920, 1150), Fraction(5, 4), (0, 0))
    right = Monitor("right", Rect(1920, 0, 2560, 1440), Rect(1920, 0, 2560, 1400), Fraction(1), (1920, 0))

    class Probe(FakeDesktop):
        def set_frame(self, win, rect):
            super().set_frame(win, rect)
            QtDesktop().set_frame(win, rect)

    source = QPixmap(400, 240)
    source.fill(T.LIGHT["background"])
    with (patch("pin.window.desktop_port", return_value=Probe(Desktop((left, right)))),
          patch("ui.motion.motion_enabled", return_value=False)):
        pin = PinWindow(source)
        pin.show()
        yield pin
        pin._allow_close = True
        pin.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def position(pin, x, y):
    pin._commit(pin._plan(Anchor(0, 0, x, y)))
    bounds = QRect(x, y, 400, 240)
    a = bounds.intersected(QRect(0, 0, 1920, 1150))
    b = bounds.intersected(QRect(1920, 0, 2560, 1400))
    if b.width() * b.height() > a.width() * a.height():
        area = QRect(1920, 0, 2560, 1400)
        visible = QRect(x, y, 400, 240).intersected(area)
    else:
        area = QRect(0, 0, 1536, 920)
        visible = QRect(round(x / 1.25), round(y / 1.25), 320, 192).intersected(area)
    assert anchor_geometry(pin._content.viewport()) == (visible, area)
    return visible, area


def test_toast_follows_visible_image_through_gap(desktop):
    pin = desktop
    position(pin, 1800, 200)
    toast = show_toast("已识别 3 处文字", anchor=pin, duration=0)
    for x in (1800, 1719, 1721, 1930, 1100):
        visible, area = position(pin, x, 200)
        assert toast.isVisible() and area.contains(toast.geometry())
        assert toast.y() == visible.bottom() + 1 + T.SPACE_2
        assert toast.geometry().center().x() in range(visible.left(), visible.right() + 1)


@pytest.mark.parametrize("x, y", [(1721, 200), (1719, 1025), (1550, 1025), (1930, 1200), (1100, 300)])
def test_close_dialog_centers_on_visible_image_and_clamps(desktop, qapp, x, y):
    pin = desktop
    visible, area = position(pin, x, y)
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
