"""按物理像素确认长截图重叠；指纹仅筛候选，不代替最终像素核对。"""

from typing import NamedTuple

import numpy as np
from PySide6.QtGui import QImage, QPixmap

# 两个以上可信位置是停止注入的证据，不能和暂时没找到交叠混为一谈。
AMBIGUOUS = object()


def _pixels(pixmap):
    image = pixmap if isinstance(pixmap, QImage) else pixmap.toImage()
    image = image.convertToFormat(QImage.Format_RGB32)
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


def find_overlap(stitched: QPixmap, new: QPixmap, strip_h: int = 24, *, header=0, footer=0, veto=False) -> int:
    """返回唯一重叠高度；只作反向否决时，任一精确副本均可构成冲突。"""
    cut = overlap_candidate(stitched, new, strip_h, header=header, footer=footer, veto=veto)
    return 0 if cut is AMBIGUOUS else cut


def overlap_candidate(stitched, new, strip_h=24, *, header=0, footer=0, veto=False):
    height = min(stitched.height(), new.height()) - header - footer
    if stitched.width() != new.width() or height <= 0:
        return 0
    tail = stitched.copy(0, stitched.height() - footer - height, stitched.width(), height)
    source_image, source = _pixels(tail)
    target_image, target = _pixels(new)
    cut = _matching_rows(source, target[header:header + height], strip_h, veto=veto)
    if cut == 0:
        return AMBIGUOUS
    return cut + header if cut else 0


def _matching_rows(source, target, strip_h, *, veto=False):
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
        if veto:
            return cut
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


def history_agrees(saved, current, previous, frame):
    saved_image, a = _pixels(saved)
    current_image, b = _pixels(current)
    return _consistent(a, b, previous, frame)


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
    return _consistent(a[src], b[dst], previous, new)


def context_repeats(sample, start, rows, period, motion, *, nominated):
    """周期副本必须有重复的正文，不能只靠大片留白通过局部容差。"""
    lo, hi = motion.bounds
    src, dst = _visible_rows(lo, hi - period, period, start, start + rows, motion.header, motion.footer)
    image, pixels = _pixels(sample)
    a, b = pixels[src], pixels[dst]
    # 旧参考可能把副本当成固定区。即使未提名，逐像素相符且两侧都有定位细节就足以停拼。
    aligned = _agree(a, b)
    if aligned and _has_position_detail(a, _row_keys(a)) and _has_position_detail(b, _row_keys(b)):
        return True
    if not aligned and not nominated:
        return False
    # 先沿滚动方向差分，再对比横向边缘，让贯穿整列的竖线和纯横线都不计票。
    gray = _interior(_gray_rows(pixels))
    x, y = np.diff(gray[src], axis=0), np.diff(gray[dst], axis=0)
    return _shared_detail(x, y, minimum=.5) and (aligned or _consistent(a, b, sample, sample))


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
    if not matches:
        # 仅在旧路径完全没有候选时投票；不能用容差结果覆盖竞争位置。
        gray_a, gray_b = _gray_rows(a), _gray_rows(b)
        motion = _voted_motion(gray_a[start:end], gray_b[start:end])
        if motion and motion is not AMBIGUOUS:
            d, _, _, header, footer = motion
            # 滚动条也可能贯穿框外参考带，不能据此把静止的桌面当作滚动正文。
            active = _moving_rows(_interior(gray_a), _interior(gray_b))
            lo = int(active.min(initial=start))
            hi = int(active.max(initial=end - 1)) + 1
            left, right = lo + max(0, -d), hi - max(0, d)
            src, dst = _visible_rows(left, right, d, start, end, header, footer)
            if len(overlap := a[src]) > 0 and _consistent(overlap, b[dst], previous, new):
                matches = [Motion(d, left, right, header, footer)]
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
_GRAY_TOLERANCE = 10


def _gray(pixmap):
    _image, pixels = _pixels(pixmap)
    return _gray_rows(pixels)


