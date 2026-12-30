"""从冻结画面找共享边线的单元格。坐标和 UIA 一样包含右、下线的首像素。"""

import numpy as np
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage


class CellGrid:
    """同一组冻结边界只拆一次；悬停、按下、拖选共用物理坐标。"""

    def __init__(self, cells):
        self._set_cells(cells)

    def _set_cells(self, cells):
        self.cells = cells
        self.left, self.top, self.right, self.bottom = np.array(
            [cell.getCoords() for cell in cells], dtype=np.int64).T.copy()
        self.paired = np.unique(self.top).size == 2
        self._last = None

    def indices(self, x, y):
        return np.flatnonzero((self.left <= x) & (self.right >= x) & (self.top <= y) & (self.bottom >= y))

    def at(self, pos):
        if self._last is not None and self._last.contains(pos):
            return self._last
        hits = self.indices(pos.x(), pos.y())
        self._last = self.cells[hits[0]] if hits.size else None
        return self._last

    def nearest(self, pos):
        hit = self.at(pos)
        if hit is not None:
            return hit
        # 冻结的画面不能滚动，拖出表格时就近选最外面的格。
        x, y = pos.x(), pos.y()
        dx = np.maximum(0, np.maximum(self.left - x, x - self.right))
        dy = np.maximum(0, np.maximum(self.top - y, y - self.bottom))
        return self.cells[int(np.argmin(dx * dx + dy * dy))]

    def span(self, first, last):
        rect = first.united(last)
        while True:
            # 只算真正压住的合并格，相邻单元格可能共用一像素表格线。
            l, t, r, b = rect.getCoords()
            touched = ((self.left <= r - 2) & (self.right >= l + 2)
                       & (self.top <= b - 2) & (self.bottom >= t + 2))
            partial = touched & ((self.left < l) | (self.right > r) | (self.top < t) | (self.bottom > b))
            if not partial.any():
                return rect
            for i in np.flatnonzero(partial):
                rect = rect.united(self.cells[i])

    def snap_edges(self, sel, handle):
        """只将手柄拉动的边吸到最近的单元格边界。"""
        def nearest(value, edges, low, high):
            if low.min() <= value <= high.max():
                return int(edges[np.abs(edges - value).argmin()])
            return value

        left, top, right, bottom = sel.getCoords()
        if handle in (0, 6, 7):
            left = nearest(left, self.left, self.left, self.right)
        if handle in (2, 3, 4):
            right = nearest(right, self.right, self.left, self.right)
        if handle in (0, 1, 2):
            top = nearest(top, self.top, self.top, self.bottom)
        if handle in (4, 5, 6):
            bottom = nearest(bottom, self.bottom, self.top, self.bottom)
        rect = QRect(QPoint(left, top), QPoint(right, bottom)).normalized()
        return self.span(rect, rect) if min(rect.width(), rect.height()) >= 4 else sel


def _image(frame):
    image = frame.pixmap.toImage()
    return image if image.depth() == 32 else image.convertToFormat(QImage.Format_RGB32)


def _pixels(image):
    # Windows 桌面的 RGB32、ARGB32 和 RGBA8888 都可直接读绿色通道，避免整屏灰度转换。
    return np.ndarray(
        (image.height(), image.width()),
        np.uint8,
        image.constBits(),
        offset=1,
        strides=(image.bytesPerLine(), 4),
    )


def _lines(pixels, step):
    # 沿线稀疏采样，垂直于线的方向不缩放，保留浅色单像素线。
    sample = pixels[::step].astype(np.int16, order="C")
    lighter = sample + 6
    stripe = np.ones(sample.shape, bool)
    stripe[:, 3:] &= lighter[:, 3:] <= sample[:, :-3]
    stripe[:, :-3] &= lighter[:, :-3] <= sample[:, 3:]
    # 允许两段同色线中间正好采到交点，否则行高为步长倍数时会整列漏掉。
    pair = stripe[1:] & stripe[:-1] & (sample[1:] == sample[:-1])
    hits = (pair[2:] & pair[:-2]).any(axis=0) | (pair[3:] & pair[:-3]).any(axis=0)
    # 横竖笔画都按同一间距重复时，必须先剔除采样点之间断开的假线，再计算交点。
    candidates = np.flatnonzero(hits)
    peaks = np.maximum.reduceat(pixels[:, candidates], np.arange(0, len(pixels), step), axis=0)
    span = np.maximum(np.maximum(peaks[:-3], peaks[1:-2]), peaks[2:-1])
    hits[candidates] = (stripe[:-3, candidates] & (span <= lighter[:-3, candidates])).any(axis=0)
    return np.flatnonzero(hits & ~np.r_[False, hits[:-1]])


