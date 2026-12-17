"""按主色通道还原彩章下的纸面、文字和表格线。"""

import numpy as np
from PySide6.QtGui import QImage


def remove_stamps(image):
    import cv2

    if image.isGrayscale():
        return image
    result = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(result.bits(), np.uint8).reshape(image.height(), image.width(), 4)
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
        return image

    # 暗章的主通道本身也偏暗。以附近同色墨迹的亮部估计透光率，按比例恢复细线，
    # 不用无色纸面作分母，也不放大黑字中的微小色差。
    region = np.s_[y:y + height, x:x + width]
    peak, weight = peak[region], weight[region]
    kernel = np.ones((17, 17), np.uint8)
    strength = dominance[region]
    # 半透明章覆盖纸面与笔画时，通道各自取整可令暗笔画的色差略大。
    # 容许一个灰阶的误差，再从相近色差中取亮部，避免用笔画自身作分母。
    core = cv2.compare(cv2.add(strength, 1), cv2.dilate(strength, kernel), cv2.CMP_GE)
    core[weight == 0] = 0
    bright = cv2.dilate(cv2.bitwise_and(peak, peak, mask=core), kernel)
    bright[bright < 112] = 255
    target = cv2.max(peak, cv2.divide(peak, bright, scale=246))
    target[peak < 48] = peak[peak < 48]

    def lift(channel):
        return cv2.add(channel, cv2.multiply(cv2.subtract(target, channel), weight, scale=1 / 255))

    cv2.merge((lift(red[region]), lift(green[region]), lift(blue[region]), alpha[region]), pixels[region])
    return result.convertToFormat(image.format())
