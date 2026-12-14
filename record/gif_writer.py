"""逐帧量化并写出局部调色板，内存用量与录制时长无关。"""
from contextlib import closing

from PIL import GifImagePlugin, Image

from .mf_writer import SECOND, frames


def export_gif(source, target, cancelled):
    with closing(frames(source)) as video, target.open("wb") as output:
        for index, (start, duration, size, pixels) in enumerate(video):
            if cancelled():
                return
            image = Image.frombytes("RGB", size, pixels, "raw", "BGRX")
            frame = image.quantize(256, method=Image.Quantize.FASTOCTREE)
            if index == 0:
                header, _ = GifImagePlugin.getheader(frame, info={"loop": 0})
                output.writelines(header)
            # GIF 只能表达百分之一秒，累计取整避免 15 fps 长录制逐渐变慢。
            end = round((start + duration) * 100 / SECOND)
            delay = (end - round(start * 100 / SECOND)) * 10
            output.writelines(GifImagePlugin.getdata(
                frame, duration=delay, include_color_table=index > 0))
        output.write(b";")
