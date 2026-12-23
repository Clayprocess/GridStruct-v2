"""只估计扫描件的行倾角。角度按 OpenCV 约定，正值为逆时针校正。"""

from math import ceil

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from styles import tokens as T
from . import grid
from .analysis import image_to_bgr, table_regions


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

    original = image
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
    if automatic and abs(angle) < .7:
        if abs(angle) < .3 or np.mean(abs(angles - angle) < .25) < .75:
            return 0.
        if abs(angle) < .5:
            return angle if _recovers_tables(original, angle) else 0.
    # 峰值量化到 0.1°，边界相邻票仍只按上限旋转。
    if abs(angle) == 15.1 and np.any(abs(angles[agree]) <= 15):
        return float(np.sign(angle) * 15)
    return angle if .4 <= abs(angle) <= 15 else 0.


def _recovers_tables(image, angle):
    import cv2
    pixels = image_to_bgr(_on_paper(image))
    masks = grid.rule_masks(pixels)
    long_lines = [w for _, _, w, _, _ in cv2.connectedComponentsWithStats(masks[0])[2][1:]
                  if w >= .4 * image.width()]
    if len(long_lines) < 4:
        return False
    before = _coverage(pixels, masks)
    if before[0] >= .75 * sum(long_lines):
        return False
    trial = image_to_bgr(straighten(image, angle))
    after = _coverage(trial, grid.rule_masks(trial))
    return after[0] > before[0] and after[1] >= before[1] and after[2] >= before[2]


def _coverage(pixels, masks):
    """渲染先于 OCR。用去线后的字形连通块衡量文字覆盖及未被轴线切开的字形数。"""
    import cv2
    length = covered = intact = 0
    for rect in table_regions(pixels, masks):
        x, y, w, h = rect.getRect()
        crop = pixels[y:y+h, x:x+w]
        spec = grid.closed_grid(grid.detect_rules(crop))
        if spec is None:
            continue
        length += w * len(spec.horizontal_lines)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
        for mask in masks:
            ink[mask[y:y+h, x:x+w] != 0] = 0
        for left, top, width, height, area in cv2.connectedComponentsWithStats(ink)[2][1:]:
            if width < 2 or height < 3:
                continue
            covered += area
            intact += spec.cell_at(left, top) == spec.cell_at(left + width - 1, top + height - 1)
    return length, covered, intact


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
