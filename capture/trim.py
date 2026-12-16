"""只在双击时扫描冻结选区，保留单像素浅色线和抗锯齿笔画。"""

import numpy as np
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage, QRegion

_PADDING = 6


def _content(image):
    pixels = np.ndarray((image.height(), image.width()), np.uint32, image.constBits(),
                        strides=(image.bytesPerLine(), 4))
    perimeter = np.concatenate((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
    colors, counts = np.unique(perimeter, return_counts=True)
    # 没有占多数的底色时保留整块，避免把照片或多色边缘误当空白。
    if counts.max() * 2 <= perimeter.size:
        return image.rect()
    ink = pixels != colors[counts.argmax()]
    rows = np.flatnonzero(ink.any(axis=1))
    if not rows.size:
        return QRect()
    cols = np.flatnonzero(ink.any(axis=0))
    return QRect(int(cols[0]), int(rows[0]), int(cols[-1] - cols[0] + 1),
                 int(rows[-1] - rows[0] + 1))


def trimmed_selection(shot, rect, pixels, manager):
    source = QRegion()
    target = QRegion()
    # 逐屏读取原生像素，拼图里补齐屏幕空隙的颜色不参与判断。
    for frame, local, origin in shot._parts(rect, pixels):
        part = QRect(origin, local.size())
        source |= QRegion(part)
        image = frame.pixmap.copy(local).toImage().convertToFormat(QImage.Format_RGB32)
        ink = _content(image).translated(origin)
        if not ink.isEmpty():
            padded = ink.adjusted(-_PADDING, -_PADDING, _PADDING, _PADDING)
            target |= QRegion(padded.intersected(part))
    if target.isEmpty() or target.boundingRect() == source.boundingRect():
        return None
    bounds = target.boundingRect()
    logical = manager.physical_rect_to_logical(bounds).intersected(rect)
    # 混合缩放的跨屏选区可能呈阶梯形。单个物理矩形会多截原选区外的像素，
    # 此时按各屏内容的逻辑并集裁剪，仍走普通跨屏截图的逐屏取样路径。
    for frame in shot.frames:
        part = bounds.intersected(QRect(frame.physical_origin, frame.pixmap.size()))
        if not (QRegion(part) - source).isEmpty():
            logical = QRect()
            for piece in target:
                logical = logical.united(manager.physical_rect_to_logical(piece))
            logical = logical.intersected(rect)
            return (logical, None) if logical != rect else None
    return logical, bounds
