"""按主色通道还原彩章下的纸面、文字和表格线。"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage


def stamp_regions(image):
    """在缩略图上找局部彩章，返回原图物理像素矩形。"""
    import cv2
    import numpy as np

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
        candidates = []
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if min(width, height) < 22 or max(width, height) > min(w, h) * .65:
                continue
            area = width * height
            # 缩略图只负责聚类。再按原图像素排除闭运算粘在一起的负号、数字和短词。
            if min(width * scale_x, height * scale_y) < 48 or area * scale_x * scale_y < 64 ** 2:
                continue
            outline = cv2.contourArea(contour)
            if not .55 <= width / height <= 1.8 or outline < .60 * area:
                continue
            # 反白文字会降低彩色像素密度，但表头的外轮廓仍填满旋转外接矩形。
            # 圆章和椭圆章约占外接矩形的 π/4，粘连的文字则常有较大缺口。
            side_a, side_b = cv2.minAreaRect(contour)[1]
            coverage = outline / (side_a * side_b)
            if not .70 <= coverage < .97:
                continue
            region = np.s_[y:y + height, x:x + width]
            count = cv2.countNonZero(mask[region])
            if not .04 <= count / area <= .72:
                continue
            # 倾斜表头的锯齿边缘会压低矩形占比。近矩形只接受墨色有明显深浅变化的方章，
            # 用中间一半的像素判断，避免白字边缘的抗锯齿假扮深浅变化。
            dense_block = coverage >= .85
            if dense_block:
                if not .92 <= width / height <= 1.08 or count < .5 * area:
                    continue
                ys, xs = np.nonzero(mask[region])
                ink_values = strength[region][ys, xs]
                if np.ptp(np.percentile(ink_values, (25, 75))) < 32:
                    continue
                # 渐变表头也有整体色差。扣除线性底色后仍须有墨色变化，才允许方章互相豁免。
                plane = np.column_stack((xs, ys, np.ones(count)))
                trend = np.linalg.lstsq(plane, ink_values, rcond=None)[0]
                if np.ptp(np.percentile(ink_values - plane @ trend, (25, 75))) < 32:
                    continue
            candidates.append((x, y, width, height, count, dense_block))

        # 同排另一枚独立方章不算背景。只排除同时通过墨色变化校验的方章，
        # 圆环仍互为干扰，避免把一串大号红色数字当作相邻圆章。
        background = mask.copy()
        for x, y, width, height, _, dense_block in candidates:
            if dense_block:
                background[y:y + height, x:x + width] = 0
        for x, y, width, height, count, dense_block in candidates:
            band = np.s_[y:y + height, max(0, x - 2 * height):x + width + 2 * height]
            if dense_block:
                interference = cv2.countNonZero(background[band])
            else:
                interference = cv2.countNonZero(mask[band]) - count
            if interference > (.8 if dense_block else .15) * count:
                continue
            rect = QRect(int((x - 2) * scale_x), int((y - 2) * scale_y),
                         round((width + 4) * scale_x), round((height + 4) * scale_y))
            regions.append(rect.intersected(image.rect()))
    return tuple(regions)


def remove_stamps(image, regions=None):
    """手动全图过滤或仅修改命中的局部，保留原图及区域外像素。"""
    if regions == () or image.isGrayscale():
        return image
    import numpy as np
    result = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(result.bits(), np.uint8).reshape(image.height(), image.width(), 4)
    for rect in regions or (image.rect(),):
        _clean(pixels[rect.y():rect.y() + rect.height(), rect.x():rect.x() + rect.width()])
    # 转回索引格式会重新生成整页调色板，连章外的未处理像素也会变色。
    if image.format() == QImage.Format_Indexed8:
        return result if image.hasAlphaChannel() else result.convertToFormat(QImage.Format_RGB32)
    return result.convertToFormat(image.format())


def _clean(pixels):
    import cv2
    import numpy as np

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
