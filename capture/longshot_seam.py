"""以物理行校验补尾接缝。仅判断同一次补截的旧框，不改写画布或采样。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import cv2
import numpy as np


@dataclass(frozen=True)
class SeamVerdict:
    accepted: bool
    reason: str
    changed_pixels: int = 0
    changed_rows: int = 0


def _changes(a, b):
    # 不透明帧走连续内存快路。变化条带先按字节找边界，避免为小块悬停展开整行掩码。
    if cv2.norm(a, b, cv2.NORM_INF) == 0:
        return None
    delta = cv2.absdiff(a, b)
    x, y, width, height = cv2.boundingRect(delta.reshape(len(a), -1))
    left = x//4
    roi = delta[y:y+height, left:(x+width+3)//4]
    # 包围盒可含 alpha 变化，但接缝只按 RGB 判断。
    mask = cv2.inRange(roi, (0,)*4, (0, 0, 0, 255)) == 0
    return (mask, y, left) if mask.any() else None


def _shifted(a, b, rows, cols):
    # 在所有变化点中按列与 RGB 查找来源。不能只抽取行首、行尾或中心，
    # 否则同一行的悬停会掩盖窄子面板的滚动。重复色按首次出现的位置配对。
    def keys(frame):
        # BGRA 的前三个字节按小端读取，忽略 alpha 后与原 RGB 键一致。
        rgb = frame[rows, cols].view('<u4')[:, 0] & ((1 << 24) - 1)
        return (cols << 24) | rgb

    _, old, new = np.intersect1d(keys(a), keys(b), return_indices=True)
    if len(old) >= 2:
        offsets, votes = np.unique(rows[old]-rows[new], return_counts=True)
        if np.any((offsets != 0) & (votes >= 2)):
            return True

    # 屏幕固定的渐变会让同一笔画平移后 RGB 不再相等。仅在变化块内比较
    # 双向平移的 L1 残差，避免单向把新光标与邻近的同色背景当成滚动。
    block = (rows//64)*((a.shape[1]+63)//64) + cols//64
    order = np.argsort(block)
    cuts = np.flatnonzero(np.diff(block[order])) + 1
    return any(_local_motion(a, b, rows[group], cols[group])
               for group in np.split(order, cuts) if len(group) >= 8)


def _local_motion(a, b, rows, cols):
    left, top = int(cols.min()), int(rows.min())
    right, bottom = int(cols.max())+1, int(rows.max())+1
    # 变化点铺满包围盒时，无掩码的 L1 与全 1 掩码等价。
    mask = None
    if len(rows) < (bottom-top)*(right-left):
        mask = np.zeros((bottom-top, right-left), np.uint8)
        mask[rows-top, cols-left] = 1
    lo, hi = max(0, top-8), min(len(a), bottom+8)
    old, new = (cv2.cvtColor(f[lo:hi, left:right], cv2.COLOR_BGRA2BGR) for f in (a, b))
    start, stop = top-lo, bottom-lo
    limit = .25*cv2.norm(old[start:stop], new[start:stop], cv2.NORM_L1, mask)
    for step in range(1, 9):
        # 框顶没有邻行，只在两种方向都可观测的交集内比较。
        i, j = max(start, step), min(stop, len(old)-step)
        if i >= j:
            break
        visible = None if mask is None else mask[i-start:j-start]
        u, v = old[i:j], new[i:j]
        bound = limit if (i, j) == (start, stop) else .25*cv2.norm(u, v, cv2.NORM_L1, visible)
        for d in (-step, step):
            if (cv2.norm(old[i+d:j+d], v, cv2.NORM_L1, visible) < bound
                    and cv2.norm(new[i-d:j-d], u, cv2.NORM_L1, visible) < bound):
                return True
    return False


def verify_tail_seam(inner_bgra: np.ndarray, capture_top_bgra: np.ndarray, *,
                     footer: int = 0, canvas_bands: Mapping[int, np.ndarray] | None = None,
                     dpr: float = 1.0) -> SeamVerdict:
    """canvas_bands 以末行的开区间端点 S、S-footer 为键，值为对应的至多 64 行。"""
    a, b = inner_bgra, capture_top_bgra
    if (a.shape != b.shape or a.ndim != 3 or a.shape[2] != 4 or not a.size
            or a.dtype != np.uint8 or b.dtype != np.uint8 or not 0 <= footer < len(a)
            or not np.isfinite(dpr) or dpr <= 0):
        return SeamVerdict(False, 'geometry')
    h, w = a.shape[:2]
    stop = h
    far = []
    for end in (h, h-footer) if footer else (h,):
        start = max(0, end-64)
        # 一次 norm 覆盖所有 64 列块及最右余列，与逐块取最大值等价。
        changed = _changes(a[start:end], b[start:end])
        if changed is not None:
            mask, _, _ = changed
            return SeamVerdict(False, 'guard', int(mask.sum()), int(mask.any(1).sum()))
        if canvas_bands is not None:
            band = canvas_bands.get(end)
            if band is None or band.shape != b[start:end].shape or band.dtype != b.dtype:
                return SeamVerdict(False, 'canvas_geometry')
            if _changes(band, b[start:end]) is not None:
                return SeamVerdict(False, 'canvas')
        if end < stop:
            far.append((end, stop))
        stop = start
    far.append((0, stop))

    pixels = lines = 0
    changes = []
    for start, end in far:
        for i in range(start, end, 32):
            j = min(i+32, end)
            changed = _changes(a[i:j], b[i:j])
            if changed is None:
                continue
            mask, top, left = changed
            pixels += cv2.countNonZero(mask.view(np.uint8))
            lines += int(mask.any(1).sum())
            if pixels > max(1, w*h//50) or lines > max(32, h//5):
                return SeamVerdict(False, 'change_limit', pixels, lines)
            y, x = np.nonzero(mask)
            changes.append((y+i+top, x+left))
    if changes and _shifted(a, b, *map(np.concatenate, zip(*changes))):
        return SeamVerdict(False, 'motion', pixels, lines)
    return SeamVerdict(True, 'ok', pixels, lines)