def _edges(pixels, lines, cross):
    # 在每两个交点之间复核，避免把合并格中断开的线补回去。
    samples = cross[:-1, None] + np.diff(cross)[:, None] * np.arange(2, 15) // 16
    x = lines[:, None, None]
    center = pixels[samples, x].astype(np.int16)
    before = pixels[samples, np.maximum(x - 3, 0)]
    after = pixels[samples, np.minimum(x + 3, pixels.shape[1] - 1)]
    # 交点本身可能只有横线。检查两交点之间整条边最浅的像素，不能跨过字形两端的白缝。
    strips = pixels[cross[0] : cross[-1], lines].T
    lightest = np.maximum.reduceat(strips, cross[:-1] - cross[0], axis=1)
    # 紧贴边线的文字可能挡住一侧的底色。
    ink = lightest[:, :, None].astype(np.int16) + 6 <= np.maximum(before, after)
    solid = (np.abs(np.diff(center, axis=2)) <= 2).sum(axis=2) >= 10
    return solid & (ink.sum(axis=2) >= 9)


def _tiles(horizontal, vertical, xs, ys, cancelled):
    tiles = {}
    for r, top in enumerate(horizontal[:-1]):
        if cancelled():
            return {}
        for c, edge in enumerate(top):
            if not edge or not vertical[c][r]:
                continue
            # 从左上角沿两条边找到对边。缺边必须形成完整矩形才能认作合并格。
            right, bottom = c + 1, r + 1
            while right < len(xs) and not vertical[right][r]:
                right += 1
            while bottom < len(ys) and not horizontal[bottom][c]:
                bottom += 1
            if right == len(xs) or bottom == len(ys):
                continue
            if xs[right] - xs[c] < 12 or ys[bottom] - ys[r] < 9:
                continue
            if right > c + 1 or bottom > r + 1:
                if not (
                    all(top[c:right])
                    and all(horizontal[bottom][c:right])
                    and all(vertical[c][r:bottom])
                    and all(vertical[right][r:bottom])
                ):
                    continue
                # 扫描线残缺（None）和确实没有分隔线（False）不同，前者不能合并。
                if any(edge is not False for row in horizontal[r + 1 : bottom] for edge in row[c:right]) or any(
                    edge is not False for col in vertical[c + 1 : right] for edge in col[r:bottom]
                ):
                    continue
            cell = QRect(xs[c] + 1, ys[r] + 1, xs[right] - xs[c], ys[bottom] - ys[r])
            for y in range(r, bottom):
                for x in range(c, right):
                    tiles[y, x] = cell
    return tiles


def visual_grids(image, origin, window, cancelled=lambda: False):
    """只保留共享边线的二维连通表格。相互隔开的网页卡片不能连成表。"""
    return _scan(image, origin, window, cancelled, _exact_grids)


def local_grids(image, origin, window, cancelled=lambda: False):
    """仅在指针附近复核扫描表格，保留原来的四边、合并及连通性约束。"""
    return _scan(image, origin, window, cancelled, _scanned_grids)


def _scan(image, origin, window, cancelled, detect):
    region = QRect(origin, image.size()).intersected(window)
    if region.width() < 36 or region.height() < 27 or cancelled():
        return ()
    local = region.translated(-origin)
    if image.depth() != 32:
        image = image.convertToFormat(QImage.Format_RGB32)
    pixels = _pixels(image)[local.top() : local.bottom() + 1, local.left() : local.right() + 1]
    return detect(pixels, region, cancelled)


def _exact_grids(pixels, region, cancelled):
    grids = _connected_grids(pixels, region, cancelled)
    if not grids and not cancelled() and np.median(pixels[::16, ::16]) < 128:
        return _connected_grids(255 - pixels, region, cancelled)
    return grids


