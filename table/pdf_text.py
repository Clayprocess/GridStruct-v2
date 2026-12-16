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
        # QtPdf 把两侧取整到同一点时，只恢复这一个点的取整范围，仍须逐字核实笔画。
        if rect.width() == 0 and rect.height() > 0:
            rect = rect.adjusted(-.5, 0, .5, 0)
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


def _covers_page(image, glyphs):
    """文字层必须逐字可见，同时不能遗漏未被原生字框覆盖的短字段。"""
    import cv2
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    pixels = np.frombuffer(gray.constBits(), np.uint8).reshape(gray.height(), gray.bytesPerLine())
    ink = cv2.threshold(pixels[:, :gray.width()], 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    remaining = ink.copy()
    for _, box, _ in glyphs:
        r = box.toAlignedRect()
        # 黑色遮盖本身就是前景。只在字框内检查笔画和底色，避免借用邻字或遮盖边缘。
        glyph = ink[r.top():r.bottom() + 1, r.left():r.right() + 1]
        if not glyph.any() or glyph.all():
            return False
        # 只有消去已解释的笔画时才容许 PDF 点坐标量化和抗锯齿误差。
        r = r.adjusted(-3, -3, 3, 3).intersected(image.rect())
        remaining[r.top():r.bottom() + 1, r.left():r.right() + 1] = 0
    stats = cv2.connectedComponentsWithStats(remaining)[2][1:]
    _, _, w, h, area = stats.T
    letters = (w >= 2) & (h >= 5) & (h <= 120) & (w <= 150) & (area >= 12)
    return not letters.any()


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
    if not glyphs or not _covers_page(image, glyphs):
        return None
    return _lines(glyphs, selection.text())
