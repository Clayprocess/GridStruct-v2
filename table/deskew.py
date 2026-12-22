"""只估计扫描件的行倾角。角度按 OpenCV 约定，正值为逆时针校正。"""

from math import ceil

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from styles import tokens as T
from .analysis import image_to_bgr


def _on_paper(image):
    if not image.hasAlphaChannel():
        return image
    paper = QImage(image.size(), QImage.Format_RGB32)
    paper.setDevicePixelRatio(image.devicePixelRatio())
    paper.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(paper) as painter:
        painter.drawImage(0, 0, image)
    return paper


def detect_skew(image, *, automatic=False):
    import cv2

    # 限制检测成本。只统计接近水平方向的长边，文字的上下边缘也能投票。
    if image.width() > 1200 or image.height() > 1800:
        image = image.scaled(1200, 1800, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    gray = _on_paper(image).convertToFormat(QImage.Format_Grayscale8)
    rows = np.frombuffer(gray.constBits(), np.uint8).reshape(gray.height(), gray.bytesPerLine())
    edges = cv2.Canny(rows[:, :gray.width()], 30, 90)
    if np.count_nonzero(edges) > edges.size * .2:
        return 0.
    lines = cv2.HoughLines(edges, 1, np.deg2rad(.1), max(40, gray.width() // 10),
                           min_theta=np.deg2rad(73), max_theta=np.deg2rad(107))
    if lines is None or len(lines) < 2:
        return 0.
    # 霍夫峰按支持像素数降序。至少要有两条相隔一行的边，孤立线和分散票不改图。
    offsets, normals = lines[:40, 0].T
    angles = np.degrees(normals) - 90
    angle = float(np.median(angles))
    agree = abs(angles - angle) < .5
    if agree.mean() < .6 or np.ptp(offsets[agree]) < 12:
        return 0.
    angle = round(float(np.median(angles[agree])), 2)
    # 接近死区时，远离主峰的投票容易把端正页面推过自动门槛。
    if automatic and (abs(angle) < .5 or (abs(angle) < .7 and np.mean(abs(angles - angle) < .25) < .75)):
        return 0.
    # 峰值量化到 0.1°，边界相邻票仍只按上限旋转。
    if abs(angle) == 15.1 and np.any(abs(angles[agree]) <= 15):
        return float(np.sign(angle) * 15)
    return angle if .4 <= abs(angle) <= 15 else 0.


def straighten(image, angle):
    import cv2

    w, h = image.width(), image.height()
    matrix = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), angle, 1)
    # 将旋转后的外接矩形平移到新画布中心，保留四角。
    width, height = map(ceil, abs(matrix[:, :2]) @ (w, h))
    matrix[:, 2] += ((width - w) / 2, (height - h) / 2)
    paper = QColor(T.PAPER_BACKGROUND).getRgb()[:3][::-1]
    pixels = cv2.warpAffine(image_to_bgr(_on_paper(image)), matrix, (width, height), borderValue=paper)
    result = QImage(pixels.data, width, height, pixels.strides[0], QImage.Format_BGR888).copy()
    result.setDevicePixelRatio(image.devicePixelRatio())
    return result
