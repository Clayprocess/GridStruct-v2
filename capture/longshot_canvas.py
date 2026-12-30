"""原生条带画布。外部帧保持屏幕方向，横向时匹配坐标为转置后的行、列。"""

from __future__ import annotations

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, replace

import cv2
import numpy as np

from .longshot_match import MatchResult, MatchVerdict, OverlayPatch, history_gray, row_keys

MAX_STITCH_LENGTH = 29000


@dataclass
class _Strip:
    start: int
    screen_y: int
    pixels: np.ndarray
    keys: np.ndarray
    gray: np.ndarray
    previous: _Strip | None

    @property
    def end(self):
        return self.start + len(self.pixels)


@dataclass(frozen=True)
class CommitStats:
    total_length: int
    width: int
    viewport_start: int
    viewport_end: int
    header: int
    footer: int
    delta_applied: int
    trimmed: bool
    at_limit: bool


class HistoryIndex:
    """仅在重定位时拼接窄索引；原始像素按命中范围逐条带比对。使用期间画布不写入。"""

    def __init__(self, strips, viewport_start):
        self._strips = strips
        self.viewport_start = viewport_start
        self.keys = np.vstack([s.keys for s in strips])
        self.gray = np.vstack([s.gray for s in strips])
        self.screen_rows = np.concatenate([np.arange(s.screen_y, s.screen_y+len(s.pixels)) for s in strips])

    def agrees(self, start, rows):
        for s in self._strips:
            lo, hi = max(s.start, start), min(s.end, start+len(rows))
            if lo < hi and not np.array_equal(s.pixels[lo-s.start:hi-s.start], rows[lo-start:hi-start]):
                return False
        return True


