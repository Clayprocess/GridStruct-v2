"""长截图定位。输入为沿滚动轴排列的 BGRA 原生行；正位移表示新帧向后读。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol

import cv2
import numpy as np


class MatchVerdict(Enum):
    EXACT = 'exact'
    TOLERANT = 'tolerant'
    STATIC = 'static'
    IN_PLACE_DYNAMIC = 'in_place_dynamic'
    AMBIGUOUS = 'ambiguous'
    CONFLICT = 'conflict'
    NO_OVERLAP = 'no_overlap'


@dataclass(frozen=True)
class MatchResult:
    verdict: MatchVerdict
    delta: int = 0
    header: int = 0
    footer: int = 0
    seam_row: int = 0
    confidence: float = 0.0
    competitors: tuple[int, ...] = ()
    body_bounds: tuple[int, int] = (0, 0)
    bottom_dynamic: bool = False
    period: int = 0
    unverifiable: tuple[int, ...] = ()


@dataclass(frozen=True)
class OverlayPatch:
    """坐标相对新视口；mask 只允许写回该帧已露出的原始像素。"""

    y_dst: int
    x: int
    h: int
    w: int
    mask: np.ndarray


class HistoryIndex(Protocol):
    viewport_start: int
    keys: np.ndarray
    gray: np.ndarray
    screen_rows: np.ndarray

    def agrees(self, start: int, rows: np.ndarray) -> bool: ...


def row_keys(frame):
    """每行两个 64 位抽样指纹，只筛候选；写图前另验原始像素。"""
    width = min(frame.shape[1], 160)
    pixels = cv2.resize(frame, (width, len(frame)), interpolation=cv2.INTER_NEAREST)
    words = pixels.view(np.uint32).reshape(len(frame), width)
    return np.column_stack((words.sum(1, dtype=np.uint64), words @ np.arange(width, dtype=np.uint64)))


def history_gray(frame):
    small = cv2.resize(frame, (max(1, frame.shape[1] // 6), len(frame)), interpolation=cv2.INTER_LINEAR)
    return cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY)


def _has_horizontal_variation(rows):
    # 按行块早退，避免对 4K 全帧分配整幅临时布尔数组，结果与全量横向差分完全一致。
    if rows.shape[1] < 2:
        return False
    for start in range(0, len(rows), 32):
        chunk = rows[start:start + 32]
        if np.any(chunk[:, 1:] != chunk[:, :-1]):
            return True
    return False


def _detail(rows, keys):
    return len(np.unique(keys[:, 0])) >= 4 and _has_horizontal_variation(rows)


def _key_offsets(ka, kb):
    # 首行和末行同时锚定，再以高方差非纯色锚点行过滤假偏移，减少白底行触发大量 array_equal。
    # 只有两行的副本也可以否决，不能单独授权增长，因此仅对锚点落入交集内的偏移做二次过滤。
    h = len(ka)
    if h < 2:
        return
    ds = np.flatnonzero(
        (ka[1:, 0] == kb[0, 0]) & (ka[1:, 1] == kb[0, 1])
        & (kb[-2::-1, 0] == ka[-1, 0]) & (kb[-2::-1, 1] == ka[-1, 1])
    ) + 1
    if len(ds) > 1:
        b_dev = np.abs(kb[:, 0].astype(np.float64) - np.median(kb[:, 0]))
        anchors = {int(np.argmax(b_dev))}
        if h >= 8:
            anchors.add(int(np.argmax(b_dev[:h // 4])))
        for row in anchors:
            if b_dev[row] == 0:
                continue
            in_range = ds < h - row
            if in_range.any():
                keep = np.ones(len(ds), dtype=bool)
                sub = ds[in_range]
                keep[in_range] = (ka[sub + row, 0] == kb[row, 0]) & (ka[sub + row, 1] == kb[row, 1])
                ds = ds[keep]
                if len(ds) <= 1:
                    break
    if len(ds) > 1:
        a_dev = np.abs(ka[:, 0].astype(np.float64) - np.median(ka[:, 0]))
        tail_start = h - max(1, h // 4)
        row = tail_start + int(np.argmax(a_dev[tail_start:]))
        if a_dev[row] > 0:
            in_range = ds <= row
            if in_range.any():
                keep = np.ones(len(ds), dtype=bool)
                sub = ds[in_range]
                keep[in_range] = (kb[row - sub, 0] == ka[row, 0]) & (kb[row - sub, 1] == ka[row, 1])
                ds = ds[keep]
    for d in ds.tolist():
        if np.array_equal(ka[d:], kb[:-d]):
            yield d


def _is_copy(a, b, ka, d):
    # 表格边线只有两种行且沿列也只有底色和网格，不能否决金额列。
    count = len(np.unique(ka[d:, 0]))
    if count < 2 or (count < 4 and len(np.unique(a[d:].reshape(-1, 4).view(np.uint32))) < 4):
        return False
    return _has_horizontal_variation(a[d:]) and np.array_equal(a[d:], b[:-d])


def _left_periodic_region(a, b, d, p):
    # 大步离开周期表后，旧帧自身仍有许多副本。仅在 d+p 已出框且 d-p
    # 仍有交集时，用新露出的 p 行检查竞争解释，不重复扫描旧帧的整片表格。
    if d < 0:
        a, b, d = b, a, -d
    h = len(a)
    if not h-d <= p < d:
        return False
    # 按 d-p 对齐，B[p:] 必须匹配 A[d:]，而后者已精确匹配 B 的开头。
    size = min(h-d, 64)
    if size < 16:
        return False
    step = max(1, a.shape[1]//96)
    diff = cv2.absdiff(b[p:p+size, ::step, :3], a[d:d+size, ::step, :3])
    return np.count_nonzero((diff > 68).any(2).mean(1) > .25) >= size//2


def _ambiguous(d, periods, h):
    rivals = {d}
    for p in periods:
        rivals.update((d-p, d+p))
    shifts = tuple(sorted(rivals))
    return MatchResult(MatchVerdict.AMBIGUOUS, competitors=shifts, period=min(periods),
                       unverifiable=tuple(q for q in shifts if h-abs(q) < 48))


def _has_body_rival(a, b, ka, kb, delta):
    # 卡片边缘可能完全重复，正文长交叠却被悬停破坏。只用两帧各自唯一的行提名，
    # 唯一行票数只与短边的不同内容行数比较，避免留白替重复卡片加票。
    def unique(keys):
        values, rows, count = np.unique(keys[:, 1], return_index=True, return_counts=True)
        return values[count == 1], rows[count == 1]

    left, x = unique(ka)
    right, y = unique(kb)
    _, i, j = np.intersect1d(left, right, assume_unique=True, return_indices=True)
    x, y = x[i], y[j]
    shifts = x-y
    offsets, counts = np.unique(shifts, return_counts=True)
    short_keys = ka[delta:] if delta > 0 else ka[:delta]
    short_distinct = len(np.unique(short_keys[:, 1]))
    candidates = (counts > short_distinct) & (offsets != 0)
    order = np.argsort(-counts[candidates])[:4]
    for d in offsets[candidates][order]:
        # 近屏周期之间可能夹着独有的新行。整行像素都矛盾时，长交叠不能用局部悬停解释。
        diff = cv2.absdiff(*_aligned(a, b, d))
        same = cv2.inRange(diff, (0,)*4, (0, 0, 0, 255))
        rows = x[shifts == d]-max(0, d)
        equal = same.all(1)
        if same.any(1).all() and equal.sum() > len(short_keys) and equal[rows].sum() > short_distinct:
            return True
    return False


def _exact(a, b, ka, kb):
    shifts = []
    h = len(a)
    remaining = 2*h
    for sign, x, y, left, right in ((1, a, b, ka, kb), (-1, b, a, kb, ka)):
        for d in _key_offsets(left, right):
            if not _is_copy(x, y, left, d):
                continue
            shifts.append(sign*d)
            remaining -= h-d
            if len(shifts) > 24 or remaining < 0:
                return MatchResult(MatchVerdict.AMBIGUOUS)
    if not shifts:
        return None
    d = min(shifts, key=abs)
    lo, hi = max(0, -d), h - max(0, d)
    if hi-lo < min(24, max(4, h//4)) or not _detail(b[lo:hi], kb[lo:hi]):
        return MatchResult(MatchVerdict.AMBIGUOUS, competitors=tuple(shifts)) if len(shifts) > 1 else None
    # 反向副本、孤立短边不可消去。较长的同向副本还须验证其向反向交集的延伸。
    periods = {abs(q-d) for q in shifts if q != d}
    if periods and (any(q*d < 0 for q in shifts) or h-abs(d)-min(periods) < 8):
        return _ambiguous(d, periods, h)
    if h >= 48:
        # 新露出的几行若有光标闪烁，反向副本会失去精确相等，帧内周期仍能提名。
        for frame, keys in ((a, ka), (b, kb)):
            for p in _key_offsets(keys, keys):
                if _left_periodic_region(a, b, d, p) or not _is_copy(frame, frame, keys, p):
                    continue
                periods.add(p)
                remaining -= h-p
                if len(periods) > 24 or remaining < 0:
                    return MatchResult(MatchVerdict.AMBIGUOUS)
        periods.update(_short_periods(a, b))
        if periods:
            old, new = (_gray_columns(f, cv2.INTER_NEAREST) for f in (a, b))
            x, y = _moving(old, new)
            rival = _resolve(old, new, x, y, d, periods, 0.)
            if rival:
                return rival
    elif periods:
        return _ambiguous(d, periods, h)
    if 2*abs(d) > h and _has_body_rival(a, b, ka, kb, d):
        return MatchResult(MatchVerdict.AMBIGUOUS)
    return MatchResult(MatchVerdict.EXACT, d, confidence=1.)


def _rewrite_conflict(old, error, cut):
    # 整段相关性会掩盖末尾的局部清空；从接缝起每行滑动一次，至少复核末窗。
    window = 20
    if len(old) < window:
        return False
    start = min(cut, len(old)-window)
    edges = np.linspace(0, old.shape[1], 11, dtype=int)

    def bands(values):
        prefix = cv2.integral(values)[:, edges]
        return np.diff(prefix[window:] - prefix[:-window], axis=1)

    # 25% 水印的相位差不会超过 64；同版式换页也可能保留相似的笔画方向，
    # 因此比较原生像素残差，而不是再以整段相关性代替内容核验。
    strokes = cv2.morphologyEx(old[start:], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    ink = bands((strokes > 64).astype(np.uint8))
    changed = bands((error[start:] > 64).astype(np.uint8))
    active = ink >= 8
    lost = (active & (changed >= np.maximum(8, .1*ink))).sum(1)
    # 要求多列同时受损，排除仅遮住少数列的悬浮按钮和轮播。
    return ((lost >= 4) & (lost >= .8*active.sum(1))).any()


def _seam(a, b, delta, top, end):
    # 在交叠尾部挑一条无笔画、两侧一致的缝；限制改写长度，不反复搬动整个视口。
    hi = end - max(0, delta)
    lo = max(top + max(0, -delta), hi - 128)
    if hi - lo < 7:
        return hi
    y = cv2.cvtColor(b[lo:hi], cv2.COLOR_BGRA2GRAY)
    x = cv2.cvtColor(a[lo+delta:hi+delta], cv2.COLOR_BGRA2GRAY)
    # 横贯整行的分隔线几乎没有水平梯度，还要看纵向笔画边缘。
    ink = cv2.absdiff(y[:, 1:], y[:, :-1]).mean(1)
    ink[1:] += cv2.absdiff(y[1:], y[:-1]).mean(1)
    error = cv2.absdiff(x, y)
    # 局部强残差通常来自按钮，不能因其占整行比例小而把按钮切成两半。
    blocked = error.max(1) > 64
    cost = ink + error.mean(1) + 64 * blocked + .25 * blocked.cumsum()
    cut = 3 + int(np.argmin(np.convolve(cost, np.ones(7), 'valid')))
    if blocked.any() and _rewrite_conflict(x, error, cut):
        return None
    return lo + cut


def _gradient(gray):
    g = cv2.Sobel(gray, cv2.CV_32F, 1, 1)
    cv2.max(g, -144, dst=g)
    cv2.min(g, 144, dst=g)
    return cv2.copyTo(g, cv2.bitwise_not(cv2.inRange(g, -23, 23)))


def _moving(a, b):
    # 固定水印只在特征中抑制；不能对原图做反混色或平滑。
    return _suppress_static(_gradient(a), _gradient(b))


def _suppress_static(x, y):
    moving = cv2.inRange(cv2.absdiff(x, y), 6, 288)
    return cv2.copyTo(x, moving), cv2.copyTo(y, moving)


def _spectrum(g, n):
    # 每列沿 y 作线性相关。OpenCV 的实数 CCS 打包使功率谱和互谱均可先按条带求和。
    padded = np.zeros((g.shape[1], n), np.float32)
    padded[:, :len(g)] = g.T
    fft = cv2.dft(padded, flags=cv2.DFT_ROWS, nonzeroRows=g.shape[1])
    energy = np.einsum('ijk,ijk->ij', g.reshape(len(g), 10, -1), g.reshape(len(g), 10, -1))
    prefix = np.vstack((np.zeros(10), energy.cumsum(axis=0, dtype=np.float64)))
    return fft, prefix


def _correlate(left, right, shifts):
    x, a = left
    y, b = right
    products = cv2.mulSpectrums(x, y, cv2.DFT_ROWS, conjB=True)
    sums = products.reshape(10, -1, x.shape[1]).sum(1)
    dots = cv2.idft(sums, flags=cv2.DFT_ROWS | cv2.DFT_SCALE)[:, shifts].T
    h = len(a) - 1
    i, j = shifts.clip(min=0), (-shifts).clip(min=0)
    norm = np.sqrt((a[h-j] - a[i]) * (b[h-i] - b[j]))
    scores = np.divide(dots, norm, out=np.zeros_like(dots), where=norm > 12000)
    # 别名只需否决，不能提名。按这个位移实际交集的条带能量加权，
    # 不能让正文活跃、首尾却留白的列把唯一一列边缘副本投掉。
    weights = norm.sum(1)
    local = np.einsum('ij,ij->i', scores, norm) / np.maximum(weights, 1)
    return scores, local


def _consensus(scores):
    n = scores.shape[1]
    rank = 0 if n < 4 else n - 1 - int(.55*n)
    return np.partition(scores, rank, axis=1)[:, rank]


def _cosine(x, y):
    norm = cv2.norm(x) * cv2.norm(y)
    return float(np.einsum('ij,ij->', x, y) / norm) if norm else 0.


def _aligned(x, y, d):
    return (x[d:], y[:-d]) if d > 0 else (x[:d], y[-d:]) if d < 0 else (x, y)


def _peaks(scores, threshold):
    maximum = cv2.dilate(scores[:, None], np.ones((5, 1), np.uint8)).ravel()
    return np.flatnonzero((scores >= threshold) & (scores == maximum))


def _native_columns(a, b, strips):
    edges = np.linspace(0, a.shape[1], 11, dtype=int)
    cols = [slice(edges[s], edges[s+1]) for s in strips]
    return _moving(*(cv2.cvtColor(np.hstack([f[:, col] for col in cols]), cv2.COLOR_BGRA2GRAY)
                     for f in (a, b)))


def _decide(a, b, shifts, scores, unique, candidates):
    # 周期列只能提名。先用非周期条带把可能的金额列找出来，再回到未经横压的字形决胜。
    useful = (unique >= .25) & (scores[candidates].max(0) >= .52)
    if not useful.any():
        return None
    ranks = scores[candidates][:, useful].mean(1)
    shortlist = candidates[np.argsort(-ranks)[:4]]
    # 只允许至多两百万个原生像素进入多峰精修，不能回读整个 4K 视口。
    if a.shape[0]*a.shape[1]*useful.sum()/10 > 2_000_000:
        return None
    x, y = _native_columns(a, b, np.flatnonzero(useful))
    support = np.array([_cosine(*_aligned(x, y, shifts[k])) for k in shortlist])
    order = np.argsort(-support)
    best, second = order[:2]
    if support[best] < .58 or support[best] - support[second] < .18:
        return None
    index = shortlist[best]
    left, right = _aligned(x, y, shifts[index])
    if sum(_cosine(u, v) > .45 for u, v in zip(np.array_split(left, 4), np.array_split(right, 4))) < 3:
        return None
    return index, (x, y)


def _gray_columns(frame, interpolation):
    small = cv2.resize(frame, (240, len(frame)), interpolation=interpolation)
    return cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY)


def _edge_gray(frame, extent):
    strip = np.empty((2*extent, frame.shape[1]), np.uint8)
    cv2.cvtColor(frame[:extent], cv2.COLOR_BGRA2GRAY, dst=strip[:extent])
    cv2.cvtColor(frame[-extent:], cv2.COLOR_BGRA2GRAY, dst=strip[extent:])
    return strip


_PERIOD_COSINE = .72
_PERIOD_POINTS = 24


def _short_periods(a, b, native=None):
    # 纵向减半会吞掉仅露 8…16 物理行的周期，直接看两帧首尾及纵向笔画。
    old, new = _edge_gray(a, 16), _edge_gray(b, 16)
    periods = set()
    for count in range(8, 17):
        # 任一帧可提名。另一帧可能被光标遮住，仍须经反向交集复核。
        for i, strip in enumerate((old, new)):
            if cv2.norm(strip[:count], strip[-count:], cv2.NORM_INF) > 68:
                continue
            if native and _cosine(native[i][:count], native[i][-count:]) < _PERIOD_COSINE:
                continue
            strokes = cv2.absdiff(strip[1:count], strip[:count-1])
            if cv2.countNonZero(cv2.inRange(strokes, 90, 255)) >= 24:
                periods.add(len(a)-count)
                break
    return periods


def _phase(old, new, d):
    # 在长交集中用同一批样点拟合相邻两行的线性混合，水印会拉偏系数，
    # 所以周期反证还必须独立推翻整数解释。
    a, b = _aligned(old, new, d)
    cols = max(1, old.shape[1]//96)
    x = a[1:-1:4, ::cols].astype(np.float32)
    r = b[1:-1:4, ::cols] - x
    best = (cv2.norm(r), 0., r, None)
    for sign in (-1, 1):
        g = a[1+sign:len(a)-1+sign:4, ::cols] - x
        power = np.einsum('ij,ij->', g, g)
        c = min(.5, max(0., float(np.einsum('ij,ij->', g, r)/max(1., power))))
        error = r - c*g
        loss = cv2.norm(error)
        if loss < best[0]:
            best = (loss, sign*c, error, g)
    _, phase, error, gradient = best
    # 留白上的水印与悬停也能拉偏最小二乘，只以强笔画验证分数相位。
    supported = False
    if abs(phase) >= .15:
        strokes = np.abs(error[np.abs(gradient) > 100])
        supported = strokes.size >= 24 and np.mean(strokes <= 8) > .5
    return phase, error, supported


def _contradiction(old, new, q, phase):
    a, b = _aligned(old, new, q)
    same_a, same_b = _aligned(new, old, q)
    moving = (cv2.absdiff(a, same_a) > 3) & (cv2.absdiff(b, same_b) > 3)

    # 25% 水印最多造成 64 级相位差。分散的强残差才可作证，排除单点或局部光标。
    def separated(x, y, visible):
        mask = cv2.inRange(cv2.absdiff(x, y), 69, 255)
        mask *= visible
        if cv2.countNonZero(mask) < 16:
            return False
        counts = cv2.reduce(mask, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
        blocks = np.add.reduceat(counts, np.arange(8)*len(counts)//8)
        indices = np.flatnonzero(blocks >= 8*255)
        return len(indices) >= 2 and indices[-1]-indices[0] >= 2

    if not separated(a, b, moving):
        return False
    if not phase:
        return True
    x, neighbor = (a[:-1], a[1:]) if phase > 0 else (a[1:], a[:-1])
    prediction = cv2.addWeighted(x, 1-abs(phase), neighbor, abs(phase), 0)
    rows = slice(None, -1) if phase > 0 else slice(1, None)
    return separated(prediction, b[rows], moving[rows])


def _resolve(old, new, x, y, d, periods, phase):
    # 小步与近屏跳跃共享长交集。只有反向交集越过重复边界，才有机会排除跳跃。
    h = len(old)
    if not periods:
        return None
    if len(periods) > 64:
        return MatchResult(MatchVerdict.AMBIGUOUS)
    if abs(d)*4 >= h or min(periods)*4 < 3*h:
        return _ambiguous(d, periods, h)
    left, right = _aligned(x, y, d)
    bands = zip(np.array_split(left, 6), np.array_split(right, 6))
    if sum(_cosine(u, v) > .55 for u, v in bands) < 4:
        return _ambiguous(d, periods, h)
    remaining = set()
    budget = 2_000_000
    for p in sorted(periods):
        q = d-p if d > 0 else d+p
        length = h-abs(q)
        budget -= length*old.shape[1]
        if budget < 0:
            return MatchResult(MatchVerdict.AMBIGUOUS)
        if length < 8:
            return _ambiguous(d, periods, h)
        if not _contradiction(old, new, q, phase):
            remaining.add(p)
    return _ambiguous(d, remaining, h) if remaining else None


def _possible_periods(g, lags, budget):
    # 逐像素复核必然超额时，点积只读一侧非零的笔画。两侧范数仍覆盖完整交集。
    h, w = g.shape
    flat = g.ravel()
    pos = np.flatnonzero(flat != 0)
    ends = np.searchsorted(pos, np.arange(h+1)*w)
    budget -= g.size + sum(ends[h-q] for q in lags)
    if budget < 0:
        return [], budget
    ink = flat[pos]
    energy = np.r_[0., np.cumsum(ink*ink, dtype=np.float64)][ends]
    possible = []
    for q in lags:
        n = ends[h-q]
        points = min(n, len(pos)-ends[q])
        if points < _PERIOD_POINTS:
            continue
        norm = np.sqrt(energy[h-q]*(energy[h]-energy[q]))
        dot = np.einsum('i,i->', ink[:n], flat[pos[:n]+q*w], dtype=np.float64)
        # 梯度是小整数，双精度点积精确。给原单精度点积的每次非零累加留出误差，
        # 只排除必定低于阈值的位移，临界值仍交给 _cosine 逐像素核验。
        rounding = (points+1)*np.finfo(np.float32).eps
        if dot >= (_PERIOD_COSINE - rounding)*norm:
            possible.append(q)
    return possible, budget


def _periods(a, b, d, shifts, local, auto, scale, sparse, native, nominated):
    n = len(auto[0])
    h = len(a)
    peaks = np.union1d(_peaks(auto[0], .38), _peaks(auto[1], .38))
    peaks = peaks[(peaks >= 8) & (peaks <= n-8)]
    short = _peaks(local, .38)
    short = shifts[short[(np.abs(shifts[short]) > n-48) & (np.abs(shifts[short]) <= n-8)]]
    periods = {abs(int(q)+offset-d) for q in nominated for offset in range(1-scale, scale)}
    if not len(peaks) and not len(short):
        return periods
    if len(peaks)+len(short) > 48:
        return None
    # 多峰决胜后只在非周期列上复核，避免被其他列的相同字形投掉唯一金额列。
    # 大图的近屏相关只读首尾短带，保留 Sobel 所需的邻行。
    extent = max(h-int(peaks.min(initial=n))*scale, h-int(abs(short).min(initial=n))*scale)+2
    if native is not None:
        x, y = native
    elif extent*2 < h and extent <= 160:
        x, y = _moving(_edge_gray(a, extent), _edge_gray(b, extent))
    elif h*a.shape[1] <= 2_000_000:
        x, y = _moving(*(cv2.cvtColor(f, cv2.COLOR_BGRA2GRAY) for f in (a, b)))
    else:
        return None
    budget = 12_000_000
    for u, v, lags, cross in ((x, x, peaks, False), (y, y, peaks, False), (x, y, short, True)):
        steps = [int(lag)*scale+i for lag in lags for i in range(1-scale, scale)]
        if native is not None and not cross:
            pending = set(steps) - periods
            if u.shape[1]*sum(h-q for q in pending) > budget:
                if u.size > budget:
                    return None
                steps, budget = _possible_periods(u, pending, budget)
                if budget < 0:
                    return None
        for q in steps:
            p = abs(q-d) if cross else abs(q)
            if not p or p in periods:
                continue
            length = h-abs(q)
            budget -= length*u.shape[1]
            if budget < 0:
                return None
            left, right = (u[-length:], v[:length]) if q > 0 else (u[:length], v[-length:])
            points = min(cv2.countNonZero(left), cv2.countNonZero(right))
            if points < _PERIOD_POINTS:
                continue
            threshold = _PERIOD_COSINE
            if not sparse and native is None and abs(q) >= h//2:
                threshold = min(_PERIOD_COSINE, .42 + 1.8/np.sqrt(points))
            if _cosine(left, right) >= threshold:
                periods.add(p)
    return periods


def _body_check(u, v):
    # 历史索引宽度不一定是 10 的倍数，沿横轴按真实分界归并，不对梯度重采样。
    n = len(u) // 6
    if not n:
        return MatchVerdict.NO_OVERLAP
    count = min(10, u.shape[1])
    cols = np.arange(count) * u.shape[1] // count
    u, v = u[:6*n].reshape(6, n, -1), v[:6*n].reshape(6, n, -1)

    def energy(a, b):
        return np.add.reduceat(np.einsum('ijk,ijk->ik', a, b), cols, axis=1)

    dot, left, right = energy(u, v), energy(u, u), energy(v, v)
    # 单侧清空恰好令范数乘积为零；任一侧有正文，该格就必须参与矛盾投票。
    active = np.maximum(left, right) >= 250000
    valid = active & (dot > .20*np.sqrt(left*right))
    # 半屏清空可能只有一段落入交集；横跨多列且整段失去支持仍不可提交。
    missing_band = (active.sum(1) >= 4) & ~valid.any(1)
    if missing_band.any() or (active & ~valid).sum() > .30*active.sum():
        return MatchVerdict.CONFLICT
    if valid.any(1).sum() < 2:
        return MatchVerdict.NO_OVERLAP
    return MatchVerdict.TOLERANT


def _tolerant(a, b, expected):
    h, w = a.shape[:2]
    inset = min(20, w//6)
    full_a, full_b = a, b
    a, b = a[:, inset:w-inset], b[:, inset:w-inset]
    scale = 2 if h > 1200 or w > 1920 else 1
    # 大图只取一组原生列供纵向精修；粗层严格两行一组，奇数高度不拉伸。
    interpolation = cv2.INTER_NEAREST if scale == 2 else cv2.INTER_LINEAR
    old, new = _gray_columns(a, interpolation), _gray_columns(b, interpolation)
    diff = cv2.absdiff(old, new)
    changed = diff > 6
    if not changed.any():
        return MatchResult(MatchVerdict.STATIC)
    n = h // scale
    small = (old, new) if scale == 1 else tuple(cv2.resize(f[:2*n], (240, n), interpolation=cv2.INTER_AREA)
                                              for f in (old, new))
    gradient = _gradient(small[0])
    x, y = _suppress_static(gradient, _gradient(small[1]))
    # 原地活动必须有未移动的正文作为锚。稀疏正文不能仅凭大面积白底判静止。
    edge = cv2.absdiff(gradient, 0) > 104
    anchored = edge & (diff[::scale][:n] <= 12) & (x == 0)
    dynamic = anchored.sum() > .55*edge.sum() and changed.mean() < .35
    if dynamic:
        bottom = changed[3*h//4:].sum() >= .80 * changed.sum()
        return MatchResult(MatchVerdict.IN_PLACE_DYNAMIC, bottom_dynamic=bool(bottom))
    size = cv2.getOptimalDFTSize(2*n-1)
    left, right = _spectrum(x, size), _spectrum(y, size)
    active = np.minimum(left[1][-1], right[1][-1]) > 80000
    if not active.any():
        return MatchResult(MatchVerdict.NO_OVERLAP)
    shifts = np.arange(1-n, n)
    scores, local = _correlate(left, right, shifts)
    consensus = _consensus(scores[:, active])
    # 一半正文失配时仍需要提名另一半的位移，送到分区矛盾核验，绝不据此直接提交。
    candidates = _peaks(consensus, .50 if scale == 1 else .33)
    candidates = candidates[(np.abs(shifts[candidates]) <= n-48) & (shifts[candidates] != 0)]
    if len(candidates) and active.sum() < 4:
        candidates = candidates[consensus[candidates] >= consensus[candidates].max()-.18]
    if not len(candidates):
        if ((scores[:, active] > .40).mean(1) >= .4).any():
            return MatchResult(MatchVerdict.CONFLICT)
        return MatchResult(MatchVerdict.NO_OVERLAP)
    lags = np.arange(n)
    auto, left_local = _correlate(left, left, lags)
    native = None
    k = candidates[0]
    nominated = ()
    if len(candidates) > 1:
        offsets = shifts[candidates]*scale
        small = np.flatnonzero(abs(offsets)*4 < h)
        if len(small) == 1 and np.all(abs(np.delete(offsets, small)-offsets[small[0]])*4 >= 3*h):
            k = candidates[small[0]]
            nominated = np.delete(offsets, small)
        else:
            unique = 1 - auto[4:n//2].max(0)
            decision = _decide(a, b, shifts*scale, scores, unique, candidates)
            if decision is None:
                return MatchResult(MatchVerdict.AMBIGUOUS, competitors=tuple(map(int, offsets)))
            k, native = decision
    _, right_local = _correlate(right, right, lags)
    autocorr = (left_local, right_local)
    d = int(shifts[k])*scale
    if scale == 2:
        x, y = _moving(old, new)
        d = max(range(d-3, d+4), key=lambda step: _cosine(*_aligned(x, y, step)))
    if not d:
        return MatchResult(MatchVerdict.IN_PLACE_DYNAMIC)
    periods = _periods(a, b, d, shifts, local, autocorr, scale, active.sum() < 4, native, nominated)
    if periods is None:
        return MatchResult(MatchVerdict.AMBIGUOUS)
    periods.update(_short_periods(a, b, native))
    phase, error, supported = _phase(old, new, d)
    rival = _resolve(old, new, x, y, d, periods, phase)
    if rival:
        return rival
    if expected and abs(expected) > .5*h and abs(d) < .2*abs(expected):
        if any(side[int(.6*n):n-7].max(initial=0) >= .20 for side in autocorr):
            return MatchResult(MatchVerdict.AMBIGUOUS)
    # 原位不动的上下栏不在可交付的正文内，不能把它们算成单侧清空。
    rows = np.flatnonzero(changed.any(1))
    body = slice(rows[0], rows[-1]+1)
    verdict = _body_check(*_aligned(x[body], y[body], d))
    if verdict != MatchVerdict.TOLERANT:
        return MatchResult(verdict)
    seam = 0
    consistent = np.mean(np.abs(error) <= 2) >= .98
    if abs(phase) >= .15:
        if consistent:
            if not (_interpolated(old, new, d, phase) and _interpolated(full_a, full_b, d, phase, tail=True)):
                return MatchResult(MatchVerdict.CONFLICT)
            seam = h-max(0, d)
        elif supported and not _interpolated(full_a, full_b, d, phase, tail=True, tolerance=68):
            # 水印会破坏逐像素拟合，但同一金额经插值后仍应落在混色上限内。
            # 这里只能否决，不能跳过常规拼缝检查。
            return MatchResult(MatchVerdict.CONFLICT)
    elif consistent:
        # 长交叠上只有一行变动也可能是换号，不能拿其它行的高相关把它投掉。
        if _changed_rows(*_aligned(full_a, full_b, d)).sum() == 1:
            return MatchResult(MatchVerdict.CONFLICT)
    return MatchResult(verdict, d, seam_row=seam, confidence=float(consensus[k]))


def _interpolated(a, b, d, phase, *, tail=False, tolerance=2):
    old, new = _aligned(a, b, d)
    c = abs(phase)
    if phase > 0:
        # 最末行缺少下一行，只允许未知邻行在 [0,255] 内能产生的值。
        residual = new[-1].astype(np.float32) - (1-c)*old[-1]
        if residual.min() < -tolerance or residual.max() > 255*c+tolerance:
            return False
        x, neighbor, y = old[:-1], old[1:], new[:-1]
    else:
        x, neighbor, y = old[1:], old[:-1], new[1:]
    if tail:
        x, neighbor, y = x[-128:], neighbor[-128:], y[-128:]
    predicted = cv2.addWeighted(x, 1-c, neighbor, c, 0)
    return cv2.norm(predicted, y, cv2.NORM_INF) <= tolerance


def _fixed_rows(fixed, other, shifted):
    if len(fixed) != len(shifted):
        return 0
    # 仅检查原位静止的连续边缘：对齐后，浅色底或细分隔线会造成整行
    # 轻微错色，文字则是少量强错色。共同留白及错相的稀疏水印都不算栏。
    still = np.logical_and.accumulate(np.all(fixed == other, axis=(1, 2)))
    diff = cv2.absdiff(fixed, shifted)
    changed = cv2.inRange(diff, (0,)*4, (0, 0, 0, 255)) == 0
    boundary = int(np.flatnonzero(still & (changed.mean(1) > .6)).max(initial=-1))+1
    extent = int(still.sum())
    if boundary == extent:
        return boundary
    # 正文中的宽色块也会造成整行错色，边界必须在静止侧可见。
    if boundary and np.any(fixed[boundary-1] != fixed[boundary], axis=1).mean() > .6:
        return boundary
    # 短标签不随窗口变宽。须连续多行在静止笔画两侧看到平移冲突，
    # 而不是另一帧的按钮移入留白；没有分隔线时连同标签内侧的空白一起保留。
    gray = cv2.cvtColor(fixed, cv2.COLOR_BGRA2GRAY)
    strong = cv2.inRange(diff, (0,)*4, (64, 64, 64, 255)) == 0
    edges = cv2.absdiff(gray[:, 1:], gray[:, :-1]) > 64
    strokes = edges & (strong[:, 1:] | strong[:, :-1])
    label = still & (strokes.sum(1) >= 2)
    return extent if (label[:-2] & label[1:-1] & label[2:]).any() else 0


def _stationary_edge(a, b):
    # 允许固定栏末端的局部计数器刷新；必须同时有同屏固定和整行边界的证据。
    diff = cv2.absdiff(a, b)
    same = cv2.inRange(diff, (0,)*4, (3, 3, 3, 255)).mean(1) / 255
    n = int(np.flatnonzero(same < .65).min(initial=len(a)))
    if not n:
        return 0
    sparse = n == len(a)
    if sparse:
        n = len(a)//3
    edge = cv2.absdiff(a[:n], a[1:n+1])
    lines = cv2.inRange(edge, (0,)*4, (3, 3, 3, 255)).mean(1) < .35*255
    if sparse:
        # 整幅页面仅有局部笔画变化时，不能把两侧未动的正文裁掉，误判为静止。
        lines &= (a[:n] == a[:n, :1]).all(2).mean(1) > .8
    return int(np.flatnonzero(lines & (same[:n] > .98)).max(initial=-1))+1


def classify_and_match(prev_bgra: np.ndarray, curr_bgra: np.ndarray, *,
                       header_hint: int = 0, footer_hint: int = 0,
                       expected_delta: float | None = None, allow_reverse: bool = True,
                       expected_tolerance: float | None = None) -> MatchResult:
    """双向验重后才考虑方向限制；预期步幅仅可否决，不能授权位移。"""
    if prev_bgra.shape != curr_bgra.shape:
        return MatchResult(MatchVerdict.NO_OVERLAP)
    h = len(prev_bgra)
    a, b = prev_bgra, curr_bgra
    top, end = header_hint, h-footer_hint
    if end - top < 4:
        return MatchResult(MatchVerdict.NO_OVERLAP)
    ka, kb = row_keys(a), row_keys(b)
    moved = np.flatnonzero(np.any(ka[top:end] != kb[top:end], axis=1)) + top
    if not len(moved) and np.array_equal(a[top:end], b[top:end]):
        return MatchResult(MatchVerdict.STATIC, header=top, footer=h-end, body_bounds=(top, end))
    match = _exact(a[top:end], b[top:end], ka[top:end], kb[top:end])
    first, last = top, end
    if not match and len(moved):
        first, last = int(moved[0]), int(moved[-1])+1
        if (first, last) != (top, end) and last-first >= max(4, (end-top)//3):
            match = _exact(a[first:last], b[first:last], ka[first:last], kb[first:last])
    if not match:
        if end-top < 48:
            return MatchResult(MatchVerdict.NO_OVERLAP)
        # 右缘轨道不应覆盖正文的精确匹配，也不能让静止栏的起止位置漂移。
        inset = min(16, a.shape[1]//6)
        x, y = a[:, :a.shape[1]-inset], b[:, :b.shape[1]-inset]
        # 只沿横向抽样，避免 4K 整帧反转和差分两次，边界仍在原生行上。
        edges = [cv2.resize(f, (min(192, x.shape[1]), h), interpolation=cv2.INTER_NEAREST) for f in (x, y)]
        if not header_hint:
            top = _stationary_edge(*edges)
        if not footer_hint:
            end = h-_stationary_edge(*(f[::-1] for f in edges))
        if end-top < max(48, h//3):
            top, end = header_hint, h-footer_hint
        first, last = top, end
        x, y = x[top:end], y[top:end]
        if (inset and not np.array_equal(a[:, -1], b[:, -1])
                and (np.all(a[:, -1] == a[:, -inset//2]) or np.all(b[:, -1] == b[:, -inset//2]))):
            match = _exact(x, y, row_keys(x), row_keys(y))
        if not match:
            match = _tolerant(a[top:end], b[top:end], expected_delta)
        elif match.competitors and any(len(x)-abs(d) < 48 for d in match.competitors):
            # 截去轨道后露出的短边可能只剩同一字形的下沿，交给原生边缘复核。
            verified = _tolerant(a[top:end], b[top:end], expected_delta)
            if verified.delta in match.competitors:
                match = verified
    if match.unverifiable and expected_delta:
        tolerance = max(8, .25*abs(expected_delta)) if expected_tolerance is None else expected_tolerance
        likely = [q for q in match.competitors if abs(q-expected_delta) <= tolerance]
        if len(likely) == 1 and likely[0] in match.unverifiable:
            return replace(match, verdict=MatchVerdict.NO_OVERLAP, delta=likely[0])
    if match.delta < 0 and not allow_reverse:
        return MatchResult(MatchVerdict.NO_OVERLAP)
    if match.delta and (first, last) != (top, end):
        # 两页恰好共同的留白不是固定栏。只排除原位静止、平移后又与正文冲突的边缘。
        x, y = (a, b) if match.delta > 0 else (b, a)
        d = abs(match.delta)
        if first > top:
            top += _fixed_rows(y[top:first], x[top:first], x[top+d:first+d])
        if last < end:
            end -= _fixed_rows(x[last:end][::-1], y[last:end][::-1], y[last-d:end-d][::-1])
    seam = 0
    if match.delta:
        seam = top+match.seam_row if match.seam_row else _seam(a, b, match.delta, top, end)
    if seam is None:
        return MatchResult(MatchVerdict.CONFLICT)
    cut = end-match.delta
    if match.delta > 0 and match.verdict == MatchVerdict.TOLERANT and seam < cut:
        # 接缝前若只是短暂悬停或量化噪声则保留旧行；不能把固定按钮留在旧位置。
        width = a.shape[1]-min(16, a.shape[1]//6)
        old = a[seam+match.delta:end, :width]
        diff = cv2.absdiff(old, b[seam:cut, :width])
        changed = cv2.inRange(diff, (0,)*4, (3, 3, 3, 255)) == 0
        if changed.mean() < .06 and not changed[-24:].any():
            fixed = cv2.absdiff(old, b[seam+match.delta:end, :width])
            if not (changed & (cv2.inRange(fixed, (0,)*4, (3, 3, 3, 255)) != 0)).any():
                seam = cut
    return replace(match, header=top, footer=h-end, body_bounds=(top, end), seam_row=seam)


def _changed_rows(a, b):
    return (cv2.inRange(cv2.absdiff(a, b), (0,)*4, (3, 3, 3, 255)) == 0).any(1)


def _visible(a, b, d, bounds, start, end, header, footer):
    lo, hi = bounds
    left, right = lo+max(0, -d), hi-max(0, d)
    if right <= left:
        return a[:0], b[:0]
    if not header and not footer:
        return a[left+d:right+d], b[left:right]
    dst = np.arange(left, right)
    mask = np.ones(len(dst), bool)
    for rows in (dst, dst+d):
        mask &= ((rows < start) | (rows >= start+header)) & ((rows < end-footer) | (rows >= end))
    dst = dst[mask]
    return a[dst+d], b[dst]


def context_consistent(a, b, d, start, rows, motion, *, period=False):
    """已知位置即使只交叠一行仍可否决；自周期须见真实笔画。"""
    x, y = _visible(a, b, d, motion.body_bounds, start, start+rows, motion.header, motion.footer)
    if not len(x):
        return not period
    if _changed_rows(x, y).any():
        return False
    return not period or _detail(x, row_keys(x)) or (len(x) >= 2 and np.any(np.diff(x, axis=0)[:, 1:] != np.diff(x, axis=0)[:, :-1]))


def _context_offsets(a, b, start, end):
    # 首尾原位相同的行未必是固定栏。以紧贴内框的活动区提名，在假定位上
    # 向外延展到首个矛盾，再用双向短边副本否决。框内吸顶/底栏会遮住两份正文。
    moving = _changed_rows(a, b)
    active = np.flatnonzero(moving)
    if not len(active):
        return [MatchResult(MatchVerdict.STATIC, body_bounds=(0, len(a)))]
    lo, hi = min(start, int(active[0])), max(end, int(active[-1])+1)
    inner = np.flatnonzero(moving[start:end])
    if not len(inner) and (lo == start or hi == end):
        return [MatchResult(MatchVerdict.STATIC, body_bounds=(0, len(a)))]
    if lo < start and not moving[start-1] and moving[lo:start].mean() < .15:
        lo = start
    if hi > end and not moving[end] and moving[end:hi].mean() < .15:
        hi = end
    options = [(0, 0)]
    if len(inner) and (inner[0] or inner[-1] < end-start-1):
        options.append((int(inner[0]), end-start-1-int(inner[-1])))
    found = []
    for header, footer in options:
        left, right = (start+header, end-footer) if header or footer else (lo, hi)
        for sign, x, y in ((1, a, b), (-1, b, a)):
            # 先比对交集头部的几类行，避免对白底列表的每一条空行做全图复核。
            keys = row_keys(y[left:right])
            _, indices = np.unique(keys, axis=0, return_index=True)
            candidates = np.ones(right-left, bool)
            step = max(1, a.shape[1]//160)
            for i in np.sort(indices)[:4]:
                k = left+int(i)
                errors = np.abs(x[k:right, ::step, :3].astype(np.int16)-y[k, ::step, :3])
                candidates[:right-k] &= errors.max((1, 2)) <= 3
            for offset in np.flatnonzero(candidates):
                if not offset:
                    continue
                d = sign*int(offset)
                old, new = _visible(a, b, d, (lo, hi), start, end, header, footer)
                if len(old) < 2 or _changed_rows(old, new).any():
                    continue
                detail = _detail(old, row_keys(old))
                if not detail:
                    columns = old.swapaxes(0, 1)
                    if d < 0 or not _detail(columns, row_keys(columns)):
                        continue
                first, last = lo, hi
                if lo:
                    diff = _changed_rows(x[offset:lo+offset], y[:lo])
                    if _detail(y[:lo], row_keys(y[:lo])):
                        diff |= moving[offset:lo+offset]
                    first = int(np.flatnonzero(diff).max(initial=-1))+1
                if hi < len(a):
                    diff = _changed_rows(x[hi:], y[hi-offset:len(a)-offset])
                    if _detail(x[hi:], row_keys(x[hi:])):
                        diff |= moving[hi-offset:len(a)-offset]
                    last += int(np.flatnonzero(diff).min(initial=len(a)-hi))
                valid = detail and abs(d) <= min(end-start-header-footer, (last-first)//2)
                verdict = MatchVerdict.EXACT if valid else MatchVerdict.NO_OVERLAP
                found.append(MatchResult(verdict, d, header, footer, end-start-footer-max(d, 0),
                                         body_bounds=(first, last)))
        if found:
            break
    if len(found) > 1:
        rivals = tuple(m.delta for m in found)
        return [replace(m, verdict=MatchVerdict.AMBIGUOUS, competitors=rivals) for m in found]
    return found


def match_with_context(prev_ctx_bgra: np.ndarray, curr_ctx_bgra: np.ndarray,
                       inner_start: int, inner_rows: int) -> list[MatchResult]:
    """框外仅为定位证据。竞争位置全返回但均不可提交；写图行号相对内框。"""
    a, b = prev_ctx_bgra, curr_ctx_bgra
    end = inner_start + inner_rows
    exact = _context_offsets(a, b, inner_start, end)
    if exact:
        return exact
    match = classify_and_match(a, b)
    if match.competitors:
        return [replace(match, delta=d) for d in match.competitors]
    if not match.delta:
        if match.verdict == MatchVerdict.IN_PLACE_DYNAMIC and inner_rows < len(a):
            # 框外两侧都静止时不能以桌面代替框内正文判稳。
            inner = classify_and_match(a[inner_start:end], b[inner_start:end])
            if inner.delta:
                return [replace(inner, body_bounds=(inner_start, end))]
        return [] if match.verdict == MatchVerdict.NO_OVERLAP else [match]
    top, last = match.body_bounds
    header, footer = max(0, top-inner_start), max(0, end-last)
    d = match.delta
    if abs(d) > inner_rows-header-footer or last-top-abs(d) < abs(d):
        return []
    if np.array_equal(a[inner_start:end], b[inner_start:end]) and (top >= inner_start or last <= end):
        return []
    if match.verdict == MatchVerdict.TOLERANT:
        # 一整行数字被换掉不能被大面积匹配稀释为一个动态小块。
        x, y = _aligned(a[inner_start+header:end-footer], b[inner_start+header:end-footer], d)
        if len(x) and (_changed_rows(x, y).sum() == 1):
            return []
    seam = _seam(a[inner_start:end], b[inner_start:end], d, header, inner_rows-footer)
    if seam is None:
        return []
    return [replace(match, header=header, footer=footer, seam_row=seam)]


def locate_in_history(history_index: HistoryIndex, frame_bgra: np.ndarray, *,
                      header: int = 0, footer: int = 0, allow_tolerant: bool = True) -> MatchResult:
    """返回相对当前视口的位移。只搜索历史完整覆盖的正文，不授权跨缺口增长。"""
    index = history_index
    end = len(frame_bgra)-footer
    body = frame_bgra[header:end]
    key = row_keys(body)
    size = len(body)
    limit = len(index.keys)-size+1
    if limit <= header or not _detail(body, key):
        return MatchResult(MatchVerdict.NO_OVERLAP)
    anchor = int(np.argmax(np.abs(key[:, 0].astype(float) - np.median(key[:, 0]))))
    candidates = np.flatnonzero(index.keys[anchor:anchor+limit, 0] == key[anchor, 0])
    hits = []
    for start in candidates:
        if start >= header and np.array_equal(index.keys[start:start+size], key) and index.agrees(start, body):
            hits.append(int(start))
            if len(hits) == 2:
                return MatchResult(MatchVerdict.AMBIGUOUS)
    verdict = MatchVerdict.EXACT
    if not hits and allow_tolerant:
        verdict = MatchVerdict.TOLERANT
        gray = history_gray(frame_bgra)
        # 宽历史先在 (120, H//2) 粗尺度提名 Top-K 峰，再在原分辨率 ±4 行精确核验，避开全高宽模板匹配。
        if index.gray.shape[1] > 120 and size >= 64 and len(index.gray) >= size + 4:
            target = _gradient(gray)
            probe = target[header:end]
            coarse_w = 120
            nh, np_h = len(index.gray) // 2, size // 2
            src_c = cv2.resize(index.gray[:2 * nh:2], (coarse_w, nh), interpolation=cv2.INTER_LINEAR)
            tgt_c = cv2.resize(gray, (coarse_w, len(gray)), interpolation=cv2.INTER_LINEAR)
            # 奇偶行各自按隔行步长求梯度，使静态水印在 (120, H//2) 粗尺度与 src_c 相位严格一致。
            tgt_g = np.empty(tgt_c.shape, dtype=np.float32)
            tgt_g[0::2] = _gradient(tgt_c[0::2])
            tgt_g[1::2] = _gradient(tgt_c[1::2])
            src_g = _gradient(src_c)
            src_g[cv2.absdiff(src_g, tgt_g[index.screen_rows[:2 * nh:2]]) < 6] = 0
            probe_c = tgt_g[header:header + 2 * np_h:2]
            coarse_scores = cv2.matchTemplate(src_g, probe_c, cv2.TM_CCORR_NORMED).ravel()
            best_c = float(coarse_scores.max(initial=0.0))
            threshold = max(.40, best_c * .50) if best_c >= .45 else float(np.clip(best_c, .18, .40))
            coarse_peaks = _peaks(coarse_scores, threshold)
            coarse_peaks = coarse_peaks[np.argsort(-coarse_scores[coarse_peaks])[:8]]
            probe_norm = cv2.norm(probe)
            conflict = False
            seen = set()
            for peak in coarse_peaks:
                cand = int(peak) * 2
                if cand + 4 < header:
                    continue
                lo = max(header, cand - 4)
                hi = min(limit - 1, cand + 4)
                if lo > hi or not probe_norm:
                    continue
                # Sobel 3x3 仅需上下各 1 行邻域，切片内梯度与整幅历史逐元素一致。
                pad_lo = max(0, lo - 1)
                pad_hi = min(len(index.gray), hi + size + 1)
                win_src = _gradient(index.gray[pad_lo:pad_hi])[lo - pad_lo:hi + size - pad_lo]
                win_src[cv2.absdiff(win_src, target[index.screen_rows[lo:hi + size]]) < 6] = 0
                row_energy = np.einsum('ij,ij->i', win_src, win_src)
                prefix = np.concatenate(([0.0], np.cumsum(row_energy, dtype=np.float64)))
                best_offset, best_score = 0, -1.0
                for offset in range(hi - lo + 1):
                    denom = float(np.sqrt(prefix[offset + size] - prefix[offset]) * probe_norm)
                    score = float(np.einsum('ij,ij->', win_src[offset:offset + size], probe)) / denom if denom else 0.0
                    if score > best_score:
                        best_offset, best_score = offset, score
                start = lo + best_offset
                if start in seen:
                    continue
                seen.add(start)
                window = win_src[best_offset:best_offset + size]
                check = _body_check(window, probe)
                if check == MatchVerdict.CONFLICT:
                    conflict = True
                if check != MatchVerdict.TOLERANT or best_score < .45:
                    continue
                bands = zip(np.array_split(window, 6), np.array_split(probe, 6))
                if sum(_cosine(u, v) > .40 for u, v in bands) >= 5:
                    hits.append(int(start))
                    if len(hits) > 1:
                        return MatchResult(MatchVerdict.AMBIGUOUS)
            if not hits and conflict:
                return MatchResult(MatchVerdict.CONFLICT)
        else:
            # 每个条带各有自己的屏幕相位，不能把整幅历史当成一个视口去静水印。
            source, target = _gradient(index.gray), _gradient(gray)
            source[cv2.absdiff(source, target[index.screen_rows]) < 6] = 0
            probe = target[header:end]
            scores = cv2.matchTemplate(source, probe, cv2.TM_CCORR_NORMED).ravel()
            # 半屏被替换时全宽相关可能低于提名线；弱峰只作冲突诊断，不授权裁尾。
            conflict = False
            for start in _peaks(scores, np.clip(scores.max(), .20, .45)):
                if start < header:
                    continue
                window = source[start:start+size]
                check = _body_check(window, probe)
                if check == MatchVerdict.CONFLICT:
                    conflict = True
                if check != MatchVerdict.TOLERANT or scores[start] < .45:
                    continue
                bands = zip(np.array_split(window, 6), np.array_split(probe, 6))
                if sum(_cosine(u, v) > .40 for u, v in bands) >= 5:
                    hits.append(int(start))
            if len(hits) > 1:
                return MatchResult(MatchVerdict.AMBIGUOUS)
            if not hits and conflict:
                return MatchResult(MatchVerdict.CONFLICT)
    if not hits:
        return MatchResult(MatchVerdict.NO_OVERLAP)
    return MatchResult(verdict, hits[0]-header-index.viewport_start, header, footer, body_bounds=(header, end))


def plan_overlay_patches(prev_bgra: np.ndarray, curr_bgra: np.ndarray, delta: int,
                         header: int, cut: int) -> list[OverlayPatch]:
    """已配准的交集里只修补独立静止小块，不把整片水印或栏当成悬浮图标。"""
    if delta <= 0 or cut <= header:
        return []
    a = prev_bgra[header+delta:cut+delta]
    b = curr_bgra[header:cut]
    fixed = curr_bgra[header+delta:cut+delta]
    still = cv2.inRange(cv2.absdiff(a, fixed), (0,)*4, (3,)*4)
    # 同一正文叠加两种相位的 25% 水印时单通道差值至多 64。先用强残差
    # 圈出实心遮挡，再填补块内低对比的笔画；不能先闭合散落的水印笔画。
    diff = cv2.absdiff(a, b)
    strong = still & ~cv2.inRange(diff, (0,)*4, (64,)*4)
    if not cv2.countNonZero(strong):
        return []
    mask = cv2.morphologyEx(strong, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    patches = []
    for i, (x, y, w, h, size) in enumerate(stats[1:].tolist(), 1):
        if min(w, h) < 12 or max(w, h) > min(curr_bgra.shape[:2])//3 or size < .5*w*h:
            continue
        if x == 0 or y == 0 or x+w == b.shape[1] or y+h == len(b):
            continue
        # 新出现的按钮也会在留白和字缝中留下同形残差。只认两帧在同一屏幕位置
        # 共有、且强于补入内容的轮廓，避免把新遮挡反向盖进清晰正文。
        box = np.s_[y-1:y+h+1, x-1:x+w+1]
        kernel = np.ones((3, 3), np.uint8)
        border = cv2.morphologyEx((labels[box] == i).astype(np.uint8), cv2.MORPH_GRADIENT, kernel) != 0
        old, current, replacement = (cv2.morphologyEx(view[box], cv2.MORPH_GRADIENT, kernel).max(2)
                                     for view in (a, fixed, b))
        shared = np.minimum(old, current)
        if np.count_nonzero(border & (shared > 64) & (shared > replacement)) < .5 * border.sum():
            continue
        region = np.s_[y:y+h, x:x+w]
        selected = (labels[region] == i) & (still[region] != 0) & diff[region].any(2)
        patches.append(OverlayPatch(header+y, x, h, w, selected))
    return patches
