"""静帧合并、脏矩形子帧与 2× 下采样调色板复用，流式写出低体积 GIF。"""
from contextlib import closing

import cv2
import numpy as np
from PIL import GifImagePlugin, Image

from .mf_writer import SECOND, frames

_MAX_DELAY_CS = 65535
_SCENE_CHANGE_AREA = 0.5
_MEAN_COLOR_ERR = 12.0
_MAX_COLOR_ERR = 36


def _build_palette(rgb):
    h, w = rgb.shape[:2]
    sample = rgb[::2, ::2] if w >= 64 and h >= 64 else rgb
    palette = Image.fromarray(sample).quantize(256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    lut = np.asarray(palette.getpalette()[:768], dtype=np.int16).reshape(256, 3)
    return palette, lut


def _palette_mismatch(roi_rgb, quantized, lut):
    # 抽样比对量化色差，仅在大场景切换偏色时重建局部调色板。
    step = 4 if roi_rgb.shape[0] >= 16 and roi_rgb.shape[1] >= 16 else 1
    actual = roi_rgb[::step, ::step].astype(np.int16)
    mapped = lut[np.asarray(quantized)[::step, ::step]]
    diff = np.abs(actual - mapped)
    return float(diff.mean()) > _MEAN_COLOR_ERR or int(diff.max()) > _MAX_COLOR_ERR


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
                img = Image.fromarray(rgb)
                if w >= 64 and h >= 64:
                    global_palette, global_lut = _build_palette(rgb)
                    frame = img.quantize(palette=global_palette, dither=Image.Dither.NONE)
                else:
                    frame = img.quantize(256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
                    global_palette = frame
                    global_lut = np.asarray(frame.getpalette()[:768], dtype=np.int16).reshape(256, 3)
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
            if large_change and _palette_mismatch(roi_rgb, frame, active_lut):
                if (x1 - x0) >= 64 and (y1 - y0) >= 64:
                    active_palette, active_lut = _build_palette(roi_rgb)
                    frame = roi_img.quantize(palette=active_palette, dither=Image.Dither.NONE)
                else:
                    frame = roi_img.quantize(256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
                    active_palette = frame
                    active_lut = np.asarray(frame.getpalette()[:768], dtype=np.int16).reshape(256, 3)
                active_is_global = False
            prev_pixels, prev_arr = pixels, arr
            pending = [frame, (x0, y0), start, start + duration, not active_is_global]

        if pending is not None:
            _flush_frame(output, *pending)
        output.write(b";")
