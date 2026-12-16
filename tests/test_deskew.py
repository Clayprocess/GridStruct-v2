"""用已知斜率生成扫描件，独立按图像投影检查校正结果。"""

import cv2
import numpy as np
import pytest
from PySide6.QtGui import QImage

from table.deskew import detect_skew, straighten


def scan(angle):
    pixels = np.full((800, 1200), 255, np.uint8)
    for y in range(150, 651, 50):
        cv2.line(pixels, (180, y), (1020, y), 0, 2)
    for x in range(180, 1021, 120):
        cv2.line(pixels, (x, 150), (x, 650), 0, 2)
    matrix = cv2.getRotationMatrix2D((600, 400), angle, 1)
    tilted = cv2.warpAffine(pixels, matrix, (1200, 800), borderValue=255)
    return QImage(tilted.data, 1200, 800, 1200, QImage.Format_Grayscale8).copy()


@pytest.mark.parametrize("angle", [3, -5])
def test_straighten(angle):
    image = scan(angle)
    image.setDevicePixelRatio(1.5)
    correction = detect_skew(image)
    assert abs(correction + angle) < .5
    result = straighten(image, correction)
    assert result.width() > image.width() and result.height() > image.height()
    assert result.devicePixelRatio() == 1.5
    gray = result.convertToFormat(QImage.Format_Grayscale8)
    rows = np.frombuffer(gray.constBits(), np.uint8).reshape(gray.height(), gray.bytesPerLine())
    assert (rows[:, :gray.width()] < 128).sum(axis=1).max() > 750
    assert detect_skew(result) == 0


def test_ignore_upright_and_noise():
    for angle in (0, .2, 21):
        assert detect_skew(scan(angle)) == 0
    noise = np.random.default_rng(42).integers(256, size=(800, 1200), dtype=np.uint8)
    assert detect_skew(QImage(noise.data, 1200, 800, 1200, QImage.Format_Grayscale8)) == 0
