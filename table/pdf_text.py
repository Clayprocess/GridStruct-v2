"""在分析线程独立打开 PDF，QtPdf 的选择坐标以页面左上角为原点，单位为点。"""

from ctypes import c_int
from dataclasses import replace
from math import ceil, floor
from statistics import median
from threading import Lock
from unicodedata import category, east_asian_width, normalize

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, QSizeF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtPdf import QPdfDocument

from ocr import OCREngine, OCRResult
from styles import tokens as T
from .review import slash_slope
from .session import AnalysisYielded


# 扫描页判别在提交线程，逐字取框在分析线程。PDFium 不支持跨线程同时调用。
_pdf_lock = Lock()
# 仅允许在 72 DPI 取整下可能坍缩为 0x0 的微小标点（需同基线正常字形上下文），绝不扩张隐藏数字/字母。
_TINY_ZERO_BOX_CHARS = frozenset(".,-·'`:;，。、﹣‐‑−﹒﹐")


def is_scan(path, index):
    """没有文字层的矢量页也要跳过，只有大幅位图才作为扫描件。"""
    import pypdfium2 as pdfium

    try:
        with _pdf_lock, pdfium.PdfDocument(path) as doc:
            if index >= len(doc):
                return False
            page = doc[index]
            width, height = page.get_size()
            # 横向扫描可能只覆盖竖版纸的上半页。只接受纯位图（含分片），
            # 即使文字被转成轮廓，混有矢量路径的电子页也不自动处理。
            area = 0.
            for obj in page.get_objects():
                if obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM:
                    continue
                if obj.type != pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                    return False
                left, bottom, right, top = obj.get_bounds()
                area += (right - left) * (top - bottom)
            return area >= .25 * width * height
    except (OSError, pdfium.PdfiumError):
        return False


def _page_boxes(path, index, text, size):
    """QtPdf 的逐字选择会反复解析整页。只在串行分析线程里复用一个 PDFium 文字页。"""
    import pypdfium2 as pdfium

    def point(x, y):
        # 与 QtPdf 一样按整数页尺寸转换，包含裁切原点和旋转。
        px, py = c_int(), c_int()
        if not pdfium.raw.FPDF_PageToDevice(page, 0, 0, width, height, 0, x, y, px, py):
            raise pdfium.PdfiumError("无法转换字框坐标")
        return QPointF(px.value, py.value)

    width, height = size.toSize().toTuple()
    try:
        with _pdf_lock, pdfium.PdfDocument(path) as doc:
            if index >= len(doc):
                return None
            page = doc[index]
            layer = page.get_textpage()
            # 两个 PDFium 版本的字符索引可能不同，不能把错位字框用于遮盖判断。
            if QSizeF(*page.get_size()) != size or layer.count_chars() != len(text):
                return None
            boxes = {}
            for pos, ch in enumerate(text):
                if pdfium.raw.FPDFText_GetUnicode(layer, pos) != ord(ch):
                    return None
                if not ch.isspace() and category(ch) not in ("Cf", "Cc"):
                    left, bottom, right, top = layer.get_charbox(pos)
                    boxes[pos] = QRectF(point(left, top), point(right, bottom))
            return boxes
    except (OSError, pdfium.PdfiumError):
        return None