def _connected_grids(pixels, region, cancelled):
    xs = _lines(pixels, 7)
    if cancelled() or len(xs) < 4 or len(xs) > region.width() // 12 + 1:
        return ()
    ys = _lines(pixels.T, 13)
    if cancelled() or len(ys) < 3 or len(ys) > region.height() // 9 + 1:
        return ()
    vertical = _edges(pixels, xs, ys)
    horizontal = _edges(pixels.T, ys, xs)
    # 横竖线必须在交点处相接，排除列表中间留白的分隔条和独立面板。
    x, y = xs[None, :], ys[:, None]
    background = np.maximum.reduce(
        [
            pixels[np.clip(y + dy, 0, pixels.shape[0] - 1), np.clip(x + dx, 0, pixels.shape[1] - 1)]
            for dx in (-3, 3)
            for dy in (-3, 3)
        ]
    )
    joints = pixels[y, x].astype(np.int16) + 6 <= background
    horizontal &= joints[:, 1:] & joints[:, :-1]
    vertical &= (joints[1:] & joints[:-1]).T
    return _components(horizontal.tolist(), vertical.tolist(), xs, ys, region, cancelled)


def _scan_lines(mask, minimum, spacing):
    import cv2

    # 去掉短笔画后按投影聚簇；轻微倾斜的长线会落在相邻两三列。
    strokes = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((13, 1), np.uint8))
    projection = cv2.reduce(strokes, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
    active = projection >= max(13, projection.max() // 6)
    starts, ends = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2).T
    lines = (starts + ends - 1) // 2
    support = np.cumsum(np.r_[0, projection])
    lines = lines[(support[ends] - support[starts] >= minimum) & (ends - starts <= 5)]
    # 重复文字的竖笔可能很粗，不能把同一行里的多个墨点当作多行支持。
    bands = cv2.dilate(strokes, np.ones((1, 3), np.uint8))
    lengths = bands[:, lines].sum(axis=0)
    if len(lines) < 3:
        return lines, bands
    keep = lengths * 2 >= np.partition(lengths, -3)[-3]
    # 不足一格宽的贴边笔画只在明显短于邻线时剔除，等强双线不强行拼格。
    near = np.diff(lines) < spacing
    keep[1:] &= ~near | (lengths[1:] * 3 >= lengths[:-1] * 2)
    keep[:-1] &= ~near | (lengths[:-1] * 3 >= lengths[1:] * 2)
    return lines[keep], bands


def _scan_edges(strokes, lines, cross):
    bands = strokes[cross[0] : cross[-1] + 1, lines].T
    indices = cross - cross[0]
    coverage = np.add.reduceat(bands[:, :-1], indices[:-1], axis=1) / np.diff(cross)
    # 两端必须接到交点，不能把相邻卡片的留白当扫描断线补齐。
    starts = np.maximum(bands[:, indices[:-1]], bands[:, indices[:-1] + 1])
    ends = np.maximum(bands[:, indices[1:]], bands[:, indices[1:] - 1])
    solid = (coverage >= .88) & (ends != 0) & (starts != 0)
    edges = solid.astype(object)
    edges[~solid & (coverage > .12)] = None
    return edges.tolist()


def _scanned_grids(pixels, region, cancelled):
    import cv2

    background = np.median(pixels[::12, ::12])
    mask = pixels < background - 36 if background >= 128 else pixels > background + 36
    grids = _grids_from_mask(mask, region, cancelled)
    if grids or cancelled():
        return grids
    # 淡墨和纸面阴影用附近底色复核。低对比度下不接受两行特例或零星闭合框。
    paper = cv2.blur(pixels, (17, 17))
    contrast = cv2.subtract(paper, pixels) if background >= 128 else cv2.subtract(pixels, paper)
    # 顺着线条降噪，横竖分别处理，避免把细线与两侧的纸面一起抹平。
    strokes = cv2.max(cv2.blur(contrast, (1, 5)), cv2.blur(contrast, (5, 1)))
    # 原图也须有墨迹，否则滤波会把未相接的线段延长到交点。
    faint = _grids_from_mask((strokes >= 7) & (contrast >= 4), region, cancelled)
    return tuple(grid for grid in faint if len(grid) >= 9 and len({cell.top() for cell in grid}) >= 3)


def _grids_from_mask(mask, region, cancelled):
    if not mask.any():
        return ()
    xs, vertical = _scan_lines(mask.view(np.uint8), min(96, max(40, region.height() // 5)), 12)
    if cancelled() or not 4 <= len(xs) <= region.width() // 12 + 1:
        return ()
    ys, horizontal = _scan_lines(mask.T.view(np.uint8), min(150, max(60, region.width() // 5)), 9)
    if cancelled() or not 3 <= len(ys) <= region.height() // 9 + 1:
        return ()
    return _components(_scan_edges(horizontal, ys, xs), _scan_edges(vertical, xs, ys), xs, ys, region, cancelled)


def _components(horizontal, vertical, xs, ys, region, cancelled):
    tiles = _tiles(
        horizontal,
        vertical,
        (xs + region.x()).tolist(),
        (ys + region.y()).tolist(),
        cancelled,
    )
    grids = []
    while tiles:
        pending = [next(iter(tiles))]
        cells = {}
        while pending:
            if cancelled():
                return ()
            r, c = pending.pop()
            cell = tiles.pop((r, c), None)
            if cell is None:
                continue
            cells[cell.topLeft()] = cell
            pending.extend(((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)))
        if len(cells) < 6 or len({p.x() for p in cells}) < 3:
            continue
        rows = {p.y() for p in cells}
        if len(rows) >= 3 or len(rows) == 2 and _paired_rows(cells.values()):
            grids.append(tuple(cells.values()))
    return tuple(grids)


def _paired_rows(cells):
    # 两行特例须上下完全共边、列一一对齐，排除窄标签条和残缺的半行。
    first = min(cell.top() for cell in cells)
    upper = {(r.left(), r.right(), r.bottom() + 1) for r in cells if r.top() == first}
    lower = {(r.left(), r.right(), r.top()) for r in cells if r.top() != first}
    return upper == lower and all(r.width() >= 24 and r.height() >= 24 for r in cells)


def _outer_edge(pixels, edge, direction, dark):
    # 从预计线位往外最多两像素，只有大半条边都比外侧底色深才扩，避免吃进邻格文字。
    limit = pixels.shape[1] - 1
    outside = edge + direction * 3
    if not 0 <= outside <= limit:
        # 紧贴屏幕末端时没有外侧底色，用格内底色比对，末像素也可作为框线。
        outside = min(max(edge - direction * 3, 0), limit)
    result = max(0, edge - 1) if direction < 0 else edge
    for distance in (1, 2):
        x = edge + direction * distance
        if not 0 <= x <= limit:
            break
        contrast = pixels[:, x].astype(np.int16) - pixels[:, outside]
        ink = contrast >= 6 if dark else contrast <= -6
        if np.count_nonzero(ink) * 2 <= len(pixels):
            break
        result = x
    return result


def cell_pixels(frame, rect):
    """Excel 左、上细线在原框外一像素，右、下细线已在框内。再按实际线宽补齐粗线。"""
    origin = frame.physical_origin
    image = _image(frame)
    area = rect.translated(-origin).intersected(image.rect())
    pixels = _pixels(image)
    rows = pixels[area.top() : area.bottom() + 1]
    cols = pixels.T[area.left() : area.right() + 1]
    # 邻格文字可能占满一列；按本格底色判极性，仅反相边缘局部。
    dark = np.median(rows[::4, area.left() : area.right() + 1 : 4]) < 128
    # 跨屏的内部拼缝不是单元格边线。
    local = rect.translated(-origin)
    if area.left() == local.left():
        area.setLeft(_outer_edge(rows, area.left(), -1, dark))
    if area.right() == local.right():
        area.setRight(_outer_edge(rows, area.right(), 1, dark))
    if area.top() == local.top():
        area.setTop(_outer_edge(cols, area.top(), -1, dark))
    if area.bottom() == local.bottom():
        area.setBottom(_outer_edge(cols, area.bottom(), 1, dark))
    return area.translated(origin)
