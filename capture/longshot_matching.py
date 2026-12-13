"""按物理像素确认长截图重叠；指纹仅筛候选，不代替最终像素核对。"""

from typing import NamedTuple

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
    height = min(stitched.height(), new.height()) - header - footer
    if stitched.width() != new.width() or height <= 0:
        return 0
    tail = stitched.copy(0, stitched.height() - footer - height, stitched.width(), height)
    source_image, source = _pixels(tail)
    target_image, target = _pixels(new)
    cut = _matching_rows(source, target[header:header + height], strip_h)
    return cut + header if cut else 0


def _matching_rows(source, target, strip_h):
    """正值为唯一交叠行数，None 表示没有证据，0 表示多个位置均可匹配。"""
    band = min(strip_h, max(4, len(source) // 4))
    if len(source) < band:
        return None
    source_keys, target_keys = _row_keys(source), _row_keys(target)
    positions = _anchor_positions(target_keys, source_keys[-band:])
    match = None
    for position in positions:
        cut = int(position) + band
        if not np.array_equal(source_keys[-cut:], target_keys[:cut]):
            continue
        overlap = source[-cut:]
        if not _has_position_detail(overlap, source_keys[-cut:]) or not np.array_equal(overlap, target[:cut]):
            continue
        if match:
            return 0
        match = cut
    return match


class Motion(NamedTuple):
    """同一段正文的对应区间：新帧 [first, last) 对应旧帧加 delta，吸顶底行除外。"""

    delta: int
    first: int
    last: int
    header: int = 0
    footer: int = 0

    @property
    def overlap(self):
        return self.last - self.first

    @property
    def bounds(self):
        # 两帧对应区间的外沿给出可见正文边界，不能把位移本身当作固定栏。
        return self.first + min(0, self.delta), self.last + max(0, self.delta)


def _rows_agree(a, b):
    # 短交叠里的整组不同数字不能被大片相同文字稀释。先按列抽样，最终核对每个像素。
    return np.all(np.abs(_gray_rows(a) - _gray_rows(b)) <= _GRAY_TOLERANCE, axis=1)


def history_agrees(saved, current):
    saved_image, a = _pixels(saved)
    current_image, b = _pixels(current)
    return _agree(a, b)


def _offsets(source, target, keys):
    # 有效交叠至少含四种行。取其中较少见的一行，避免白底列表每个空行都参与全图核对。
    _, indices, counts = np.unique(keys, axis=0, return_index=True, return_counts=True)
    if len(indices) < 4:
        return []
    first = np.argsort(indices)[:4]
    i = indices[first[np.argmin(counts[first])]]
    step = max(1, source.shape[1] // 160)
    return np.flatnonzero(_rows_agree(source[i:, ::step], target[i:i + 1, ::step])).tolist()


def _agree(a, b):
    # 不同像素可能恰好产生相同的行键，核对时直接按原像素找需要容差验证的行。
    for i in np.flatnonzero(np.any(a != b, axis=1)):
        if not _rows_agree(a[i:i + 1], b[i:i + 1])[0]:
            return False
    return True


def _visible_rows(left, right, delta, start, end, header, footer):
    if not header and not footer:
        return slice(left + delta, right + delta), slice(left, right)
    # 两帧任一端被固定控件遮住的行，都不能参与平移核对。
    rows = np.arange(left, right)
    visible = np.ones(len(rows), dtype=bool)
    for k in (rows, rows + delta):
        visible &= ((k < start) | (k >= start + header)) & ((k < end - footer) | (k >= end))
    dst = rows[visible]
    return dst + delta, dst


def context_agrees(previous, new, start, rows, delta, motion):
    """只排除明确矛盾。即使不足以提名，也可按假定位核对；没有交集时不否决。"""
    lo, hi = motion.bounds
    left, right = lo + max(0, -delta), hi - max(0, delta)
    if left >= right:
        return True
    src, dst = _visible_rows(left, right, delta, start, start + rows, motion.header, motion.footer)
    previous_image, a = _pixels(previous)
    new_image, b = _pixels(new)
    return _agree(a[src], b[dst])


def _edge_copies(a, b, motion):
    # 跳过中间样本时，另一段复制可能只露出边缘。沿列也有细节的重复块可以否决，
    # 但不能提名写入。只查更远且交叠短于位移的部分，空白、横线或静止竖边不算。
    lo, hi = motion.bounds
    if not np.any(b[lo, 1:] != b[lo, :-1]) or not np.any(a[hi - 1, 1:] != a[hi - 1, :-1]):
        return
    edge = max(lo + motion.delta, (lo + hi) // 2) + 1
    step = max(1, a.shape[1] // 160)
    for offset in np.flatnonzero(_rows_agree(a[edge:hi, ::step], b[lo:lo + 1, ::step])):
        i = edge + int(offset)
        block = a[i:hi]
        if _agree(block, b[lo:lo + len(block)]) and _has_position_detail(block.T, _row_keys(block.T)):
            yield Motion(i - lo, lo, lo + len(block))


def context_matches(previous, new, start, rows):
    """给出所有可解释活动正文的位置，保留反向、跨框以及短交叠的竞争位置。"""
    previous_image, a = _pixels(previous)
    new_image, b = _pixels(new)
    moving = np.any(a != b, axis=1)
    changed = np.flatnonzero(moving)
    end = start + rows
    if not len(changed):
        return [Motion(0, 0, len(a))]
    # 固定栏上的局部噪声与平移残差采用同一判据。
    for edge in (changed[changed < start], changed[changed >= end][::-1]):
        for i in edge:
            if not _rows_agree(a[i:i + 1], b[i:i + 1])[0]:
                break
            moving[i] = False
    changed = np.flatnonzero(moving)
    first = int(changed.min(initial=start))
    last = int(changed.max(initial=end - 1)) + 1
    same = not moving[start:end].any()
    if same and (first == start or last == end):
        return [Motion(0, 0, len(a))]
    ka, kb = _row_keys(a), _row_keys(b)

    def candidates(lo, hi, header=0, footer=0):
        # 固定栏遮住首行时，从未被遮住的选区正文提名，再按两帧可见范围核对。
        anchor = slice(start + header, end - footer) if header or footer else slice(lo, hi)
        x, y = a[anchor], b[anchor]
        shifts = set(_offsets(x, y, kb[anchor])) | {-s for s in _offsets(y, x, ka[anchor])}
        result = []
        for d in sorted(shifts):
            left, right = lo + max(0, -d), hi - max(0, d)
            if right - left < 4 or d == 0:
                continue
            src, dst = _visible_rows(left, right, d, start, end, header, footer)
            if (_agree(a[src], b[dst])
                    and _has_position_detail(b[dst], kb[dst]) and _has_position_detail(a[src], ka[src])):
                result.append(Motion(d, left, right, header, footer))
        return result

    matches = candidates(first, last)
    if first or last < len(a):
        # 列表边缘相同的字形和空行也可能随正文滚动，只按已提名的位移延展至首个冲突。
        for i, m in enumerate(matches):
            d = abs(m.delta)
            x, y = (a, b) if m.delta > 0 else (b, a)
            lo, hi = first, last
            if first:
                edge = y[:first]
                different = np.any(x[d:first + d] != edge, axis=1)
                if _has_position_detail(edge, (kb if m.delta > 0 else ka)[:first]):
                    different |= moving[d:first + d]
                lo = int(np.flatnonzero(different).max(initial=-1)) + 1
            if last < len(a):
                edge = x[last:]
                different = np.any(edge != y[last - d:len(a) - d], axis=1)
                if _has_position_detail(edge, (ka if m.delta > 0 else kb)[last:]):
                    different |= moving[last - d:len(a) - d]
                hi += int(np.flatnonzero(different).min(initial=len(a) - last))
            matches[i] = Motion(m.delta, lo + max(0, -m.delta), hi - max(0, m.delta))
    if same:
        # 仅框外独立变化不能拖动选区。重复正文必须在两侧都有连续的随动细节。
        matches = [m for m in matches
                   if _has_position_detail(b[m.first:m.last], kb[m.first:m.last])
                   and _has_position_detail(b[first:start], kb[first:start])
                   and _has_position_detail(a[end:last], ka[end:last])]
        # 两侧紧邻正文的像素都变了，框内重复不能单独证明仍在原位。
        if matches or (moving[start - 1] and moving[end]):
            return matches
        return [Motion(0, 0, len(a))]
    if not matches:
        # 时钟等动画可能打断固定栏，先检查紧邻选区的一侧是否仍然静止。
        if first < start and not moving[start - 1]:
            matches = candidates(start, last)
        if last > end and not moving[end]:
            matches += candidates(first, end)
    if not matches:
        inner = np.flatnonzero(moving[start:end])
        header, footer = int(inner[0]), rows - 1 - int(inner[-1])
        if header or footer:
            matches = candidates(first, last, header, footer)
    if matches and all(m.last <= start and m.first + m.delta >= end for m in matches):
        # 两端孤立图案相等时，查找是否另有穿过选区两界的连续正文，不能只取框内短重复块。
        cut = _matching_rows(a[start:end], b[start:end], 24)
        if cut:
            d = rows - cut
            mismatch = np.flatnonzero(np.any(ka[d:] != kb[:len(a) - d], axis=1))
            left = int(mismatch[mismatch < start].max(initial=-1)) + 1
            right = int(mismatch[mismatch >= end - d].min(initial=len(a) - d))
            if left < start and right > end - d and right - left >= rows:
                if np.array_equal(a[left + d:right + d], b[left:right]):
                    return [Motion(d, left, right)]
    if len(matches) == 1 and matches[0].delta > 0 and not (matches[0].header or matches[0].footer):
        matches.extend(_edge_copies(a, b, matches[0]))
    return matches


def find_context_shift(previous: QPixmap, new: QPixmap, start: int, rows: int) -> int | None:
    """两帧的正向候选值。是否足以交付还要结合视口、历史及中间位置确认。"""
    matches = context_matches(previous, new, start, rows)
    if not matches:
        # 无完整候选时，已存在的局部解不能被调用方当作独立的接缝。
        _, a = _pixels(previous)
        image, b = _pixels(new)
        end = start + rows
        if any(_matching_rows(a[i:j], b[i:j], 24) for i, j in ((start, end), (0, end), (start, len(a)))):
            return 0
        return None
    # 此接口只报告足以提名的正向位移，短竞争位置仍保留给最终裁决。
    matches = [m for m in matches if m.overlap >= min(24, rows) or abs(m.delta) <= rows]
    if len(matches) != 1:
        return 0
    m = matches[0]
    if m.first and m.last + m.delta < previous.height():
        _, a = _pixels(previous)
        image, b = _pixels(new)
        if np.any(a[:m.first] != b[:m.first]) and np.any(a[m.last + m.delta:] != b[m.last + m.delta:]):
            return None
    if not 0 < m.delta <= rows:
        return 0
    if m.overlap < m.delta:
        if m.first >= start or m.last + m.delta <= start + rows:
            return 0
        inner = find_overlap(previous.copy(0, start, previous.width(), rows), new.copy(0, start, new.width(), rows))
        if not inner or inner != rows - m.delta:
            return 0
    return m.delta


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
    return _gray_rows(pixels)


def _gray_rows(pixels):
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
