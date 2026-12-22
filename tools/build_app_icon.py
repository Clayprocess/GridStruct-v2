"""从应用点阵生成 SVG 和多尺寸 ICO。修改标识后运行 python -X utf8 tools/build_app_icon.py。"""
import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from styles import tokens as T
from ui.icons import APP_ICON_SIZES, APP_ICON_DENSE_SIZE, app_icon_cells, app_icon_image

ICO = Path(__file__).resolve().parents[1] / "assets" / "app" / "gridstruct.ico"


def png_bytes(size, color):
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    # 直接取覆盖率，避免不同 CPU 反算半透明边缘的 RGB 时产生舍入差异。
    mask = app_icon_image(size, color=color).convertToFormat(QImage.Format_Alpha8)
    image = QImage(size, size, QImage.Format_RGBA8888)
    image.fill(QColor(color))
    image.bits()[3::4] = mask.constBits().tobytes()
    # PNG 的物理分辨率元数据不能随构建机器的屏幕变化。
    image.setDotsPerMeterX(3780)
    image.setDotsPerMeterY(3780)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def write_icon(path, color):
    images = [(size, png_bytes(size, color)) for size in APP_ICON_SIZES]
    # ICO 目录项直接内嵌 PNG（Vista 起支持），每个尺寸用各自按像素对齐的图形，不靠缩放。
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries, payload = b"", b""
    for size, data in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(payload))
        payload += data
    path.write_bytes(header + entries + payload)
    print(f"{path}: {', '.join(str(size) for size, _ in images)}")


def write_svg(path, size):
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">',
        '  <g fill="currentColor">',
    ]
    for x, y, side, radius in app_icon_cells(size, size >= APP_ICON_DENSE_SIZE):
        lines.append(f'    <rect x="{x}" y="{y}" width="{side}" height="{side}" rx="{radius:g}"/>')
    lines.extend(["  </g>", "</svg>", ""])
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main():
    for size in (16, 20, 24, 32):
        write_svg(ICO.with_name(f"gridstruct-{size}.svg"), size)
    write_svg(ICO.with_suffix(".svg"), 256)
    write_icon(ICO, T.APP_EXE_ICON_COLOR)
    for mode, color in T.APP_ICON_MARK.items():
        write_icon(ICO.with_name(f"gridstruct-{mode}.ico"), color)


if __name__ == "__main__":
    main()
