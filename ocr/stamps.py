"""按主色通道还原彩章下的纸面、文字和表格线。"""

import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage


def stamp_regions(image):
    """在缩略图上找局部彩章，返回原图物理像素矩形。"""
    import cv2

    if image.isGrayscale() or min(image.width(), image.height()) < 24:
        return ()
    thumb = image.scaled(512, 512, Qt.KeepAspectRatio) if max(image.width(), image.height()) > 512 else image
    thumb = thumb.convertToFormat(QImage.Format_RGBA8888)
    w, h = thumb.width(), thumb.height()
    r, g, b, alpha = cv2.split(np.frombuffer(thumb.constBits(), np.uint8).reshape(h, w, 4))
    scale_x, scale_y = image.width() / w, image.height() / h
    regions = []
    for ink, other in ((r, b), (b, r)):
        strength = cv2.subtract(ink, cv2.max(g, other))
        mask = cv2.inRange(strength, 32, 255)
        if cv2.countNonZero(mask) < 60:
            continue
        mask[alpha < 64] = 0
        # 跨过扫描断点，拒绝细长文字行、页边色带、实心底纹和占满画面的图案。
        joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        contours, _ = cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if min(width, height) < 22 or max(width, height) > min(w, h) * .65:
                continue
            area = width * height
            if not .55 <= width / height <= 1.8 or cv2.contourArea(contour) < .60 * area:
                continue
            count = cv2.countNonZero(mask[y:y + height, x:x + width])
            if not .04 <= count / area <= .72:
                continue
            # 大号红字也可能形成闭环，左右还有同排墨迹时拒绝把单个字母或数字当章。
            band = mask[y:y + height, max(0, x - 2 * height):x + width + 2 * height]
            dense_block = .92 <= width / height <= 1.08 and count >= .5 * area
            if cv2.countNonZero(band) > (1.8 if dense_block else 1.15) * count:
                continue
            rect = QRect(int((x - 2) * scale_x), int((y - 2) * scale_y),
                         round((width + 4) * scale_x), round((height + 4) * scale_y))
            regions.append(rect.intersected(image.rect()))
    return tuple(regions)


def remove_stamps(image, regions=None):
    """手动全图过滤或仅修改命中的局部，保留原图及区域外像素。"""
    if regions == () or image.isGrayscale():
        return image
    result = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(result.bits(), np.uint8).reshape(image.height(), image.width(), 4)
    for rect in regions or (image.rect(),):
        _clean(pixels[rect.y():rect.y() + rect.height(), rect.x():rect.x() + rect.width()])
    return result.convertToFormat(image.format())


def _clean(pixels):
    import cv2

    red, green, blue, alpha = cv2.split(pixels)
    # 红、蓝必须有一方明显占优，排除灰阶、紫色和绿色。允许朱红和青蓝的绿分量接近主色。
    peak = cv2.max(red, blue)
    difference = cv2.absdiff(red, blue)
    over_green = cv2.subtract(peak, green)
    dominance = cv2.min(difference, cv2.add(over_green, over_green))
    # 绿分量太接近主色的是黄色或青绿，红蓝接近但远高于绿色的是紫色。
    dominance[over_green < cv2.convertScaleAbs(difference, alpha=.20)] = 0
    dominance[difference < cv2.convertScaleAbs(over_green, alpha=.45)] = 0
    # 按色差渐入，保留扫描噪声和半透明边缘的连续明暗。
    weight = cv2.LUT(dominance, np.interp(np.arange(256), [6, 28], [0, 255]).astype(np.uint8))
    x, y, width, height = cv2.boundingRect(weight)
    if not width:
        return

    # 暗章的主通道本身也偏暗。以附近同色墨迹的亮部估计透光率，按比例恢复细线，
    # 不用无色纸面作分母，也不放大黑字中的微小色差。
    region = np.s_[y:y + height, x:x + width]
    peak, weight = peak[region], weight[region]
    kernel = np.ones((17, 17), np.uint8)
    strength = dominance[region]
    # 半透明章覆盖纸面与笔画时，通道各自取整可令暗笔画的色差略大。
    # 容许一个灰阶的误差，再从相近色差中取亮部，避免用笔画自身作分母。
    strongest = cv2.dilate(strength, kernel)
    core = cv2.compare(cv2.add(strength, 1), strongest, cv2.CMP_GE)
    core[weight == 0] = 0
    bright = cv2.dilate(cv2.bitwise_and(peak, peak, mask=core), kernel)
    bright[bright < 112] = 255
    target = cv2.max(peak, cv2.divide(peak, bright, scale=246))
    # 半透明彩墨在纸面和深色笔画上的色差相近，主通道含大量墨色。
    # 用最弱通道与邻域同色纸面之比还原明暗，避免把压住的深色笔画抬成浅灰。
    low = cv2.min(cv2.min(red[region], blue[region]), green[region])
    # 深灰笔画自身也可能略带色偏，估算叠印底色时放宽几级色差。
    similar = cv2.compare(cv2.add(strength, 4), strongest, cv2.CMP_GE)
    paper = cv2.dilate(cv2.bitwise_and(low, low, mask=similar), kernel)
    overlay = (similar != 0) & (paper >= 60)
    target[overlay] = cv2.divide(low, paper, scale=255)[overlay]
    target[peak < 48] = peak[peak < 48]

    mix = weight.astype(np.float32) / 255

    def lift(channel):
        return cv2.blendLinear(channel, target, 1 - mix, mix)

    cv2.merge((lift(red[region]), lift(green[region]), lift(blue[region]), alpha[region]), pixels[region])
