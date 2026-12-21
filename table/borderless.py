"""无框线扫描表。先隔开表块，再用贯通的列间留白找出记录起点。"""

from bisect import bisect_right
from itertools import pairwise
from statistics import median

import numpy as np
from PySide6.QtCore import QRect

from .model import GridSpec
from .review import visual_rows


def _center(row):
    return median(t.box.center_y for t in row)


def _aligned_header(header, first, unit):
    # 跨列表头的第二个框可能居中，只要求与首列以外的一列横向相交。
    return (len(header) == 2
            and all(.6 * unit <= t.box.height <= 1.4 * unit for t in header)
            and abs(header[0].box.left - first[0].box.left) < unit
            and header[0].box.right < first[1].box.left
            and header[1].box.right <= first[-1].box.right + unit
            and any(t.box.left < header[1].box.right and header[1].box.left < t.box.right
                    for t in first[1:]))


def _bands(rows, ink, unit):
    import cv2
    # 轻微倾斜的点线可能分散到相邻像素行。先纵向接齐，再填一字以内的小缺口。
    height = max(1, round(.15 * unit))
    joined = cv2.dilate(ink, np.ones((height, 1), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_CLOSE, np.ones((1, round(.55 * unit)), np.uint8))
    width = max(t.box.right for row in rows for t in row) - min(t.box.left for row in rows for t in row)
    bars = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((1, round(.6 * width)), np.uint8))
    separators = bars.any(axis=1)
    band = []
    previous = 0
    for i, row in enumerate(rows):
        y = round(_center(row))
        gap = y - previous
        if band and (gap > 3.5 * unit or separators[previous:y].any()
                     or len(row) == 1 and gap > 2 * unit and row[0].box.width > 4 * unit):
            yield band
            band = []
        if len(row) == 1 and row[0].box.width > .6 * width:
            # 紧挨通栏正文的短小标题常独占一行。只移除与正文左端齐平的孤立框。
            if (band and len(band[-1]) == 1 and gap < 2 * unit
                    and abs(band[-1][0].box.left - row[0].box.left) < unit
                    and abs(band[-1][0].box.left - band[0][0].box.left) < unit):
                band.pop()
            if band:
                yield band
                band = []
        elif band or len(row) >= 3:
            if (not band and i and gap <= 2.5 * unit and not separators[previous:y].any()
                    and _aligned_header(rows[i-1], row, unit)):
                band.append(rows[i-1])
            band.append(row)
        previous = y
    if band:
        yield band