def _glyphs(pdf, index, selection, image, path):
    size = pdf.pagePointSize(index)
    sx, sy = image.width() / size.width(), image.height() / size.height()
    text = selection.text()
    bounds = selection.bounds()
    # PDFium 可能合并同一行的框。只有一字一框时才可直接按次序配对。
    individual = len(bounds) == sum(not ch.isspace() for ch in text)
    boxes = None if individual else _page_boxes(path, index, text, size)
    bound_index = 0
    glyphs = []
    zero_expanded = []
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
        elif boxes is not None:
            rect = boxes[pos]
        else:
            part = pdf.getSelectionAtIndex(index, pos, 1)
            if part.text() != ch:
                return ()
            rect = part.boundingRectangle()
        # QtPdf 把两侧取整到同一点时，只恢复这一个点的取整范围，仍须逐字核实笔画。
        expanded_zero = False
        if rect.width() == 0 and rect.height() > 0:
            rect = rect.adjusted(-.5, 0, .5, 0)
        elif rect.height() == 0 and rect.width() > 0:
            rect = rect.adjusted(0, -.5, 0, .5)
        elif (rect.width() == 0 and rect.height() == 0
              and ch in _TINY_ZERO_BOX_CHARS
              and (rect.x() != 0 or rect.y() != 0)
              and 0 <= rect.x() < size.width() and 0 <= rect.y() < size.height()):
            rect = rect.adjusted(-.5, -.5, .5, .5)
            expanded_zero = True
        # intersected 会把倒置字框转为正宽高，必须先拒绝，否则按横坐标排序会倒读金额。
        if rect.isEmpty():
            return ()
        box = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
        box = box.intersected(QRectF(image.rect()))
        if box.isEmpty():
            return ()
        if expanded_zero:
            zero_expanded.append(len(glyphs))
        glyphs.append((ch, box, pos))
    if zero_expanded:
        zero_set = set(zero_expanded)
        normal = [glyphs[i][1] for i in range(len(glyphs)) if i not in zero_set]
        if not normal:
            return ()

        def _same_baseline_neighbor(box, nbox):
            unit = nbox.height()
            return (abs(box.center().y() - nbox.center().y()) <= 1.2 * unit
                    and max(0.0, nbox.left() - box.right(), box.left() - nbox.right()) <= 3.0 * unit)

        for idx in zero_expanded:
            box = glyphs[idx][1]
            near = (glyphs[j][1] for j in (idx - 1, idx + 1)
                    if 0 <= j < len(glyphs) and j not in zero_set)
            if not any(_same_baseline_neighbor(box, nbox) for nbox in near) and not any(
                    _same_baseline_neighbor(box, nbox) for nbox in normal):
                return ()
    return glyphs


def _adjacent(text, start, end):
    # PDFium 可在同一基线的相邻字形间插入换行。空格、遮盖字和跨栏流序不作相邻。
    return 0 < end - start <= 3 and text[start+1:end] in ("", "\r", "\n", "\r\n")


def _safe_glyph(ch):
    # 数字脚注、带圈序号和分数不能兼容分解，否则可能把注号写入 Excel 金额。
    if ch in "−﹣‐‑":
        return "-"
    if ("\uff01" <= ch <= "\uff5e" or ch in "﹐﹒"
            or "\u2e80" <= ch <= "\u2fdf" or "\uf900" <= ch <= "\ufaff"
            or "\ufb00" <= ch <= "\ufb06"):
        return normalize("NFKC", ch)
    return ch


def _number_marks(glyphs, text):
    # 逗号常低于整行，甚至更靠近下一行。只借同一数字串两侧可见数字的基线，
    # 不从可能被遮盖的原文补字，也不按整页内容流重排。
    for i, (ch, box, pos) in enumerate(glyphs):
        center = box.center().y()
        if (ch in (",", ".") and 0 < i < len(glyphs) - 1
                and glyphs[i-1][0].isdecimal() and glyphs[i+1][0].isdecimal()
                and _adjacent(text, glyphs[i-1][2], pos) and _adjacent(text, pos, glyphs[i+1][2])):
            left, right = glyphs[i-1][1], glyphs[i+1][1]
            unit = max(left.height(), right.height())
            if (abs(left.center().y() - right.center().y()) < .4 * unit
                    and left.center().x() < right.center().x()
                    and right.left() - left.right() < 3 * unit
                    and left.center().x() - .2 * unit <= box.center().x() <= right.center().x() + .2 * unit
                    and abs(center - left.center().y()) <= .9 * unit):
                center = left.center().y()
                if not left.center().x() < box.center().x() < right.center().x():
                    box = box.translated((left.right() + right.left()) / 2 - box.center().x(), 0)
        yield center, ch, box, pos


def _lines(glyphs, text):
    # 原始索引只用于核对字框和相邻关系。兼容连字展开后按等宽子框保留分格证据。
    text = text.translate(str.maketrans("\u3000\u00a0\u202f\u2009", "    "))
    normalized = [(_safe_glyph(ch), box, pos) for ch, box, pos in glyphs]
    height = median([b.height() for ch, b, _ in normalized if ch.isalnum()]
                    or [b.height() for _, b, _ in normalized])
    ordered = sorted(_number_marks(normalized, text), key=lambda g: g[0])
    band = ordered[0][2]
    rows = [[]]
    for center, ch, box, pos in ordered:
        if center - band.center().y() > .55 * height:
            rows.append([])
            band = box
        rows[-1].append((ch, box, pos))
        band = band.united(box)

    result = []
    for row in rows:
        row.sort(key=lambda g: g[1].center().x())
        chars = []
        value = ""
        line = QRectF()
        last = -1
        for ch, box, pos in row:
            if chars:
                gap = box.left() - chars[-1][2]
                prev = chars[-1][0]
                # 全角标点的墨迹可能偏在字框一侧。两个数字之间则按实际字宽
                # 折算中心距，超过一个全角字的步长就不能把列缝当作字内留白。
                wide = east_asian_width(text[last]) == "F" or east_asian_width(text[pos]) == "F"
                limit = height * (1.6 if wide else .65)
                if wide and prev.isdecimal() and ch.isdecimal():
                    width = (chars[-1][2] - chars[-1][1] + box.width()) / 2
                    # PDF 页宽高独立取整，等长的横向字距与纵向字高换算后可能相差不到半像素。
                    limit = min(height, limit - width) + .5
                number = (_adjacent(text, last, pos) and prev in "-(0123456789,."
                          and ch in "0123456789,.)" and gap <= limit)
                if not number and gap > height * .65:
                    result.append(_result(line, value, chars, len(result)))
                    chars = []
                    line, value = QRectF(), ""
                elif not number and (gap > height * .45 or (0 < pos - last <= 3 and " " in text[last+1:pos])):
                    value += " "
            line = line.united(box)
            value += ch
            width = box.width() / len(ch)
            chars.extend((part, box.left() + i * width, box.left() + (i + 1) * width)
                         for i, part in enumerate(ch) if not part.isspace())
            last = pos
        result.append(_result(line, value, chars, len(result)))
    return tuple(result)