class StripCanvas:
    def __init__(self, *, horizontal: bool = False, dpr: float = 1.0):
        self._horizontal = horizontal
        self._dpr = dpr
        self._last: _Strip | None = None
        self._preview = None
        self._dirty = 0
        self._start = 0
        self._preserve = False

    def branch(self):
        """后台试拼只共享不再写的前缀；代次变化时丢弃分支即可。"""
        return copy(self)

    def invalidate_preview(self):
        # 缩略图是唯一共享的可写缓存；丢弃试拼后再按需刷新。
        self._dirty = 0

    def _backwards(self):
        strip = self._last
        while strip is not None:
            yield strip
            strip = strip.previous

    @property
    def length(self):
        return self._last.end + len(self._footer_rows)

    @property
    def viewport_start(self):
        return self._start

    @property
    def viewport_end(self):
        return min(self._start+self._height, self.length)

    @property
    def preserve_tail(self):
        return self._preserve

    @property
    def at_limit(self):
        return self.length >= MAX_STITCH_LENGTH

    def _rows(self, frame):
        return frame.swapaxes(0, 1) if self._horizontal else frame

    def _stats(self, delta, trimmed=False):
        return CommitStats(self.length, self._width, self._start, self.viewport_end,
                           self._header, len(self._footer_rows), delta, trimmed, self.at_limit)

    def seed(self, frame_bgra: np.ndarray) -> CommitStats:
        frame = self._rows(frame_bgra)[:MAX_STITCH_LENGTH]
        self._height, self._width = frame.shape[:2]
        self._header = self._start = self._dirty = 0
        self._preserve = False
        self._preview = None
        self._footer_rows = frame[:0].copy()
        self._last = None
        self._append(0, 0, frame)
        return self._stats(0)

    def extend_viewport(self, rows):
        """只追加已验证的框外像素，避免重建或改写前缀。"""
        # 旧底栏已在新视口中间。先原样保留，下一次匹配从新底边重新识别固定区域。
        if len(self._footer_rows):
            self._append(self._last.end, self._height-len(self._footer_rows), self._footer_rows)
            self._footer_rows = self._footer_rows[:0]
        self._append(self.length, self._height, rows)
        self._height += len(rows)
        return self._stats(0)

    def _append(self, start, screen_y, rows):
        pixels = rows.copy(order='C')
        self._last = _Strip(start, screen_y, pixels, row_keys(pixels), history_gray(pixels), self._last)

    def _trim(self, end):
        while self._last.start >= end:
            self._last = self._last.previous
        tail = self._last
        n = end-tail.start
        # 小步滚动时每次仅留下几行。切片视图会让整段重叠区一直占着内存。
        if n < len(tail.pixels):
            self._last = replace(tail, pixels=tail.pixels[:n].copy(), gray=tail.gray[:n].copy(),
                                 keys=tail.keys[:n].copy())
        self._dirty = min(self._dirty, end)

    def _patch(self, frame, patch):
        start = self._start + patch.y_dst
        if start < self.length-2*self._height or patch.y_dst < self._header:
            return
        col = slice(patch.x, patch.x+patch.w)
        affected = []
        for strip in self._backwards():
            if strip.end <= start:
                break
            affected.append(strip)
        if not affected:
            return
        self._last = affected[-1].previous
        for strip in reversed(affected):
            self._last = replace(strip, previous=self._last)
            lo, hi = max(strip.start, start), min(strip.end, start+patch.h)
            if lo >= hi:
                continue
            self._last = strip = replace(self._last, pixels=strip.pixels.copy(), keys=strip.keys.copy(),
                                         gray=strip.gray.copy())
            part = slice(lo-strip.start, hi-strip.start)
            rows = strip.pixels[part]
            mask = patch.mask[lo-start:hi-start]
            rows[:, col][mask] = frame[lo-self._start:hi-self._start, col][mask]
            strip.keys[part], strip.gray[part] = row_keys(rows), history_gray(rows)
            self._dirty = min(self._dirty, lo)

    def apply_match(self, frame_bgra: np.ndarray, match: MatchResult, *,
                    reverse_trim: bool = False, relocate_only: bool = False,
                    patches: Sequence[OverlayPatch] = ()) -> CommitStats | None:
        if match.verdict not in (MatchVerdict.EXACT, MatchVerdict.TOLERANT):
            return None
        frame = self._rows(frame_bgra)
        start = self._start + match.delta
        end = start + self._height
        old = self.length
        if (start < 0 or frame.shape != (self._height, self._width, 4)
                or (not match.delta and not relocate_only) or (relocate_only and end > old)):
            return None
        if end <= old:
            self._start = start
            trim = reverse_trim and not (self._preserve or relocate_only) and end < old
            if trim:
                self._trim(end-match.footer)
                self._footer_rows = frame[self._height-match.footer:].copy()
            else:
                self._preserve |= end < old or relocate_only
            return self._stats(match.delta, trim)
        footer = match.footer
        cut = min(old-footer, self._last.end)-start
        if self.at_limit or cut < match.header:
            return None
        # 重定位后，即使新帧覆盖旧尾部，也不能重写已保留的历史。
        seam = cut if self._preserve else match.seam_row or cut
        if not match.header <= seam <= cut:
            return None
        self._start, self._header = start, match.header
        self._trim(start+seam)
        if not self._preserve:
            for patch in patches:
                self._patch(frame, patch)
        stop = min(end, MAX_STITCH_LENGTH)-footer-start
        self._append(start+seam, seam, frame[seam:stop])
        self._footer_rows = frame[self._height-footer:].copy()
        self._preserve = False
        return self._stats(match.delta)

    def history_index(self) -> HistoryIndex:
        strips = list(self._backwards())
        strips.reverse()
        return HistoryIndex(strips, self._start)

    def tail_bands(self) -> dict[int, np.ndarray]:
        """按末视口坐标回读正文与交付末端。固定页脚独立存放，无需遍历历史。"""
        if self._start + self._height != self.length:
            return {}
        footer = self._footer_rows
        end = self._height - len(footer)
        remaining = min(64, end)
        parts = []
        for strip in self._backwards():
            part = strip.pixels[-remaining:]
            parts.append(part)
            remaining -= len(part)
            if not remaining:
                break
        body = np.concatenate(parts[::-1])
        bands = {end: body}
        if len(footer):
            start = max(0, len(body)+len(footer)-64)
            bands[self._height] = np.concatenate((body[start:], footer[-64:]))
        for band in bands.values():
            band.flags.writeable = False
        return bands

    def _tail(self, tail):
        if tail is None:
            return self._footer_rows[:0]
        return self._rows(tail)[:MAX_STITCH_LENGTH-self.length]

    def materialize(self, *, tail_bgra: np.ndarray | None = None):
        from PySide6.QtGui import QImage

        tail = self._tail(tail_bgra)
        h, w = self.length + len(tail), self._width
        if self._horizontal:
            h, w = w, h
        image = QImage(w, h, QImage.Format_ARGB32)
        image.setDevicePixelRatio(self._dpr)
        out = self._rows(np.frombuffer(image.bits(), np.uint8).reshape(h, w, 4))
        for strip in self._backwards():
            out[strip.start:strip.end] = strip.pixels
        out[self._last.end:self.length] = self._footer_rows
        out[self.length:] = tail
        return image

    def render_preview(self, target_w: int, target_h: int, preview_dpr: float, vertical_limit: int = 0, *,
                       tail_bgra: np.ndarray | None = None):
        from PySide6.QtGui import QImage

        # 竖版预览保留末端放大所需的分辨率，横向仍限制短边缓存。
        if vertical_limit and not self._horizontal:
            target_h = max(target_h, 3*vertical_limit)
        w, h = round(target_w*preview_dpr), round(target_h*preview_dpr)
        if self._horizontal:
            h, w = w, h
        width = min(w, self._width)
        scale = width/self._width

        def pos(row):
            return max(1, round(row*scale)) if row else 0

        if self._preview is None or self._preview.shape[1] != width:
            self._preview = np.empty((pos(MAX_STITCH_LENGTH)+1, width, 4), np.uint8)
            self._dirty = 0

        def area_resize(src, dst_w, dst_h, dst=None):
            # 级联 4×/2× 整数倍 INTER_AREA（命中 OpenCV 2×/4× SIMD 盒滤快路径且零跳行混叠）；
            # 非整除边用 BORDER_REPLICATE 补齐 0..3 px，避免裁边丢弃奇宽/奇高末行末列细线；原图不变。
            cur = src
            for factor in (4, 2):
                while cur.shape[0] >= factor * dst_h and cur.shape[1] >= factor * dst_w:
                    pad_h = (-cur.shape[0]) % factor
                    pad_w = (-cur.shape[1]) % factor
                    if pad_h or pad_w:
                        cur = cv2.copyMakeBorder(cur, 0, pad_h, 0, pad_w, cv2.BORDER_REPLICATE)
                    cur = cv2.resize(cur, (cur.shape[1] // factor, cur.shape[0] // factor),
                                     interpolation=cv2.INTER_AREA)
            return cv2.resize(cur, (dst_w, dst_h), dst=dst, interpolation=cv2.INTER_AREA)

        fast_preview = self._width > 1920

        def update(start, rows):
            top, bottom = pos(start), pos(start+len(rows))
            if top < bottom:
                if fast_preview:
                    area_resize(rows, width, bottom-top, dst=self._preview[top:bottom])
                else:
                    cv2.resize(rows, (width, bottom-top), dst=self._preview[top:bottom], interpolation=cv2.INTER_AREA)

        for strip in self._backwards():
            if strip.end <= self._dirty:
                break
            update(strip.start, strip.pixels)
        self._dirty = self._last.end
        update(self._dirty, self._footer_rows)
        tail = self._tail(tail_bgra)
        update(self.length, tail)
        length = self.length+len(tail)
        ratio = min(scale, h/length)
        dst_w = max(1, round(ratio*self._width))
        dst_h = max(1, round(ratio*length))
        preview_src = self._preview[:pos(length)]
        if fast_preview:
            pixels = area_resize(preview_src, dst_w, dst_h)
        else:
            pixels = cv2.resize(preview_src, (dst_w, dst_h), interpolation=cv2.INTER_AREA)
        pixels = np.ascontiguousarray(self._rows(pixels))
        image = QImage(pixels.data, pixels.shape[1], len(pixels), pixels.strides[0], QImage.Format_ARGB32)
        image.setDevicePixelRatio(preview_dpr)
        return image
