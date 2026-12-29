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
    # 不透明帧走连续内存快路。平台未归一 alpha 时只以真实颜色为准。
    if cv2.norm(a, b, cv2.NORM_INF) == 0:
        return None
    return cv2.inRange(cv2.absdiff(a, b), (0,)*4, (0, 0, 0, 255)) == 0


def _shifted(a, b, rows, cols):
    # 每个变化行取左右与居中三个变化点，在原图同列搜索来源行。
    # 仅统计可唯一定位的颜色，白底和纯色悬停不能靠偶然相等凑出位移。
    unique, first, counts = np.unique(rows, return_index=True, return_counts=True)
    if len(unique) < 2:
        return False
    for indices in (first+counts//2, first, first+counts-1):
        x = cols[indices]
        old = a[unique[:, None], x, :3]
        new = b[unique, x, :3]
        same = np.all(old == new, axis=2)
        found = same.sum(0) == 1
        source = unique[same.argmax(0)]
        shifts, votes = np.unique((source-unique)[found], return_counts=True)
        if np.any((shifts != 0) & (votes >= 2)):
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
        if changed is not None and changed.any():
            return SeamVerdict(False, 'guard', int(changed.sum()), int(changed.any(1).sum()))
        if canvas_bands is not None:
            band = canvas_bands.get(end)
            if band is None or band.shape != b[start:end].shape or band.dtype != b.dtype:
                return SeamVerdict(False, 'canvas_geometry')
            changed = _changes(band, b[start:end])
            if changed is not None and changed.any():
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
            count = cv2.countNonZero(changed.view(np.uint8))
            if not count:
                continue
            pixels += count
            lines += int(changed.any(1).sum())
            if pixels > max(1, w*h//50) or lines > max(32, h//5):
                return SeamVerdict(False, 'change_limit', pixels, lines)
            left, top, width, height = cv2.boundingRect(changed.view(np.uint8))
            y, x = np.nonzero(changed[top:top+height, left:left+width])
            changes.append((y+i+top, x+left))
    if changes and _shifted(a, b, *map(np.concatenate, zip(*changes))):
        return SeamVerdict(False, 'motion', pixels, lines)
    return SeamVerdict(True, 'ok', pixels, lines)
