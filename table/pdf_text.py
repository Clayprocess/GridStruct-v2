"""在分析线程独立打开 PDF，QtPdf 的选择坐标以页面左上角为原点，单位为点。"""

from unicodedata import category

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage
from PySide6.QtPdf import QPdfDocument

from ocr import OCRResult


def _glyphs(pdf, index, selection, image):
    size = pdf.pagePointSize(index)
    sx, sy = image.width() / size.width(), image.height() / size.height()
    text = selection.text()
    bounds = selection.bounds()
    # PDFium 可能合并同一行的框。只有一字一框时才可直接按次序配对。
    individual = len(bounds) == sum(not ch.isspace() for ch in text)
    glyphs = []
    for pos, ch in enumerate(text):
        if ch.isspace():
            continue
        if ch == "\ufffd" or category(ch).startswith("C") or ord(ch) > 0xffff:
            return ()
        if individual:
            rect = bounds[len(glyphs)].boundingRect()
        else:
            part = pdf.getSelectionAtIndex(index, pos, 1)
            if part.text() != ch:
                return ()
            rect = part.boundingRectangle()
        box = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
        box = box.intersected(QRectF(image.rect()))
        if box.isEmpty():
            return ()
        glyphs.append((ch, box, pos))
    return glyphs


def _lines(glyphs, text):
    # PDF 的换行符可能出现在两个相邻字之间，也可能只用空格分隔相距很远的两栏。
    result = []
    value, line, last = glyphs[0]
    previous = line
    chars = [(value, line.left(), line.right())]
    for ch, box, pos in glyphs[1:]:
        gap = box.left() - previous.right()
        height = max(line.height(), box.height())
        if (gap > height or box.center().x() < previous.center().x()
                or box.top() > line.bottom() or box.bottom() < line.top()):
            result.append(_result(line, value, chars, len(result)))
            line, value, chars = box, "", []
        elif " " in text[last + 1:pos] or gap > height * .45:
            value += " "
        line = line.united(box)
        value += ch
        chars.append((ch, box.left(), box.right()))
        previous, last = box, pos
    result.append(_result(line, value, chars, len(result)))
    return tuple(result)


def _result(rect, text, chars, index):
    points = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
    return OCRResult(rect.toAlignedRect(), text, 1., raw_index=index, chars=tuple(chars),
                     polygon=tuple((p.x(), p.y()) for p in points))


def _covers_page(image, results):
    """扫描页可能只有页码或水印是电子文字，检查还有多少字形大小的墨迹在文字层之外。"""
    import cv2
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    pixels = np.frombuffer(gray.constBits(), np.uint8).reshape(gray.height(), gray.bytesPerLine())
    ink = cv2.threshold(pixels[:, :gray.width()], 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    covered = np.zeros_like(ink)
    visible = 0
    for result in results:
        r = result.box.adjusted(-3, -3, 3, 3).intersected(image.rect())
        area = np.s_[r.top():r.bottom() + 1, r.left():r.right() + 1]
        visible += int(ink[area].any())
        covered[area] = 1
    if visible < .9 * len(results):
        return False
    stats = cv2.connectedComponentsWithStats(ink)[2][1:]
    x, y, w, h, area = stats.T
    letters = (w >= 2) & (h >= 5) & (h <= 120) & (w <= 150) & (area >= 12)
    matched = covered[y + h // 2, x + w // 2][letters]
    return np.count_nonzero(matched == 0) <= max(3, len(matched) * .15)


def read_pdf_text(path, index, expected, image):
    """返回原生 OCRResult 证据，无法可靠映射到本页时整页交给 OCR。"""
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
    results = _lines(glyphs, selection.text())
    return results if _covers_page(image, results) else None
