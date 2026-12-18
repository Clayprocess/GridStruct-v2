"""彩章压字、细线、分页和识别中途撤销。"""

from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage

from table import controller, open_document
from table.stamps import remove_stamps
from tools.check_recognition_workbench import flush


def stamped(ink):
    paper = np.full((180, 320), 255, np.uint8)
    cv2.putText(paper, "12345", (38, 113), cv2.FONT_HERSHEY_SIMPLEX, 2.4, 22, 4, cv2.LINE_AA)
    paper[52] = 153
    seal = np.zeros_like(paper)
    cv2.circle(seal, (160, 90), 60, 255, 13, cv2.LINE_AA)
    cv2.line(seal, (110, 90), (210, 90), 255, 8, cv2.LINE_AA)
    # 油墨透光率叠乘，模拟黑字与纸张上的同一枚印章。
    rgb = (paper[..., None] * (1 - seal[..., None] / 255 * (1 - np.array(ink) / 255))).astype(np.uint8)
    return QImage(rgb.data, 320, 180, rgb.strides[0], QImage.Format_RGB888).copy(), paper, seal


@pytest.mark.parametrize("ink", [(246, 45, 42), (238, 100, 30), (125, 23, 37), (62, 41, 212), (20, 158, 235)])
def test_color_stamp(ink):
    image, paper, seal = stamped(ink)
    image.setDevicePixelRatio(1.5)
    result = remove_stamps(image)
    assert result.size() == image.size() and result.format() == image.format()
    assert result.devicePixelRatio() == 1.5
    rgb = np.frombuffer(result.constBits(), np.uint8).reshape(180, 320, 3)
    assert np.ptp(rgb[seal == 255], axis=1).mean() < 3
    assert rgb[(seal == 255) & (paper == 22)].max() <= 22
    assert np.allclose(rgb[52, seal[52] == 255], 153, atol=10)
    assert rgb[(seal == 255) & (paper == 255)].min() >= 240
    assert np.all(rgb[seal == 0] == paper[seal == 0, None])


def test_gray_unchanged():
    image, _, _ = stamped((82, 82, 82))
    assert remove_stamps(image) == image
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    assert remove_stamps(gray) == gray


def test_toggle_during_recognition(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "_service", Mock())
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    paths = [str(tmp_path / f"{i}.png") for i in range(2)]
    image, _, _ = stamped((245, 45, 40))
    for path in paths:
        assert image.save(path)
    source = (tmp_path / "0.png").read_bytes()
    dialog = open_document(paths=paths)
    try:
        assert dialog.mode == "text"
        dialog.set_mode("table")
        flush(qapp)
        button = dialog.space.image_tools.stamp
        assert not button.isChecked()
        results = []
        for _ in paths:
            request = controller._active[dialog]
            controller._Service._recognized(None, request, results)
            controller._Service._finished(None, request, ((), ()), "")
        original = dialog._state
        button.click()
        pending = controller._active[dialog]
        assert pending.results is None and pending.image != QImage(paths[0])
        assert pending.image == dialog._canvas._pixmap.toImage()
        dialog.show_page(1)
        assert not button.isChecked()
        dialog.show_page(0)
        assert button.isChecked()
        button.click()
        assert pending.cancelled and dialog not in controller._active
        controller._Service._recognized(None, pending, ["过期"])
        assert dialog.pages[0].results is results and dialog._state is original
        assert dialog.pages[0].render() == QImage(paths[0])
        dialog.set_mode("text")
        button.click()
        pending = controller._active[dialog]
        assert dialog.space.waiting.image == pending.image and button.isEnabled()
        button.click()
        assert pending.cancelled and dialog.text_pane is not None
        assert dialog.space.waiting.image is None
        assert (tmp_path / "0.png").read_bytes() == source
    finally:
        dialog.close()
        flush(qapp)


def test_other_colors_and_alpha():
    pixels = np.array([[(20, 173, 45, 200), (246, 225, 30, 180), (158, 31, 165, 90),
                        (225, 37, 25, 150), (25, 64, 225, 140)]], np.uint8)
    image = QImage(pixels.data, 5, 1, pixels.strides[0], QImage.Format_RGBA8888)
    result = remove_stamps(image)
    actual = np.frombuffer(result.constBits(), np.uint8).reshape(pixels.shape)
    assert np.array_equal(actual[:, :3], pixels[:, :3])
    assert np.array_equal(actual[..., 3], pixels[..., 3])
    assert not np.ptp(actual[:, 3:, :3], axis=2).any()
    assert pixels[0, 3, 1] == 37


def translucent_stamp(ink, opacity, text):
    paper = np.full((120, 320), 255, np.uint8)
    cv2.putText(paper, "12345", (40, 77), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 0, 3, cv2.LINE_AA)
    paper[paper <= 128] = text
    paper[paper > 128] = 255
    cv2.line(paper, (10, 27), (300, 27), 162, 1)
    seal = np.zeros_like(paper)
    cv2.circle(seal, (120, 60), 50, 255, 10)
    cv2.line(seal, (72, 60), (168, 60), 255, 16)
    rgb = cv2.cvtColor(paper, cv2.COLOR_GRAY2RGB)
    overlay = np.full_like(rgb, ink)
    covered = seal == 255
    rgb[covered] = cv2.addWeighted(rgb, 1 - opacity, overlay, opacity, 0)[covered]
    return QImage(rgb.data, 320, 120, rgb.strides[0], QImage.Format_RGB888).copy(), paper, covered


@pytest.mark.parametrize("ink, opacity, text", [((62, 41, 212), .55, 0), ((235, 27, 26), .45, 25)])
def test_translucent_stamp(ink, opacity, text):
    image, paper, covered = translucent_stamp(ink, opacity, text)
    result = remove_stamps(image)
    rgb = np.frombuffer(result.constBits(), np.uint8).reshape(120, 320, 3)
    assert rgb[covered & (paper == text)].max() < 140
    assert rgb[covered & (paper == 162)].max() < 210
    assert rgb[covered & (paper == 255)].min() >= 240
    assert np.ptp(rgb[covered], axis=1).max() == 0