def _result(rect, text, chars, index):
    points = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
    return OCRResult(rect.toAlignedRect(), text, 1., raw_index=index, pdf_text=True, chars=tuple(chars),
                     polygon=tuple((p.x(), p.y()) for p in points))


def _trusted_text(gray, glyphs):
    """重叠、纯色遮盖或深底反白的局部区域只能从最终像素读取，不连坐同行其余干净列。"""
    import cv2

    if not glyphs:
        return [], []
    img_h, img_w = gray.shape
    rects = []
    for _, box, _ in glyphs:
        x = max(0, min(img_w - 1, floor(box.left())))
        y = max(0, min(img_h - 1, floor(box.top())))
        xr = max(x + 1, min(img_w, ceil(box.right())))
        yb = max(y + 1, min(img_h, ceil(box.bottom())))
        rects.append((x, y, xr, yb))

    coords = np.asarray(rects, dtype=np.intp)
    xs, ys, xrs, ybs = coords[:, 0], coords[:, 1], coords[:, 2], coords[:, 3]
    ws, hs = xrs - xs, ybs - ys

    # 64 位积分图精确表示 8K 像素累加与平方和，批量求外圈均亮与格内方差。
    integral, integral_sq = cv2.integral2(gray, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    pads = np.maximum(2, hs // 8)
    px0 = np.maximum(0, xs - pads)
    py0 = np.maximum(0, ys - pads)
    px1 = np.minimum(img_w, xrs + pads)
    py1 = np.minimum(img_h, ybs + pads)

    g_sum = integral[ybs, xrs] - integral[ys, xrs] - integral[ybs, xs] + integral[ys, xs]
    g_sq = integral_sq[ybs, xrs] - integral_sq[ys, xrs] - integral_sq[ybs, xs] + integral_sq[ys, xs]
    p_sum = integral[py1, px1] - integral[py0, px1] - integral[py1, px0] + integral[py0, px0]

    g_size = (ws * hs).astype(np.float64)
    p_size = ((px1 - px0) * (py1 - py0)).astype(np.float64)
    # 反白位图没有上层字框，却能给被遮住的字制造反差。只在框外一圈判断底色。
    dark_bg = (p_sum - g_sum) < 150.0 * (p_size - g_size)

    # Popoviciu 上界：ptp <= 5 时方差必 <= 6.25；只对低方差候选精算 ptp，结果与逐字 np.ptp 完全等价。
    low_var = (g_size * g_sq - g_sum * g_sum) <= 7.0 * g_size * g_size
    flat = np.zeros(len(glyphs), dtype=bool)
    for idx in np.flatnonzero(low_var):
        x, y, xr, yb = rects[idx]
        if int(np.ptp(gray[y:yb, x:xr])) < 6:
            flat[idx] = True

    # 只比较纵向与横向均可能相交的字框：按 64px 横向分桶 + 纵向扫描线，避免每行 O(W^2) 全扫。
    # 平坦/不可见、暗底遮盖与叠字一律归入局部不可信区，绝不静默删字。
    untrusted = flat | dark_bg
    ordered = sorted(
        ((y, x, xr, yb, xr - x, yb - y, idx) for idx, (x, y, xr, yb) in enumerate(rects)),
        key=lambda item: (item[0], item[1]),
    )
    buckets = {}
    for item in ordered:
        y, x, xr, yb, w, h, idx = item
        for b in range(x >> 6, ((xr - 1) >> 6) + 1):
            active = buckets.get(b)
            if active:
                kept = []
                for other in active:
                    if other[3] <= y:
                        continue
                    kept.append(other)
                    oy, ox, oxr, oyb, ow, oh, oidx = other
                    if ox < xr and x < oxr:
                        iw = (xr if xr < oxr else oxr) - (x if x > ox else ox)
                        if iw > .35 * (w if w < ow else ow):
                            ih = (yb if yb < oyb else oyb) - (y if y > oy else oy)
                            if ih > .4 * (h if h < oh else oh):
                                untrusted[idx] = True
                                untrusted[oidx] = True
                kept.append(item)
                buckets[b] = kept
            else:
                buckets[b] = [item]

    # 不可信字沿同行紧邻短语（字距 <= 0.85 * 字高）连带送局部 OCR，不跨列缝连坐右侧干净列。
    if untrusted.any():
        band_rows = np.zeros(img_h, dtype=bool)
        for idx in np.flatnonzero(untrusted):
            _, y, _, yb = rects[idx]
            band_rows[y:yb] = True
        candidates = [item for item in ordered if band_rows[item[0]:item[3]].any()]
        candidates.sort(key=lambda item: item[1])
        changed = True
        while changed:
            changed = False
            for i, (y, x, xr, yb, _w, h, idx) in enumerate(candidates):
                if not untrusted[idx]:
                    continue
                for j in range(i + 1, len(candidates)):
                    oy, ox, oxr, oyb, _ow, oh, oidx = candidates[j]
                    span = h if h > oh else oh
                    if ox - xr > .85 * span:
                        break
                    v_slack = max(2, int(.15 * span))
                    if not untrusted[oidx] and (yb if yb < oyb else oyb) + v_slack > (y if y > oy else oy):
                        untrusted[oidx] = True
                        changed = True
                for j in range(i - 1, -1, -1):
                    oy, ox, oxr, oyb, _ow, oh, oidx = candidates[j]
                    span = h if h > oh else oh
                    if x - oxr > .85 * span:
                        if x - ox > 4 * span:
                            break
                        continue
                    v_slack = max(2, int(.15 * span))
                    if not untrusted[oidx] and (yb if yb < oyb else oyb) + v_slack > (y if y > oy else oy):
                        untrusted[oidx] = True
                        changed = True

    visible = [glyph for glyph, skip in zip(glyphs, untrusted) if not skip]
    hidden_boxes = [rects[idx] for idx in np.flatnonzero(untrusted)]
    return visible, hidden_boxes


def _image_regions(rgba, gray, glyphs, hidden_boxes):
    """消去彩色图形、直线和已解释的字形，把剩余笔画聚成局部识别区。"""
    import cv2
    height = max(10, round(median(box.height() for _, box, _ in glyphs)))
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    r, g, b, _ = cv2.split(rgba)
    saturation = cv2.max(cv2.max(b, g), r) - cv2.min(cv2.min(b, g), r)
    # 深色彩字也有高饱和度。仅消去明显大于正文的紧凑图形，保留章旁的独立字形。
    colored = cv2.inRange(saturation, 46, 255)
    ink[colored != 0] = 0
    colored[gray >= 180] = 0
    contours, _ = cv2.findContours(colored, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        _, _, w, h = cv2.boundingRect(contour)
        if h > 1.5 * height and .8 * h <= w <= 1.25 * h and cv2.contourArea(contour) > .4 * w * h:
            cv2.drawContours(colored, [contour], -1, 0, cv2.FILLED)
    ink |= colored
    size = max(60, height * 3) | 1
    for shape in ((1, size), (size, 1)):
        ink -= cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones(shape, np.uint8))
    # 只在最终页面像素上判断，页外、被裁掉和被遮住的路径不参与补字。
    original = ink.copy()
    marks = np.zeros_like(ink)
    if hidden_boxes:
        # 仅连通触及不可信框的局部暗块，先用 5px 竖向开运算滤除表格横线，避免沿格线连坐其余列。
        bands = []
        for x, y, xr, yb in sorted(hidden_boxes, key=lambda b: b[1]):
            if bands and y <= bands[-1][1]:
                bands[-1][1] = max(bands[-1][1], yb)
                bands[-1][2].append((x, y, xr, yb))
            else:
                bands.append([y, yb, [(x, y, xr, yb)]])
        pad_y = max(4, height // 2)
        block_kernel = np.ones((5, 1), np.uint8)
        for y0, y1, band_boxes in bands:
            sy0 = max(0, y0 - pad_y)
            sy1 = min(gray.shape[0], y1 + pad_y)
            dark = cv2.morphologyEx((gray[sy0:sy1] < 180).astype(np.uint8), cv2.MORPH_OPEN, block_kernel)
            _, labels = cv2.connectedComponents(dark)
            hit = set()
            for x, y, xr, yb in band_boxes:
                marks[y:yb, x:xr] = 255
                ink[max(0, y-3):yb+3, max(0, x-3):xr+3] = 0
                found = np.unique(labels[y - sy0:yb - sy0, x:xr])
                hit.update(int(label) for label in found if label)
            if hit:
                marks[sy0:sy1][np.isin(labels, tuple(hit))] = 255
    for _, box, _ in glyphs:
        x, y, xr, yb = floor(box.left()), floor(box.top()), ceil(box.right()), ceil(box.bottom())
        ink[max(0, y-3):yb+3, max(0, x-3):xr+3] = 0

    # 成行的小字也保留。独立图形须有字形尺度和笔画，不能漏掉孤立的位图数字。
    slashes = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(ink)[2][1:].tolist():
        if w < 2 or h < 5 or area < 12 or w > 4*h or h > 10*w or area >= .72*w*h:
            continue
        part = ink[y:y+h, x:x+w]
        if min(part[0].mean(), part[-1].mean(), part[:, 0].mean(), part[:, -1].mean()) > 190:
            continue
        # 膨胀前逐笔判别。用未抹字的邻域排除日期、文字残笔和多笔画符号。
        if .5 * height <= h <= 2 * height and not marks[y:y+h, x:x+w].any() and slash_slope(part, min_slope=.46):
            pad = max(3, h // 3)
            neighborhood = original[max(0, y-pad):y+h+pad, max(0, x-pad):x+w+pad]
            if cv2.countNonZero(neighborhood) == area:
                slashes.append(QRect(x, y, w, h))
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
    return regions, slashes


def _supplement(image, regions, native, on_stage, recognizer=None, *,
                cancelled=None, foreground=False, should_yield=None):
    # 裁区四周留白供检测器找行，擦掉留白中已有的字，避免相邻字段重复入表。
    engine = OCREngine() if recognizer is None else recognizer
    results = list(native)
    for region in regions:
        if cancelled is not None and cancelled.is_set():
            return None
        if should_yield is not None and should_yield():
            raise AnalysisYielded()
        rect = region.intersected(image.rect())
        crop = image.copy(rect)
        with QPainter(crop) as painter:
            for item in native:
                if item.box.intersects(rect):
                    painter.fillRect(item.box.translated(-rect.topLeft()), QColor(T.PAPER_BACKGROUND))
        dx, dy = rect.x(), rect.y()
        for item in engine.recognize_image(crop, on_stage=on_stage, cancelled=cancelled, foreground=foreground):
            results.append(replace(item, raw_index=len(results), box=item.box.translated(dx, dy),
                                   polygon=tuple((x+dx, y+dy) for x, y in item.polygon),
                                   chars=tuple((ch, l+dx, r+dx) for ch, l, r in item.chars)))
        if cancelled is not None and cancelled.is_set():
            return None
    return tuple(results)


def read_pdf_text(path, index, expected, image, *, on_stage=None, recognizer=None,
                  cancelled=None, foreground=False, should_yield=None):
    """原生字框与局部补识统一使用页面像素坐标，无法可靠映射时交给整页 OCR。"""
    import cv2
    if cancelled is not None and cancelled.is_set():
        return None
    pdf = QPdfDocument(None)
    if pdf.load(path) != QPdfDocument.Error.None_ or index >= pdf.pageCount():
        return None
    selection = pdf.getAllText(index)
    # 文件可能在渲染后被替换，不把另一版文字套到旧图上。
    if selection.text() != expected:
        return None
    glyphs = _glyphs(pdf, index, selection, image, path)
    if not glyphs:
        return None
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(rgba.constBits(), np.uint8).reshape(image.height(), image.width(), 4)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGBA2GRAY)
    visible, hidden_boxes = _trusted_text(gray, glyphs)
    if not visible:
        return None
    regions, slashes = _image_regions(pixels, gray, visible, hidden_boxes)
    native = _lines(visible, expected)
    # 图形没有文字层；保留独立的补识框，在相邻裁区中也和已有字形一样遮去。
    marks = tuple(OCRResult(box, "/", .99, raw_index=len(native) + i) for i, box in enumerate(slashes))
    return _supplement(image, regions, native + marks, on_stage, recognizer=recognizer,
                       cancelled=cancelled, foreground=foreground, should_yield=should_yield)
