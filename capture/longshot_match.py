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


def _detail(rows, keys):
    return len(np.unique(keys[:, 0])) >= 4 and np.any(rows[:, 1:] != rows[:, :-1])


def _copies(a, b, ka, kb):
    # 首行和末行同时锚定。只有两行的副本也可以否决，不能单独授权增长。
    positions = np.flatnonzero((ka[1:, 0] == kb[0, 0]) & (kb[::-1][1:, 0] == ka[-1, 0]))
    for pos in positions:
        d = int(pos) + 1
        if not np.array_equal(ka[d:], kb[:-d]):
            continue
        # 表格边线只有两种行且沿列也只有底色和网格，不能否决金额列。
        count = len(np.unique(ka[d:, 0]))
        if count < 2 or (count < 4 and len(np.unique(a[d:].reshape(-1, 4).view(np.uint32))) < 4):
            continue
        if np.any(a[d:, 1:] != a[d:, :-1]) and np.array_equal(a[d:], b[:-d]):
            yield d


def _exact(a, b, ka, kb):
    shifts = []
    for sign, offsets in ((1, _copies(a, b, ka, kb)), (-1, _copies(b, a, kb, ka))):
        for d in offsets:
            shifts.append(sign*d)
            if len(shifts) == 2:
                return MatchResult(MatchVerdict.AMBIGUOUS, competitors=tuple(shifts))
    if shifts:
        d, = shifts
        lo, hi = max(0, -d), len(a) - max(0, d)
        if hi - lo >= min(24, max(4, len(a)//4)) and _detail(b[lo:hi], kb[lo:hi]):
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
    np.clip(g, -144, 144, out=g)
    g *= cv2.inRange(g, -23, 23) == 0
    return g


def _moving(a, b):
    # 固定水印只在特征中抑制；不能对原图做反混色或平滑。
    x, y = _gradient(a), _gradient(b)
    moving = cv2.absdiff(x, y) >= 6
    x *= moving
    y *= moving
    return x, y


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


def _edge_alias(a, b, d, shifts, local, auto, expected, sparse, native):
    # 假小步 d 与真跳跃 P+d 的长交叠逐像素相同；帧内首尾比远端互相关多出 d 行。
    h = len(auto)
    scale = len(a) // h
    periods = _peaks(auto, .38)
    periods = periods[(periods >= 8) & (periods <= h-8)]
    short = _peaks(local, .38)
    short = short[(np.abs(shifts[short]) > h-48) & (np.abs(shifts[short]) <= h-8)]
    if expected and abs(expected) > .5*len(a) and abs(d)*scale < .2*abs(expected):
        if auto[int(.6*h):h-7].max(initial=0) >= .20:
            return True
    if not len(periods) and not len(short):
        return False
    # 多峰决胜后也要查边缘别名，但不能让已排除的周期列再次否决唯一金额列。
    x, y = native or _moving(*(cv2.cvtColor(f, cv2.COLOR_BGRA2GRAY) for f in (a, b)))

    def score(u, v, p):
        left, right = _aligned(u, v, p)
        points = min(cv2.countNonZero(left), cv2.countNonZero(right))
        # 同版式区块能取得中等相关；只有两帧都近乎重复的行段才算周期别名。
        return _cosine(left, right) if points >= 24 else 0.

    def detailed(rows, p):
        left, _ = _aligned(rows, rows, p)
        return len(np.unique(row_keys(left), axis=0)) >= .8*len(left)

    def periodic(p, high):
        old, new = score(x, x, p), score(y, y, p)
        return (min(old, new) >= .55 and max(old, new) >= high
                and detailed(a, p) and detailed(b, p))

    def expand(lags):
        return (2*np.asarray(lags)[:, None] + np.arange(-1, 2)).ravel() if scale == 2 else np.asarray(lags)

    if any(periodic(p, .80) for p in expand(periods)):
        return True
    # 短边重合只有与已选位移相差一个真实重复周期时才是位置别名；同版式区块不算。
    chosen = int(d) * scale
    for p in expand(shifts[short]):
        left, right = _aligned(x, y, p)
        points = min(cv2.countNonZero(left), cv2.countNonZero(right))
        if points < 24 or _cosine(left, right) < .72:
            continue
        period = abs(int(p) - chosen)
        if 8 <= period <= len(x) - 8 and any(
                periodic(q, .70) for q in range(period-2, period+3) if 8 <= q <= len(x) - 8):
            return True
    return False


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
    a, b = a[:, inset:w-inset], b[:, inset:w-inset]
    scale = 2 if h > 1200 or w > 1920 else 1
    # 大图只取一组原生列供纵向精修；粗层严格两行一组，奇数高度不拉伸。
    def gray(frame):
        if scale == 2:
            frame = cv2.resize(frame, (240, h), interpolation=cv2.INTER_NEAREST)
        else:
            frame = cv2.resize(frame, (240, h), interpolation=cv2.INTER_LINEAR)
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)

    old, new = gray(a), gray(b)
    diff = cv2.absdiff(old, new)
    changed = diff > 6
    if not changed.any():
        return MatchResult(MatchVerdict.STATIC)
    n = h // scale
    small = (old, new) if scale == 1 else tuple(cv2.resize(f[:2*n], (240, n), interpolation=cv2.INTER_AREA)
                                              for f in (old, new))
    x, y = _moving(*small)
    # 原地活动必须有未移动的正文作为锚。稀疏正文不能仅凭大面积白底判静止。
    edge = cv2.absdiff(_gradient(small[0]), 0) > 104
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
    if len(candidates) > 1:
        unique = 1 - auto[4:n//2].max(0)
        decision = _decide(a, b, shifts*scale, scores, unique, candidates)
        if decision is None:
            return MatchResult(MatchVerdict.AMBIGUOUS, competitors=tuple(map(int, shifts[candidates]*scale)))
        k, native = decision
    _, right_local = _correlate(right, right, lags)
    autocorr = np.maximum(left_local, right_local)
    strong = (len(candidates) == 1 and consensus[k] >= .995
              and h - abs(int(shifts[k]))*scale >= .9*h)
    if not strong and _edge_alias(a, b, shifts[k], shifts, local, autocorr, expected, active.sum() < 4, native):
        return MatchResult(MatchVerdict.AMBIGUOUS)
    d = int(shifts[k])*scale
    if scale == 2:
        x, y = _moving(old, new)
        d = max(range(d-3, d+4), key=lambda step: _cosine(*_aligned(x, y, step)))
    if not d:
        return MatchResult(MatchVerdict.IN_PLACE_DYNAMIC)
    # 原位不动的上下栏不在可交付的正文内，不能把它们算成单侧清空。
    rows = np.flatnonzero(changed.any(1))
    body = slice(rows[0], rows[-1]+1)
    verdict = _body_check(*_aligned(x[body], y[body], d))
    if verdict != MatchVerdict.TOLERANT:
        return MatchResult(verdict)
    return MatchResult(verdict, d, confidence=float(consensus[k]))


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
                       expected_delta: int | None = None, allow_reverse: bool = True) -> MatchResult:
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
    seam = _seam(a, b, match.delta, top, end) if match.delta else 0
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
        # 新按钮遮住旧帧留白时也会形成同形残差，只有旧帧本身有轮廓才授权修补。
        box = np.s_[y-1:y+h+1, x-1:x+w+1]
        kernel = np.ones((3, 3), np.uint8)
        border = cv2.morphologyEx((labels[box] == i).astype(np.uint8), cv2.MORPH_GRADIENT, kernel)
        contrast = cv2.morphologyEx(a[box], cv2.MORPH_GRADIENT, kernel).max(2)
        if np.count_nonzero(contrast[border != 0] > 64) < .5 * border.sum():
            continue
        region = np.s_[y:y+h, x:x+w]
        selected = (labels[region] == i) & (still[region] != 0) & diff[region].any(2)
        patches.append(OverlayPatch(header+y, x, h, w, selected))
    return patches
