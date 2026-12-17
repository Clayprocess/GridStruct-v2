"""在分析线程独立打开 PDF，QtPdf 的选择坐标以页面左上角为原点，单位为点。"""

from dataclasses import replace
from statistics import median
from unicodedata import category

import numpy as np
from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtPdf import QPdfDocument

from ocr import OCREngine, OCRResult
from styles import tokens as T


def _glyphs(pdf, index, selection, image):
    size = pdf.pagePointSize(index)
    sx, sy = image.width() / size.width(), image.height() / size.height()
    text = selection.text()
    bounds = selection.bounds()
    # PDFium 可能合并同一行的框。只有一字一框时才可直接按次序配对。
    individual = len(bounds) == sum(not ch.isspace() for ch in text)
    bound_index = 0
    glyphs = []
    for pos, ch in enumerate(text):
        if ch.isspace():
            continue
        if category(ch) in ("Cf", "Cc"):
            bound_index += 1
            continue
        if ch == "\ufffd" or category(ch).startswith("C") or ord(ch) > 0xffff:
            return ()
        if individual:
            rect = bounds[bound_index].boundingRect()
            bound_index += 1
        else:
            part = pdf.getSelectionAtIndex(index, pos, 1)
            if part.text() != ch:
                return ()
            rect = part.boundingRectangle()
        # QtPdf 把两侧取整到同一点时，只恢复这一个点的取整范围，仍须逐字核实笔画。
        if rect.width() == 0 and rect.height() > 0:
            rect = rect.adjusted(-.5, 0, .5, 0)
        elif rect.height() == 0 and rect.width() > 0:
            rect = rect.adjusted(0, -.5, 0, .5)
        box = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
        box = box.intersected(QRectF(image.rect()))
        if box.isEmpty():
            return ()
        glyphs.append((ch, box, pos))
    return glyphs


def _lines(glyphs, text):
    # 内容流可以先写第二行，也可以逐列写。先按字框中心聚行，再按横坐标排序。
    height = median(box.height() for _, box, _ in glyphs)
    ordered = sorted(glyphs, key=lambda g: g[1].center().y())
    band = ordered[0][1]
    rows = [[]]
    for glyph in ordered:
        box = glyph[1]
        if box.center().y() - band.center().y() > .55 * height:
            rows.append([])
            band = box
        rows[-1].append(glyph)
        band = band.united(box)

    result = []
    for row in rows:
        row.sort(key=lambda g: g[1].center().x())
        value, line, last = row[0]
        chars = [(value, line.left(), line.right())]
        for ch, box, pos in row[1:]:
            gap = box.left() - chars[-1][2]
            if gap > height * .65:
                result.append(_result(line, value, chars, len(result)))
                chars = []
                line, value = box, ""
            elif gap > height * .45 or (pos - last <= 3 and " " in text[last + 1:pos]):
                value += " "
            line = line.united(box)
            value += ch
            chars.append((ch, box.left(), box.right()))
            last = pos
        result.append(_result(line, value, chars, len(result)))
    return tuple(result)


def _result(rect, text, chars, index):
    points = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
    return OCRResult(rect.toAlignedRect(), text, 1., raw_index=index, pdf_text=True, chars=tuple(chars),
                     polygon=tuple((p.x(), p.y()) for p in points))


def _visible_glyphs(gray, glyphs):
    # 只在字框内看局部反差，兼容反白和浅灰字。纯色覆盖下的原文绝不交给复核或导出。
    visible = []
    for glyph in glyphs:
        x, y, w, h = glyph[1].toAlignedRect().getRect()
        if np.ptp(gray[y:y+h, x:x+w]) >= 6:
            visible.append(glyph)
    return visible


def _image_regions(rgba, gray, glyphs):
    """消去彩色图形、直线和已解释的字形，把剩余笔画聚成局部识别区。"""
    import cv2
    height = max(10, round(median(box.height() for _, box, _ in glyphs)))
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    r, g, b, _ = cv2.split(rgba)
    saturation = cv2.max(cv2.max(b, g), r) - cv2.min(cv2.min(b, g), r)
    ink[saturation > 45] = 0
    size = max(60, height * 3) | 1
    for shape in ((1, size), (size, 1)):
        ink -= cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones(shape, np.uint8))
    for _, box, _ in glyphs:
        x, y, w, h = box.toAlignedRect().getRect()
        ink[max(0, y-3):y+h+3, max(0, x-3):x+w+3] = 0

    # 成行的小字也保留。独立图形须有字形尺度和笔画，不能漏掉孤立的位图数字。
    marks = np.zeros_like(ink)
    for x, y, w, h, area in cv2.connectedComponentsWithStats(ink)[2][1:].tolist():
        if w < 2 or h < 5 or area < 12 or w > 4*h or h > 10*w or area >= .72*w*h:
            continue
        part = ink[y:y+h, x:x+w]
        if min(part[0].mean(), part[-1].mean(), part[:, 0].mean(), part[:, -1].mean()) > 190:
            continue
        marks[y:y+h, x:x+w] = 255
    padding = max(16, height // 2)
    joined = cv2.dilate(marks, np.ones((height + 1, 2 * height + 1), np.uint8))
    regions = []
    for x, y, w, h, _ in cv2.connectedComponentsWithStats(joined)[2][1:].tolist():
        ys, xs = np.nonzero(marks[y:y+h, x:x+w])
        width, depth = int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1
        if width < .5*height and depth < .55*height:
            continue
        # 相邻图块的留白也可能覆盖同一个字，合并相交裁区，避免重复识别。
        rect = QRect(x, y, w, h).adjusted(-padding, -padding, padding, padding)
        for other in reversed(regions):
            if rect.intersects(other):
                rect = rect.united(other)
                regions.remove(other)
        regions.append(rect)
    return regions


def _supplement(image, regions, native, on_stage):
    # 裁区四周留白供检测器找行，擦掉留白中已有的字，避免相邻字段重复入表。
    results = list(native)
    for region in regions:
        rect = region.intersected(image.rect())
        crop = image.copy(rect)
        with QPainter(crop) as painter:
            for item in native:
                if item.box.intersects(rect):
                    painter.fillRect(item.box.translated(-rect.topLeft()), QColor(T.PAPER_BACKGROUND))
        dx, dy = rect.x(), rect.y()
        for item in OCREngine().recognize_image(crop, on_stage=on_stage):
            results.append(replace(item, raw_index=len(results), box=item.box.translated(dx, dy),
                                   polygon=tuple((x+dx, y+dy) for x, y in item.polygon),
                                   chars=tuple((ch, l+dx, r+dx) for ch, l, r in item.chars)))
    return tuple(results)


def read_pdf_text(path, index, expected, image, *, on_stage=None):
    """原生字框与局部补识统一使用页面像素坐标，无法可靠映射时交给整页 OCR。"""
    import cv2
    pdf = QPdfDocument(None)
    if pdf.load(path) != QPdfDocument.Error.None_ or index >= pdf.pageCount():
        return None
    selection = pdf.getAllText(index)
    # 文件可能在渲染后被替换，不把另一版文字套到旧图上。
    if selection.text() != expected:
        return None
    glyphs = _glyphs(pdf, index, selection, image)
    if not glyphs:
        return None
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(rgba.constBits(), np.uint8).reshape(image.height(), image.width(), 4)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGBA2GRAY)
    visible = _visible_glyphs(gray, glyphs)
    if len(visible) < .95 * len(glyphs):
        return None
    regions = _image_regions(pixels, gray, visible)
    return _supplement(image, regions, _lines(visible, expected), on_stage)