def _cuts(rows, ink, unit, left):
    # OCR 会把相邻数字列识别成一个框。列缝以原图墨迹为准，空白底图才用已有文字框。
    projection = ink.any(axis=0)
    if not projection.any():
        for row in rows:
            for t in row:
                projection[t.box.left-left:t.box.right-left] = True
    occupied = np.flatnonzero(projection)
    cuts = [left + int(a + b + 1) // 2 for a, b in pairwise(occupied) if b - a > .45 * unit]
    # 页首印记可能盖住序号与下一列之间的空白。用后续记录独立的首列补回被遮住的列缝。
    gaps = [(row[0].box.right, row[1].box.left) for row in rows if len(row) >= 3
            and row[0].box.left < left + unit and row[1].box.left - row[0].box.right > unit]
    if gaps:
        edge, start = min(gaps, key=lambda p: p[1])
        if cuts and cuts[0] > start:
            cuts.insert(0, (edge + start) // 2)
    return cuts


def _columns(row, cuts, unit):
    columns = set()
    for token in row:
        b = token.box
        inset = min(unit * .3, b.width / 2)
        columns.update(range(bisect_right(cuts, b.left + inset), bisect_right(cuts, b.right - inset) + 1))
    return columns


def _table(rows, ink, unit):
    if len(rows) < 2:
        return
    left = min(t.box.left for row in rows for t in row)
    right = max(t.box.right for row in rows for t in row)
    top = max(0, round(_center(rows[0]) - .5 * unit))
    bottom = min(ink.shape[0], round(_center(rows[-1]) + .5 * unit))
    block = ink[top:bottom, left:right].copy()
    block[block.mean(axis=1) > .85] = 0
    cuts = _cuts(rows, block, unit, left)
    if len(cuts) < 2:
        return
    # 两框表头参与列缝投影，但表格成立仍须表体本身提供至少两个对齐起点。
    first = 1 if len(rows[0]) == 2 else 0
    centers = [_center(row) for row in rows]
    occupied = [_columns(row, cuts, unit) for row in rows]
    # 首列为独立短标记时，允许记录中间空几格。首列本身也折行时，靠多列齐平起笔。
    dense = max(map(len, occupied[first:]))
    starts = []
    for i in range(first, len(rows)):
        cols = occupied[i]
        if len(cols) < 3:
            continue
        spaced = i > first and centers[i] - centers[i-1] > 1.45 * unit
        marker = 0 in cols and (rows[i][0].box.width <= 1.6 * unit or spaced)
        aligned = len(cols) >= .8 * dense and (0 in cols or i > first and len(occupied[i-1]) < .5 * dense)
        if marker or aligned:
            starts.append(i)
    if (len(starts) < 2 or starts[0] != first or dense < .6 * (len(cuts) + 1)
            or len(occupied[first] & occupied[starts[1]]) < 3):
        return
    # 先靠多列对齐确认表体，再按相邻记录的行距补回中间留空的行。
    pitches = [centers[b] - centers[a] for a, b in pairwise(starts) if b == a + 1]
    if pitches:
        pitch = median(pitches)
        starts.extend(i for i in range(first + 1, len(rows))
                      if len(occupied[i]) == 2 and 0 in occupied[i] and len(rows[i]) >= 2
                      and abs(centers[i] - centers[i-1] - pitch) <= .3 * unit)
    horizontal = [round((centers[i-1] + centers[i]) / 2) - top for i in sorted(starts) if i]
    rect = QRect(left, top, right - left, bottom - top)
    grid = GridSpec((0, *horizontal, rect.height()), (0, *(x-left for x in cuts), rect.width()))
    compact = grid.compact()
    if compact.column_count >= 3 and compact.row_count >= 2:
        return rect, compact


def scan_tables(pixels, tokens):
    import cv2
    if len(tokens) < 6 or any(t.pdf_text for t in tokens):
        return []
    unit = median(t.box.height for t in tokens)
    # 跨多行的竖框不能决定基线，分格时仍保留它的原文。
    rows = visual_rows([t for t in tokens if t.box.height <= 2 * unit])
    if not any(len(row) >= 3 for row in rows):
        return []
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    return [table for band in _bands(rows, ink, unit) if (table := _table(band, ink, unit))]


def _line_boxes(pixels, left, top, right, bottom, unit):
    import cv2
    gray = cv2.cvtColor(pixels[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
    ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    ys = np.flatnonzero(ink.any(axis=1))
    boxes = []
    for line in np.split(ys, np.flatnonzero(np.diff(ys) > 1) + 1):
        if len(line) < .4 * unit:
            continue
        xs = np.flatnonzero(ink[line].any(axis=0))
        boxes.append((left + int(xs[0]), top + int(line[0]), left + int(xs[-1]) + 1, top + int(line[-1]) + 1))
    return boxes


def _obscured_start(tokens, rect, grid, unit):
    # 印记贴住首行时，检测框会向上越界并吞掉邻列。只用下方独立的框确定两列字宽。
    left, cut, right = (rect.x() + x for x in grid.vertical_lines[:3])
    top = rect.y()
    first = [t for t in tokens if left <= t.box.center_x < right and top <= t.box.center_y < top + unit]
    if len(first) != 1:
        return
    box = first[0].box
    if not (box.top < top - .25 * unit and left <= box.left < cut - unit
            and cut + unit < box.right <= right and first[0].score < .9):
        return
    boxes = []
    for x, end in ((left, cut), (cut, right)):
        below = [t.box for t in tokens if top + grid.horizontal_lines[1] <= t.box.center_y < rect.bottom()
                 and x <= t.box.left < t.box.right <= end]
        if not below:
            return
        start = round(median(b.left for b in below))
        stop = round(median(b.right for b in below))
        boxes.append((start, top + round(.15 * unit), stop, top + round(.95 * unit)))
    yield first, boxes, True


def _missing_lines(pixels, tokens, scanned):
    unit = median(t.box.height for t in tokens)
    for rect, grid in scanned:
        yield from _obscured_start(tokens, rect, grid, unit)
        for y, end in pairwise(grid.horizontal_lines):
            if end - y < 3 * unit:
                continue
            top, bottom = y + rect.y(), end + rect.y()
            row = [t for t in tokens if top <= t.box.center_y < bottom]
            for x, edge in pairwise(grid.vertical_lines):
                if edge - x > 4 * unit:
                    continue
                left, right = x + rect.x(), edge + rect.x()
                cell = [t for t in row if left <= t.box.center_x < right]
                # 跨列框可能含有邻格文字，不能整框替换。
                if any(t.box.left + .3 * unit < boundary < t.box.right - .3 * unit
                       for t in row if t.box.height <= 1.8 * unit for boundary in (left, right)):
                    continue
                boxes = _line_boxes(pixels, left, top, right, bottom, unit)
                if len(boxes) >= 4 and (len(boxes) > len(visual_rows(cell)) or len(cell) > len(boxes)):
                    yield cell, boxes, False


def recover_lines(pixels, tokens, results, scanned, dpr, *, recognizer=None,
                  cancelled=None, foreground=False, should_yield=None):
    """仅首次识别时补齐显著漏行的窄格。整格通过后再替换，工作台和表格共用同一份证据。"""
    from ocr import OCRResult
    from PySide6.QtCore import QRectF
    from .session import AnalysisYielded

    if recognizer is None:
        from ocr import OCREngine
        recognizer = OCREngine()
    removed, added = set(), []
    for cell, boxes, crossed in _missing_lines(pixels, tokens, scanned):
        if cancelled is not None and cancelled.is_set():
            break
        if should_yield is not None and should_yield():
            raise AnalysisYielded()
        pad = 0 if crossed else 2
        crops = [pixels[max(0, y-pad):b+pad, max(0, x-pad):r+pad] for x, y, r, b in boxes]
        lines = recognizer.recognize_lines(crops, cancelled=cancelled, foreground=foreground)
        if cancelled is not None and cancelled.is_set():
            break
        if len(lines) != len(boxes) or any(not text.strip() or score < .9 for text, score in lines):
            continue
        if not crossed and sum(len(text) for text, _ in lines) <= sum(len(t.text) for t in cell):
            continue
        removed.update(t.source.item_id for t in cell)
        for (x, y, r, b), (text, score) in zip(boxes, lines):
            box = QRectF(x/dpr, y/dpr, (r-x)/dpr, (b-y)/dpr).toAlignedRect()
            added.append(OCRResult(box, text, float(score), polygon=((x, y), (r, y), (r, b), (x, b)),
                                   raw_index=len(results) + len(added)))
    return tuple(item for item in results if item.item_id not in removed) + tuple(added)
