"""用冻结截图复核共用窗口、矩形重叠的同级控件。"""

import numpy as np
from PySide6.QtGui import QImage


def _edge(strip):
    # 界线应在同一行持续出现，纹理在相邻行也会产生大量色差。
    delta = np.abs(np.diff(strip.astype(np.int16), axis=0)).max(axis=2)
    coverage = (delta >= 10).mean(axis=1)
    return coverage.max() >= .6 and coverage.max() - np.median(coverage) >= .4


def _outlined(pixels, rect):
    x, y, w, h = rect.getRect()
    # 每条边最多取约 128 个位置，避免大图在界面线程逐像素扫描。
    rows = pixels[y-3:y+h+3, x:x+w:max(1, w // 128)]
    cols = pixels[y:y+h:max(1, h // 128), x-3:x+w+3].transpose(1, 0, 2)
    return (_edge(rows[:7]) or _edge(rows[-7:])) and (_edge(cols[:7]) or _edge(cols[-7:]))


def visible_sibling(frame, siblings):
    """仅复核互相覆盖的同级框。无清晰轮廓且内容不确定时保留窗口点查结果。"""
    small, large = sorted(siblings, key=lambda rect: rect.width() * rect.height())
    margin = small.adjusted(-3, -3, 3, 3)
    local = margin.translated(-frame.physical_origin)
    bounds = frame.pixmap.rect()
    if not large.contains(margin) or not bounds.contains(local):
        return None
    image = frame.pixmap.toImage()
    if image.depth() != 32:
        image = image.convertToFormat(QImage.Format_RGB32)
    pixels = np.ndarray((image.height(), image.width(), 3), np.uint8, image.constBits(),
                        strides=(image.bytesPerLine(), 4, 1))
    if _outlined(pixels, small.translated(-frame.physical_origin)):
        return small
    x, y, w, h = local.getRect()
    region = pixels[y:y+h, x:x+w]
    dy, dx = max(1, h // 64), max(1, w // 64)
    sample = region[::dy, ::dx]
    if all(np.ptp(channel) < 4 for channel in sample.T):
        return large
    # 只有内部有文字或图标、外围纯色时，大面板的边线不能证明小控件被遮挡。
    ring = np.concatenate((region[0, ::dx], region[-1, ::dx], region[::dy, 0], region[::dy, -1]))
    if all(np.ptp(channel) < 4 for channel in ring.T):
        return None
    outer = large.translated(-frame.physical_origin)
    if bounds.contains(outer.adjusted(-3, -3, 3, 3)) and _outlined(pixels, outer):
        return large
    return None
