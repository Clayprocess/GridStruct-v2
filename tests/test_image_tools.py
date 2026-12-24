"""原图底栏四个窄按钮的圆面与点击范围。"""

from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest

from styles import apply_theme, tokens as T
from tools.check_recognition_workbench import close, flush, ready_dialog


def _pixels(button):
    image = button.grab().toImage()
    return np.frombuffer(image.constBits(), np.uint32).reshape(image.height(), image.width()).copy()


def _check_circle(button, idle):
    # 与静止帧作差，避开图标本身，按物理像素验直径、居中和圆角。
    y, x = np.nonzero(_pixels(button) != idle)
    height, width = idle.shape
    assert x.size and np.ptp(x) + 1 == width
    assert abs(np.ptp(y) + 1 - width) <= 1
    assert abs(y.min() + y.max() + 1 - height) <= 1
    assert np.hypot(x + .5 - width / 2, y + .5 - height / 2).max() <= width / 2 + 1


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_round_image_actions(qapp, light_theme, tmp_path, monkeypatch, mode):
    apply_theme(qapp, mode)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("translation.is_installed", lambda: False)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    dialog = ready_dialog(qapp)
    try:
        dialog.space.switches.button("reference").click()
        dialog.resize(dialog.minimumSize())
        flush(qapp)
        bar = dialog.space.image_tools
        assert len(dialog.space.cards) == 3
        assert abs(bar.slider.geometry().center().x() - bar.rect().center().x()) <= T.SPACE_1
        monkeypatch.setattr(dialog, "transform_page", Mock())
        window = dialog.windowHandle()
        for button, degrees in ((bar.left, -90), (bar.right, 90), (bar.deskew, 0), (bar.stamp, None)):
            assert button.size().toTuple() == (24, 32)
            QTest.mouseMove(window, QPoint(1, 1))
            idle = _pixels(button)
            QTest.mouseMove(window, button.mapTo(dialog, button.rect().center()))
            _check_circle(button, idle)
            corner = button.mapTo(dialog, QPoint(1, 1))
            QTest.mousePress(window, Qt.LeftButton, pos=corner)
            assert button.isDown()
            _check_circle(button, idle)
            QTest.mouseRelease(window, Qt.LeftButton, pos=corner)
            dialog.transform_page.assert_called_with(degrees)
            QTest.mouseMove(window, QPoint(1, 1))
            button.setFocus(Qt.TabFocusReason)
            dialog.setAttribute(Qt.WA_KeyboardFocusChange)
            assert button.hasFocus()
            _check_circle(button, idle)
            button.clearFocus()
            if button is bar.stamp:
                button.setChecked(True)
                _check_circle(button, idle)
    finally:
        close(qapp, dialog)
