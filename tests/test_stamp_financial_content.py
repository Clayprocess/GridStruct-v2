"""自动去章不能吞掉财务文字或改变调色板中的其他颜色。"""

import os
from pathlib import Path
import sys
from threading import Event

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QLinearGradient, QPainter

from ocr import OCREngine, controller, remove_stamps, stamp_regions
from styles import tokens as T
from table.analysis import image_to_bgr
from table.deskew import straighten
from table.pages import ImagePage


@pytest.fixture(scope="module", autouse=True)
def fonts(qapp):
    if sys.platform != "win32":
        yield
        return
    # Windows 离屏插件不枚举系统字体。
    folder = Path(os.environ["WINDIR"]) / "Fonts"
    ids = [QFontDatabase.addApplicationFont(str(folder / name)) for name in ("arial.ttf", "msyh.ttc")]
    yield
    for font_id in ids:
        QFontDatabase.removeApplicationFont(font_id)


def financial_table(text, size, background):
    image = QImage(500, 260, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.drawRect(20, 20, 460, 200)
        painter.drawLine(250, 20, 250, 220)
        painter.drawLine(20, 88, 480, 88)
        font = QFont("Arial")
        font.setPixelSize(32)
        painter.setFont(font)
        painter.drawText(300, 62, "ABC")
        if text != "-80":
            font = QFont("Microsoft YaHei" if sys.platform == "win32" else "PingFang SC")
        font.setPixelSize(size)
        font.setBold(bool(background))
        painter.setFont(font)
        if background:
            cell = QRect(50, 32, 72, 40)
            painter.fillRect(cell, QColor(T.LIGHT[background]))
            painter.setPen(QColor(T.PAPER_BACKGROUND))
            painter.drawText(cell, Qt.AlignCenter, text)
        else:
            painter.setPen(QColor(T.LIGHT["destructive"]))
            painter.drawText(66, 62, text)
    return image


@pytest.mark.parametrize("text,size,background", [
    ("-80", 32, None), ("作废", 36, None),
    ("金额", 30, "table_focus"), ("金额", 30, "destructive"),
])
def test_financial_cells_survive_workbench_and_quick_ocr(text, size, background):
    image = financial_table(text, size, background)
    original = image.copy()
    page = ImagePage(image)
    rendered = page.render()
    workbench = [r.text for r in OCREngine().recognize_image(rendered)]
    worker = controller._Worker()
    delivered = []
    worker.finished.connect(lambda req, results, error: delivered.append(([r.text for r in results], error)))
    worker.recognize(controller._Request(image, Event()))
    assert delivered == [(workbench, "")]
    assert text in workbench and "ABC" in workbench
    assert not page.stamp_removal and rendered == image == original
    # 放大后字框、表头面积已超过常规章，仍需由形态拦住。
    assert not stamp_regions(image.scaledToWidth(2000))


@pytest.mark.parametrize("color", ["table_focus", "destructive"])
@pytest.mark.parametrize("width", [80, 144])
def test_large_reversed_header_is_not_a_seal(color, width):
    image = financial_table("金额", 30, color)
    cell = image.copy(50, 32, 72, 40)
    with QPainter(image) as painter:
        painter.drawImage(QRect(50, 100, width, 80), cell)
    assert not stamp_regions(image)
    assert not stamp_regions(straighten(image, -8))


@pytest.mark.parametrize("text,background", [("-80", None), ("金额", "table_focus")])
def test_two_adjacent_square_seals_leave_colored_text_intact(text, background):
    image = financial_table(text, 30, background)
    ink = QColor(T.LIGHT["destructive"])
    with QPainter(image) as painter:
        painter.setPen(Qt.NoPen)
        for x in (50, 150):
            painter.setBrush(ink)
            painter.drawRoundedRect(QRect(x, 118, 80, 80), 18, 18)
            for y in range(126, 190, 8):
                painter.fillRect(x+8, y, 64, 4, QColor(T.PAPER_BACKGROUND))
                painter.fillRect(x+8, y+4, 64, 4, ink.lighter(175))
    regions = stamp_regions(image)
    assert len(regions) == 2
    cleaned = remove_stamps(image, regions)
    assert cleaned.copy(0, 0, 500, 90) == image.copy(0, 0, 500, 90)
    for x in (50, 150):
        assert cleaned.copy(x, 118, 80, 80).isGrayscale()


@pytest.mark.parametrize("count", [1, 2])
def test_gradient_headers_with_white_text_never_count_as_stamps(count):
    image = QImage(420, 220, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    ink = QColor(T.LIGHT["destructive"])
    gradient = QLinearGradient(0, 60, 0, 140)
    gradient.setColorAt(0, ink)
    gradient.setColorAt(1, ink.lighter(175))
    font = QFont("Microsoft YaHei" if sys.platform == "win32" else "PingFang SC")
    font.setPixelSize(32)
    font.setBold(True)
    with QPainter(image) as painter:
        painter.setFont(font)
        painter.setBrush(gradient)
        for i, text in enumerate(("本期", "上期")[:count]):
            x = 60 + 92*i
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRect(x, 60, 80, 80), 16, 16)
            painter.setPen(QColor(T.PAPER_BACKGROUND))
            painter.drawText(QRect(x, 60, 80, 40), Qt.AlignCenter, text)
            painter.drawText(QRect(x, 100, 80, 40), Qt.AlignCenter, "金额")
    assert not stamp_regions(image)
    assert ImagePage(image).render() == image


def test_indexed_stamp_preserves_non_ink_pixels_and_amount():
    image = QImage(500, 260, QImage.Format_Indexed8)
    palette = [QColor(v, v, v).rgba() for v in range(256)]
    ink = QColor(T.LIGHT["table_focus"])
    palette[1:4] = [ink.rgba(), QColor(T.LIGHT["muted"]).rgba(), ink.darker(200).rgba()]
    image.setColorTable(palette)
    image.fill(255)
    pixels = np.frombuffer(image.bits(), np.uint8).reshape(260, 500)
    pixels[:20] = 2
    for radii, thickness in [((75, 55), 6), ((65, 45), 4)]:
        cv2.ellipse(pixels, (275, 126), radii, 0, 0, 360, 1, thickness)
    seal = pixels == 1
    # 抗锯齿不能直接混合调色板索引，分开绘制笔画并为叠印指定深色索引。
    strokes = np.zeros_like(pixels)
    cv2.putText(strokes, "357.80", (122, 145), cv2.FONT_HERSHEY_SIMPLEX, 2, 255, 3)
    pixels[strokes >= 128] = 20
    pixels[seal & (strokes >= 128)] = 3
    original = image_to_bgr(image)
    page = ImagePage(image)
    cleaned = page.render()
    assert page.stamp_removal
    restored = image_to_bgr(cleaned)
    assert np.array_equal(original[~seal], restored[~seal])
    assert cleaned.format() == QImage.Format_RGB32
    assert not np.ptp(restored[seal], axis=1).any()
    assert np.array_equal(image_to_bgr(image), original)
    assert [r.text for r in OCREngine().recognize_image(cleaned)] == ["357.80"]
