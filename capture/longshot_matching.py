"""按物理像素确认长截图重叠；指纹仅筛候选，不代替最终像素核对。"""

import numpy as np
from PySide6.QtGui import QImage, QPixmap


def _pixels(pixmap):
    image = pixmap.toImage().convertToFormat(QImage.Format_RGB32)
    pixels = np.frombuffer(image.constBits(), dtype=np.uint32).reshape(
        image.height(), image.bytesPerLine() // 4)[:, :image.width()]
    return image, pixels


def _row_keys(pixels):
    # 全行总和加带位置的抽样，快速排除白底相似文字；碰撞仍由原像素确认。
    sparse = pixels[:, ::max(1, pixels.shape[1] // 160)]
    weights = np.arange(1, sparse.shape[1] + 1, dtype=np.uint64)
    return np.column_stack((pixels.sum(axis=1, dtype=np.uint64),
                            (sparse * weights).sum(axis=1, dtype=np.uint64)))


def _anchor_positions(source_keys, anchor):
    windows = np.lib.stride_tricks.sliding_window_view(source_keys, len(anchor), axis=0)
    return np.flatnonzero(np.all(windows == anchor.T, axis=(1, 2)))


def _has_position_detail(pixels, keys):
    # 纯色、单根分隔线和纵向静态边框不足以证明滚动位置。
    return len(np.unique(keys, axis=0)) >= 4 and bool(np.any(pixels[:, 1:] != pixels[:, :-1]))


def find_overlap(stitched: QPixmap, new: QPixmap, strip_h: int = 24, *, header=0, footer=0) -> int:
    """返回唯一重叠高度；动态像素或重复位置无法确认时返回 0。"""
    return _unique_overlap(stitched, new, strip_h, header, footer) or 0


def _unique_overlap(stitched, new, strip_h, header, footer):
    height = min(stitched.height(), new.height()) - header - footer
    if stitched.width() != new.width() or height <= 0:
        return 0
    tail = stitched.copy(0, stitched.height() - footer - height, stitched.width(), height)
    source_image, source = _pixels(tail)
    target_image, target = _pixels(new)
    cut = _matching_rows(source, target[header:header + height], strip_h)
    return cut + header if cut else cut


def _matching_rows(source, target, strip_h, outside=0):
    """正值为唯一交叠行数，None 表示没有证据，0 表示多个位置均可匹配。"""
    band = min(strip_h, max(4, len(source) // 4))
    if len(source) < band:
        return None
    source_keys, target_keys = _row_keys(source), _row_keys(target)
    positions = _anchor_positions(target_keys, source_keys[-band:])
    match = None
    for position in positions:
        cut = int(position) + band
        # 两帧的交叠都完全落在框外时，无法证明框内正文的位移。
        if cut <= outside or not np.array_equal(source_keys[-cut:], target_keys[:cut]):
            continue
        overlap = source[-cut:]
        if not _has_position_detail(overlap, source_keys[-cut:]) or not np.array_equal(overlap, target[:cut]):
            continue
        if match:
            return 0
        match = cut
    return match


def find_context_shift(previous: QPixmap, new: QPixmap, start: int, rows: int) -> int | None:
    """None 允许退回框内匹配，0 表示重复位置或缺行，禁止猜测。"""
    # 两端独立剔除原地不动的栏。保留全部连续正文，缩到固定宽度会漏掉大步幅的真重叠。
    previous_image, a = _pixels(previous)
    new_image, b = _pixels(new)
    moving = np.any(a != b, axis=1)
    changed = np.flatnonzero(moving)
    if not len(changed):
        return 0
    end = start + rows
    first = min(start, int(changed[0]))
    last = max(end, int(changed[-1]) + 1)
    clipped = first > 0 or last < len(a)

    def match(lo, hi):
        # 剔除固定栏后，即使交叠恰好只在两侧正文中，也能揭示跨框缺行。
        outside = 0 if clipped else min(start - lo, hi - end)
        overlap = _matching_rows(a[lo:hi], b[lo:hi], 24, outside=outside)
        if not overlap:
            return overlap
        shift = hi - lo - overlap
        if shift > rows:
            return 0
        # 固定栏截短了参考带，若交叠不足一框，孤立的重复块就能覆盖全部证据。
        # 此时还须由框内正文独立确认，不能仅凭框外纹理推断两帧相接。
        if clipped and overlap < rows:
            # 一端没有任何旁证时，若新增部分长过全部交叠，只凭单端重复块无法确认跨越的区间。
            if (lo == start or hi == end) and overlap < shift:
                return 0
            inner = _matching_rows(a[start:end], b[start:end], 24)
            if not inner or inner != rows - shift:
                return 0
        return shift

    shift = match(first, last)
    if shift is None and first < start and last > end:
        # 固定栏可能有局部动画。两侧分别连同框内核对，有冲突时不选边。
        above, below = match(first, end), match(start, last)
        if above is not None and below is not None:
            return above if above == below else 0
        # 只有紧邻选区的行静止时，才可把这一侧当成带动画的固定栏忽略。
        if above is not None:
            return 0 if moving[end] else above
        if below is not None:
            return 0 if moving[start - 1] else below
    # 剩余正文与框内的局部匹配相矛盾时，不能再绕过参考带按该局部匹配追加。
    if clipped and shift is None and (first < start or last > end):
        return 0
    return shift


def find_viewport_end(stitched: QPixmap, frame: QPixmap, *, header=0, footer=0) -> int:
    """滚动内容在历史中唯一逐像素定位，返回包含固定栏的视口末端坐标。"""
    rows = frame.height() - header - footer
    if stitched.width() != frame.width() or stitched.height() < frame.height() or rows < 4:
        return 0
    source_image, source = _pixels(stitched)
    target_image, target = _pixels(frame)
    # 中间视口的固定栏已从成图移除，定位只比较滚动内容，坐标仍保留原始视口的边距。
    source = source[header:stitched.height() - footer]
    target = target[header:frame.height() - footer]
    source_keys, target_keys = _row_keys(source), _row_keys(target)
    if not _has_position_detail(target, target_keys):
        return 0
    band = min(24, rows)
    positions = _anchor_positions(source_keys[rows - band:], target_keys[-band:])
    match = 0
    for position in positions:
        start = int(position)
        if not np.array_equal(source_keys[start:start + rows], target_keys):
            continue
        if not np.array_equal(source[start:start + rows], target):
            continue
        if match:
            return 0
        match = start + rows + header + footer
    return match


# ---------- 容差匹配（精确重叠找不到时的后备） ----------
# 参考成熟截图工具的位移评分：灰度差 >10 记为不一致，只统计有细节的像素，
# 取不一致比例最小的位移；位移超过 2/3 帧视为不可信。这里还要求
# 最优位移唯一，重复内容宁可不拼也不重复（反向滚动时容易出现行号回跳）。
_GRAY_TOLERANCE = 10
_MAX_ERROR = 0.1
_AMBIGUOUS_MARGIN = 0.05
_MIN_DETAIL = 200


def _gray(pixmap):
    _image, pixels = _pixels(pixmap)
    r, g, b = (pixels >> 16) & 0xff, (pixels >> 8) & 0xff, pixels & 0xff
    return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.int16)


def _static_rows(a, b, limit):
    """两帧逐行比较：返回顶部、底部原地不动的行数（吸顶栏、底部工具栏），各不超过 limit。"""
    still = np.all(np.abs(a - b) <= _GRAY_TOLERANCE, axis=1)
    top = int(np.argmin(still)) if not still.all() else len(still)
    bottom = int(np.argmin(still[::-1])) if not still.all() else len(still)
    return min(top, limit), min(bottom, limit)


def _error(a, b):
    detail = (np.abs(np.diff(a, axis=1, prepend=a[:, :1])) > _GRAY_TOLERANCE) | \
             (np.abs(np.diff(b, axis=1, prepend=b[:, :1])) > _GRAY_TOLERANCE)
    count = int(detail.sum())
    if count < _MIN_DETAIL:
        return 1.0
    return float((np.abs(a - b)[detail] > _GRAY_TOLERANCE).sum()) / count


def find_shift(previous: QPixmap, new: QPixmap):
    """向前滚动的容差定位，返回 (cut, header, footer)：new[cut:] 是新内容（含底栏），
    已拼接结果需先去掉末尾 footer 行旧底栏；无法唯一确认时返回 (0, 0, 0)。"""
    if previous.size() != new.size():
        return 0, 0, 0
    a, b = _gray(previous), _gray(new)
    height = a.shape[0]
    top, bottom = _static_rows(a, b, height // 3)
    rows = height - top - bottom
    if rows < 16:
        return 0, 0, 0
    # 先用抽样列的逐行均值粗筛位移，再在抽样列上算误差，最后全分辨率确认。
    step = max(1, a.shape[1] // 256)
    sa, sb = a[top:height - bottom, ::step], b[top:height - bottom, ::step]
    profile_a, profile_b = sa.mean(axis=1), sb.mean(axis=1)
    limit = rows * 2 // 3
    distances = np.array([np.mean((profile_a[s:] - profile_b[:rows - s]) ** 2) for s in range(1, limit + 1)])
    candidates = np.argsort(distances)[:16] + 1
    scored = sorted((_error(sa[s:], sb[:rows - s]), int(s)) for s in candidates)
    best_error, shift = scored[0]
    rivals = [error for error, s in scored[1:] if abs(s - shift) > 2]
    if best_error > _MAX_ERROR or (rivals and rivals[0] < best_error + _AMBIGUOUS_MARGIN):
        return 0, 0, 0
    full_a, full_b = a[top:height - bottom], b[top:height - bottom]
    if _error(full_a[shift:], full_b[:rows - shift]) > _MAX_ERROR:
        return 0, 0, 0
    return height - bottom - shift, top, bottom