def _gray_rows(pixels):
    r, g, b = (pixels >> 16) & 0xff, (pixels >> 8) & 0xff, pixels & 0xff
    return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.int16)


def quiet_frame(previous, current, horizontal=False):
    """只判断静止度，不作为历史定位或补尾凭证。局部闪烁不应无限延长采样。"""
    old, a = _pixels(previous)
    new, b = _pixels(current)
    if horizontal:
        a, b = a.T, b.T
    a, b = _interior(a), _interior(b)
    step = max(1, a.shape[1] // 320)
    delta = np.abs(_gray_rows(a[:, ::step]) - _gray_rows(b[:, ::step]))
    diff = delta > 6
    if diff.mean() >= .05 or np.mean(diff.mean(axis=1) > .015) >= .20:
        return False
    # 白纸上分散的几行字也会滚动。单个插入符或一处悬停没有这种空间分布。
    lines = np.flatnonzero((delta > 32).sum(axis=1) >= 4)
    return len(lines) < 6 or lines[-1] - lines[0] < len(delta) // 4


def _interior(gray):
    # 竖向滚动条（横向时图已旋转）不参与位移估计，也不裁掉输出边缘。
    inset = min(20, gray.shape[1] // 6)
    return gray[:, inset:gray.shape[1] - inset]


def _body_columns(a, b):
    # 同屏坐标下沿两侧找连续的静止列。只有成片的活动正文才能排除固定侧栏。
    active = np.flatnonzero(np.mean(np.abs(a - b) > _GRAY_TOLERANCE, axis=0) > .03)
    if len(active) < max(1, a.shape[1] // 3):
        return slice(None)
    return slice(active[0], active[-1] + 1)


def _moving_rows(a, b):
    # 插入符和抗锯齿微变不应截断固定栏。
    return np.flatnonzero(np.mean(np.abs(a - b) > _GRAY_TOLERANCE, axis=1) > .015)


def _fixed_edge(still, shifted):
    # 时钟可以覆盖一小片边缘。多数列原位不变、按正文平移反而冲突，才把连续边缘判成固定栏。
    fixed = (still & shifted).mean(axis=1) > .5
    return int(np.flatnonzero(~fixed).min(initial=len(fixed)))


def _shared_detail(a, b, *, minimum=.25):
    # 纯横线在横向没有梯度。按每行真实边缘的重合比例核对，留白不计票，局部大图只占所在行。
    left = np.diff(a, axis=1)
    right = np.diff(b, axis=1)
    detail = np.maximum(np.abs(left), np.abs(right))
    shared = (np.abs(left - right) <= detail // 2) & (detail > _GRAY_TOLERANCE)
    counts = (detail > _GRAY_TOLERANCE).sum(axis=1)
    supported = shared.sum(axis=1) / np.maximum(1, counts)
    return np.count_nonzero(supported >= minimum) >= max(4, np.count_nonzero(counts) // 3)


def _local_noise(a, b):
    residual = a - b
    diff = np.abs(residual) > _GRAY_TOLERANCE
    if diff.mean() < .085 and diff.mean(axis=1).max() < .80:
        return True
    # 悬停底色在同一行近似等量变化。扣除有限色差后仍整行冲突的内容必须拒绝。
    bias = np.median(residual[:, ::8], axis=1).clip(-32, 32).astype(np.int16)
    error = np.abs(residual - bias[:, None])
    if np.any((error > _GRAY_TOLERANCE).mean(axis=1) >= .80):
        return False
    # 截断单点损失，局部图片加载不能凭大色差否决其他条带的匹配。
    return np.clip(error - 5, 0, 32).mean() < 5


def _consistent(a, b, previous, current):
    if _agree(a, b):
        return True
    if len(a) < 24:
        return False
    x, y = _interior(_gray_rows(a)), _interior(_gray_rows(b))
    if _local_noise(x, y):
        return True
    # 对齐后的残差不能用来推断侧栏，否则会把真正冲突的文字裁掉。
    cols = _body_columns(_interior(_gray(previous)), _interior(_gray(current)))
    return cols != slice(None) and _local_noise(x[:, cols], y[:, cols])


def _features(gray):
    import cv2

    # 只在水平方向平滑和降采样，保留原生行坐标。梯度消除底色变化，灰度保留平滑卡片。
    image = cv2.GaussianBlur(gray.astype(np.float32), (5, 1), 1)
    if image.shape[1] > 384:
        image = cv2.resize(image, (384, len(gray)), interpolation=cv2.INTER_AREA)
    gradient = cv2.Sobel(image, cv2.CV_32F, 1, 0, ksize=1)
    return cv2.merge((image, gradient))


def _vote(a, b):
    """分散的纹理块独立定位；比较所有正反向峰值，不按位移大小打破平局。"""
    import cv2

    rows = len(a)
    band = max(4, min(32, rows // 10))
    source, target = _features(a), _features(b)
    # 横向各块独立计票，避免统一的币种、操作列或网格线替整行投票。
    shifts = np.arange(1 - rows, rows)
    votes = np.zeros_like(shifts)
    possible = np.zeros_like(shifts)
    bands = np.zeros_like(shifts)
    strength = np.zeros_like(shifts, dtype=float)
    for y in np.linspace(0, rows - band, 14, dtype=int):
        scores = []
        for strip, block in zip(np.array_split(source, 4, axis=1), np.array_split(target[y:y + band], 4, axis=1)):
            if block.shape[1] < 3 or np.std(np.diff(block, axis=0)) < 3 or block[:, :, 0].std() < 5:
                continue
            if not np.any(block[:, :, 1]):
                continue  # 同一根水平线横跨多个块，不能重复投票。
            # 同屏位置静止的栏和角标没有提名权，重复正文仍须检查其他所有位移。
            if np.mean(np.abs(strip[y:y + band] - block)) < 2:
                continue
            scores.append(cv2.matchTemplate(strip, block, cv2.TM_CCOEFF_NORMED)[:, 0])
        if scores:
            offset = rows - 1 - y
            region = slice(offset, offset + rows - band + 1)
            scores = np.asarray(scores)
            hits = scores >= np.maximum(.90, scores.max(axis=1, keepdims=True) - .02)
            possible[region] += len(scores)
            votes[region] += hits.sum(axis=0)
            bands[region] += hits.any(axis=0)
            strength[region] += np.where(hits, scores, 0).sum(axis=0)
    # 至少三票且来自不同高度。远端副本虽不可写入，仍能否决近处的假解。
    eligible = (votes >= 3) & (bands >= 2)
    confidence = np.where(eligible, votes / np.maximum(1, possible), 0)
    peak = confidence.max()
    if peak < .65:
        return None
    # 高 DPI 平滑边缘会让主峰附近几行同票，按相关度定位峰心，邻行不算独立竞争位置。
    tied = np.flatnonzero(confidence == peak)
    best = tied[np.argmax(strength[tied] / votes[tied])]
    if np.any((np.abs(shifts - shifts[best]) > 2) & (confidence >= peak - .15)):
        return AMBIGUOUS
    return int(shifts[best]) if abs(shifts[best]) <= rows * 2 // 3 else None


def _voted_motion(a, b):
    a, b = _interior(a), _interior(b)
    height = len(a)
    moving = _moving_rows(a, b)
    if not len(moving):
        return None
    top = min(int(moving[0]), height // 3)
    bottom = min(height - 1 - int(moving[-1]), height // 3)
    rows = height - top - bottom
    if rows < 24:
        return None
    shift = _vote(a[top:height - bottom], b[top:height - bottom])
    if shift is AMBIGUOUS:
        return AMBIGUOUS
    if not shift:
        return None
    # 静止也可能是页边留白。只有按实际位移对齐后发生冲突的边缘才视为固定栏。
    x, y = (a, b) if shift > 0 else (b, a)
    d = abs(shift)
    if top and y[:top].std() < 4 and not len(_moving_rows(x[d:d + top], y[:top])):
        top = 0
    if bottom and x[-bottom:].std() < 4 and not len(_moving_rows(x[-bottom:], y[height - bottom - d:height - d])):
        bottom = 0
    still = np.abs(x - y) <= _GRAY_TOLERANCE
    shifted = np.abs(x[d:] - y[:-d]) > _GRAY_TOLERANCE
    top = max(top, _fixed_edge(still[:-d], shifted))
    bottom = max(bottom, _fixed_edge(still[d:][::-1], shifted[::-1]))
    left, right = top + max(0, -shift), height - bottom - max(0, shift)
    if right - left < 4:
        return None
    # 顶底栏要按全幅占比判定。先裁成窄正文，会把底栏里的局部计数变化放大成整栏移动。
    cols = _body_columns(a[top:height - bottom], b[top:height - bottom])
    src, dst = a[left + shift:right + shift, cols], b[left:right, cols]
    if not _local_noise(src, dst) or not _shared_detail(src, dst):
        return None
    return Motion(shift, left, right, top, bottom)


def restore_overlays(out, previous, current, start, delta, header, cut):
    """仅在两帧都看得到的交集内，用新露出的原生像素替换旧悬浮块。"""
    old, a = _pixels(previous)
    new, b = _pixels(current)
    height, width = b.shape
    top, edge = header + delta, cut + delta
    if np.array_equal(a[top:edge], b[header:cut]):
        return
    import cv2

    # 静止块必须独立于栏、边框和大块纸面，且与随正文平移后的内容明显不同。
    before = a[top:edge].view(np.uint8).reshape(-1, width, 4)
    after = b.view(np.uint8).reshape(height, width, 4)
    still = cv2.inRange(cv2.absdiff(before, after[top:edge]), (0,) * 4, (8,) * 4)
    # 白底上静止的图标会与整片纸面连通，用已配准正文的残差分开两者。
    changed = ~cv2.inRange(cv2.absdiff(before, after[header:cut]), (0,) * 4, (10,) * 4)
    # 小步时残差只剩两弯月牙，下缘还可能越过接缝。膨胀只用于连通轮廓，写回仍按原残差。
    residual = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    mask = cv2.dilate(residual, np.ones((7, 7), np.uint8)) & still
    core = cv2.erode(mask, np.ones((3, 3), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    for idx in np.unique(labels[core != 0]):
        x, y, w, h, size = stats[idx]
        if (min(w, h) < 12 or max(w, h) > min(width, height) // 3
                or x == 0 or y == 0 or x + w >= width or size < w * h // 4):
            continue
        region = np.s_[y:y + h, x:x + w]
        block = (labels[region] == idx) & (residual[region] != 0)
        row, col = top + y, slice(x, x + w)
        exposed = b[row - delta:row - delta + h, col]
        fixed = b[row:row + h, col]
        pixels = np.frombuffer(out.bits(), np.uint32).reshape(out.height(), out.bytesPerLine() // 4)
        selected = pixels[start:start + cut]
        selected[row - delta:row - delta + h, col][block] = exposed[block]
        # 小步时新角标也可能跨缝，保留末帧一份完整图案。
        n = min(h, cut - row)
        if n > 0:
            selected[row:row + n, col][block[:n]] = fixed[:n][block[:n]]


def shift_candidate(previous, new):
    if previous.size() != new.size():
        return None
    return _voted_motion(_gray(previous), _gray(new))


def find_shift(previous: QPixmap, new: QPixmap):
    """向前滚动的容差定位，返回 (cut, header, footer)：new[cut:] 是新内容（含底栏），
    已拼接结果需先去掉末尾 footer 行旧底栏；无法唯一确认时返回 (0, 0, 0)。"""
    motion = shift_candidate(previous, new)
    if motion is None or motion is AMBIGUOUS or motion.delta <= 0:
        return 0, 0, 0
    return motion.last, motion.header, motion.footer
