"""小表只在有交点或多行对齐证据的局部重新提线，候选本身不能证明有表。"""

from itertools import pairwise

import numpy as np
from PySide6.QtCore import QRect

from .review import visual_rows


def _junctions(pixels):
    import cv2
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 31), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((31, 1), np.uint8))
    crossings = horizontal & vertical
    if not crossings.any():
        return
    connected = cv2.dilate(horizontal | vertical, np.ones((5, 5), np.uint8))
    for x, y, w, h, _ in cv2.connectedComponentsWithStats(connected)[2][1:]:
        if w < 40 or h < 40:
            continue
        points = crossings[y:y+h, x:x+w]
        if points.any() and cv2.connectedComponents(points)[0] >= 5:
            yield QRect(int(x), int(y), int(w), int(h))


def _aligned(tokens, regions=()):
    if regions:
        tokens = [
            t for t in tokens
            if not any(r.contains(round(t.box.center_x), round(t.box.center_y)) for r in regions)
        ]
    blocks = []
    prev_row = None
    prev_gap = 0
    for first, second in pairwise(visual_rows(tokens)):
        if min(len(first), len(second)) < 2:
            continue
        height = max(first[0].box.height, second[0].box.height)
        gap = second[0].box.top - first[0].box.bottom
        if gap > 4 * height:
            continue
        if sum(any(abs(a.box.left - b.box.left) < height for b in second) for a in first) < 2:
            continue
        boxes = [t.box for t in (*first, *second)]
        x, y = min(b.left for b in boxes), min(b.top for b in boxes)
        rect = QRect(x, y, max(b.right for b in boxes) - x, max(b.bottom for b in boxes) - y)
        # 仅合并共享行且行距连贯的相邻行对，避免跨表间隙合并抬高局部形态学核或把中心拖入已识别表。
        same_band = (prev_row is first and gap <= max(2 * height, 1.5 * prev_gap)
                     and prev_gap <= max(2 * height, 1.5 * gap))
        if blocks and same_band and blocks[-1].intersects(rect):
            blocks[-1] = blocks[-1].united(rect)
        else:
            blocks.append(rect)
        prev_row = second
        prev_gap = max(0, gap)
    return blocks


def local_candidates(pixels, tokens, regions):
    height, width = pixels.shape[:2]
    page = QRect(0, 0, width, height)
    seen = []
    for rect in (*_junctions(pixels), *_aligned(tokens, regions)):
        if any(other.contains(rect.center()) for other in (*regions, *seen)):
            continue
        margin = max(40, min(rect.width(), rect.height()) // 2)
        area = rect.adjusted(-margin, -margin, margin, margin).intersected(page)
        if area != page:
            seen.append(rect)
            yield area
