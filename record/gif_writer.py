"""静帧合并、脏矩形子帧与无漏色调色板复用，流式写出低体积 GIF。"""
from contextlib import closing

import cv2
import numpy as np
from PIL import GifImagePlugin, Image

from .mf_writer import SECOND, frames

_MAX_DELAY_CS = 65535
_SCENE_CHANGE_AREA = 0.5
_MEAN_COLOR_ERR = 12.0
_MAX_COLOR_ERR = 36


def _quantize_full(img):
    # 全像素 FASTOCTREE 量化，避免抽样跳行/跳列漏掉 1px 细线色。
    frame = img.quantize(256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    lut = np.asarray(frame.getpalette()[:768], dtype=np.uint8).reshape(256, 3)
    channels = (lut[:, 0].copy(), lut[:, 1].copy(), lut[:, 2].copy())
    return frame, channels


def _palette_mismatch(roi_rgb, quantized, lut_channels):
    # OpenCV SIMD 逐像素核对脏区色差，不漏任何 1px/小块新色且避免 NumPy 标量索引开销。
    idx = np.asarray(quantized)
    peak = 0.0
    total_mean = 0.0
    diffs = []
    for channel, table in zip(cv2.split(roi_rgb), lut_channels):
        diff = cv2.absdiff(channel, cv2.LUT(idx, table))
        channel_max = cv2.minMaxLoc(diff)[1]
        if channel_max > _MAX_COLOR_ERR:
            return True
        if channel_max > peak:
            peak = channel_max
        diffs.append(diff)
    if peak <= _MEAN_COLOR_ERR:
        return False
    for diff in diffs:
        total_mean += cv2.mean(diff)[0]
    return (total_mean / 3.0) > _MEAN_COLOR_ERR


def _flush_frame(output, frame, offset, start, stop, include_color_table):
    # GIF 只能表达百分之一秒，累计取整避免 15 fps 长录制逐渐变慢。
    delay = (round(stop * 100 / SECOND) - round(start * 100 / SECOND)) * 10
    output.writelines(GifImagePlugin.getdata(
        frame, offset=offset, duration=delay, include_color_table=include_color_table))


def export_gif(source, target, cancelled):
    with closing(frames(source)) as video, target.open("wb") as output:
        prev_pixels = None
        prev_arr = None
        pending = None
        global_palette = None
        global_lut = None
        active_palette = None
        active_lut = None
        active_is_global = True
        for start, duration, size, pixels in video:
            if cancelled():
                return
            if prev_pixels is not None and pixels == prev_pixels:
                if (round((start + duration) * 100 / SECOND) - round(pending[2] * 100 / SECOND)) <= _MAX_DELAY_CS:
                    pending[3] = start + duration
                    continue
            w, h = size
            arr = np.frombuffer(pixels, dtype=np.uint8).reshape(h, w, 4)
            if prev_arr is None:
                rgb = cv2.cvtColor(arr, cv2.COLOR_BGRA2RGB)
                frame, global_lut = _quantize_full(Image.fromarray(rgb))
                global_palette = frame
                active_palette, active_lut, active_is_global = global_palette, global_lut, True
                header, _ = GifImagePlugin.getheader(frame, info={"loop": 0})
                output.writelines(header)
                prev_pixels, prev_arr = pixels, arr
                pending = [frame, (0, 0), start, start + duration, False]
                continue

            delta = cv2.absdiff(arr, prev_arr)
            bx, by, bw, bh = cv2.boundingRect(delta.reshape(h, w * 4))
            if bw == 0 or bh == 0:
                if (round((start + duration) * 100 / SECOND) - round(pending[2] * 100 / SECOND)) <= _MAX_DELAY_CS:
                    pending[3] = start + duration
                    continue
                x0, y0, x1, y1 = 0, 0, 1, 1
            else:
                x0, y0 = bx // 4, by
                x1, y1 = (bx + bw + 3) // 4, by + bh

            _flush_frame(output, *pending)
            roi_rgb = cv2.cvtColor(arr[y0:y1, x0:x1], cv2.COLOR_BGRA2RGB)
            roi_img = Image.fromarray(roi_rgb)
            large_change = (x1 - x0) * (y1 - y0) > w * h * _SCENE_CHANGE_AREA
            if large_change and not active_is_global:
                # 大切屏时优先尝试回到全局调色板，省去局部色表开销。
                candidate = roi_img.quantize(palette=global_palette, dither=Image.Dither.NONE)
                if not _palette_mismatch(roi_rgb, candidate, global_lut):
                    frame = candidate
                    active_palette, active_lut, active_is_global = global_palette, global_lut, True
                    prev_pixels, prev_arr = pixels, arr
                    pending = [frame, (x0, y0), start, start + duration, False]
                    continue
            frame = roi_img.quantize(palette=active_palette, dither=Image.Dither.NONE)
            include_color_table = not active_is_global
            if _palette_mismatch(roi_rgb, frame, active_lut):
                frame, local_lut = _quantize_full(roi_img)
                include_color_table = True
                # 仅在大面积场景切换时替换后续复用调色板，小块新色只写当前子帧局部色表。
                if large_change:
                    active_palette, active_lut, active_is_global = frame, local_lut, False
            prev_pixels, prev_arr = pixels, arr
            pending = [frame, (x0, y0), start, start + duration, include_color_table]

        if pending is not None:
            _flush_frame(output, *pending)
        output.write(b";")
