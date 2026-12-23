"""无框线扫描表。先隔开表块，再用贯通的列间留白找出记录起点。"""

from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise, zip_longest
import re
from statistics import median

import numpy as np
from PySide6.QtCore import QRect

from .model import GridSpec, Rect
from .review import RecordGrid, visual_rows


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


_TOTAL_LABEL_RE = re.compile(
    r"(?:合\s*计|小\s*计|总\s*计|\b(?:grand\s+)?(?:sub\s*[-]?\s*)?total\b)",
    re.IGNORECASE,
)
_NUMERIC_TOKEN_RE = re.compile(r"^[+-¥￥$€£(（]?\d[\d,.]*(?:\.\d+)?[)）%]?$")
_YEAR_HEADER_RE = re.compile(r"(?:19|20)\d{2}")


def _horizontal_bars(rows, ink, unit):
    import cv2
    # 轻微倾斜的点线可能分散到相邻像素行。先纵向接齐，再填一字以内的小缺口。
    height = max(1, round(.15 * unit))
    joined = cv2.dilate(ink, np.ones((height, 1), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_CLOSE, np.ones((1, round(.55 * unit)), np.uint8))
    width = max(t.box.right for row in rows for t in row) - min(t.box.left for row in rows for t in row)
    return cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((1, round(.6 * width)), np.uint8))


def _x_aligned_pairs(upper, lower, unit):
    tol = .25 * unit
    return sum(
        1 for a in upper
        if any(a.box.left - tol < b.box.right and b.box.left - tol < a.box.right for b in lower)
    )


def _column_bands(band, unit):
    # 从表内全部多列行汇总列区间，避免末行明细金额为空时丢失该列锚点。
    spans = sorted((t.box.left, t.box.right) for r in band if len(r) >= 2 for t in r)
    merged = []
    for left, right in spans:
        if merged and left <= merged[-1][1] + .25 * unit:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def _is_total_row(row):
    # 合计标签在行首且右侧有数值；表尾「合计」列名（项目｜2024｜…｜合计）不在行首，不算。
    return (len(row) >= 2 and bool(_TOTAL_LABEL_RE.search(row[0].text))
            and any(_NUMERIC_TOKEN_RE.fullmatch(t.text.strip()) for t in row[1:]))


def _heads_next_table(row, below, separators, unit):
    """行首合计行是否其实是下一张表的表头，如「合计｜2024｜2025｜2026」。

    年份区间的整数合计（合计｜40｜2000｜2011）很常见，三线表合计行下方又常是底线，
    所以须右侧全是年份、且下方紧跟两行同列数据（常规行距、中间无横线）才算表头。
    """
    if len(below) < 2 or not all(_YEAR_HEADER_RE.fullmatch(t.text.strip()) for t in row[1:]):
        return False
    previous = round(_center(row))
    for r in below[:2]:
        y = round(_center(r))
        if y - previous > 2.5 * unit or separators[previous:y].any() or _x_aligned_pairs(r, row, unit) < 2:
            return False
        previous = y
    return True


def _is_table_rule(band, row, below, separators, unit):
    """三线表的表头下横线与合计上横线两侧列区间对齐，属于表内分隔而非多表边界。"""
    if len(row) < 2:
        return False
    upper = next((r for r in reversed(band) if len(r) >= 2), band[-1])
    if len(upper) < 2:
        return False
    if _is_total_row(row) and not _heads_next_table(row, below, separators, unit):
        bands = _column_bands(band, unit)
        tol = .25 * unit
        hits = sum(
            1 for left, right in bands
            if any(left - tol < t.box.right and t.box.left - tol < right for t in row)
        )
        left, right = bands[0][0] - unit, bands[-1][1] + unit
        return hits >= 2 and all(left <= t.box.center_x <= right for t in row)
    if len(band) == 1 and _x_aligned_pairs(row, upper, unit) >= 2:
        left = min(t.box.left for t in upper) - unit
        right = max(t.box.right for t in upper) + unit
        return len(row) <= len(upper) + 1 and all(left <= t.box.center_x <= right for t in row)
    return False


def _bands(rows, bars, unit):
    width = max(t.box.right for row in rows for t in row) - min(t.box.left for row in rows for t in row)
    separators = bars.any(axis=1)
    band = []
    previous = 0
    for i, row in enumerate(rows):
        y = round(_center(row))
        gap = y - previous
        has_rule = bool(separators[previous:y].any())
        split_rule = has_rule and not (band and _is_table_rule(band, row, rows[i + 1:], separators, unit))
        if band and (gap > 3.5 * unit or split_rule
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
            if (not band and i and gap <= 2.5 * unit and not has_rule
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
    # 含合计/小计/总计/Total 且带数值的末行（即使仅占 2 列且行距略宽）并入表尾。
    last = len(rows) - 1
    if last > first and last not in starts and len(occupied[last]) >= 2 and _is_total_row(rows[last]):
        starts.append(last)
    horizontal = [round((centers[i-1] + centers[i]) / 2) - top for i in sorted(starts) if i]
    rect = QRect(left, top, right - left, bottom - top)
    grid = GridSpec((0, *horizontal, rect.height()), (0, *(x-left for x in cuts), rect.width()))
    compact = grid.compact()
    if compact.column_count >= 3 and compact.row_count >= 2:
        return rect, compact


@dataclass(frozen=True, slots=True)
class _Record:
    start: int
    end: int
    fields: list


def _fields(row, ink, unit):
    # 同一基线的多个窄格常粘成一个 OCR 框。只取字身，避开上下附行和分隔线。
    y = round(_center(row))
    pad = round(.4 * unit)
    left, right = row[0].box.left, max(t.box.right for t in row)
    xs = np.flatnonzero(ink[max(0, y-pad):y+pad, left:right].any(axis=0))
    if not xs.size:
        return _column_bands([row], unit)
    runs = np.split(xs, np.flatnonzero(np.diff(xs) > .45 * unit) + 1)
    return [(left + int(run[0]), left + int(run[-1]) + 1) for run in runs]


def _aligned_fields(run, fields, unit):
    # 页眉印记可能在首行右边多出几框。缺失的末格只在首行与后续行都能印证时补回。
    first, previous = run[0].fields, run[-1].fields
    if len(fields) > len(first):
        return False
    restored = len(fields) == len(previous) + 1 == len(first)
    if len(run) > 1 and len(fields) != len(previous) and not restored:
        return False
    # 靠左、居中、靠右三种对齐均可，但不能只靠长框覆盖多列来证明对齐。
    return all(min(abs(a - c), abs(b - d), abs(a + b - c - d) / 2) <= .8 * unit
               for (a, b), (c, d) in zip(first, fields))


def _record_runs(rows, separators, ink, unit):
    if not separators.any():
        return
    centers = [round(_center(row)) for row in rows]
    # 通栏附注的笔画也可能连成横线，只认位于相邻字身之间的分隔。
    pad = round(.55 * unit)
    ruled = [False] + [separators[a+pad:b-pad].any() for a, b in pairwise(centers)]
    run = []
    for i, row in enumerate(rows):
        if len(row) < 2 or (run and i <= run[-1].end):
            continue
        fields = _fields(row, ink, unit)
        if len(fields) < 3:
            continue
        end = i
        for j in range(i + 1, len(rows)):
            if ruled[j] or centers[j] - centers[j-1] > 1.9 * unit or rows[j][0].box.height > 1.5 * unit:
                break
            if len(rows[j]) > 2 or (len(rows[j]) == 2 and rows[j][0].box.width < 5 * unit):
                break
            end = j
        if run and not (run[-1].end + 1 == i and ruled[i] and centers[i] - centers[i-1] <= 3.5 * unit
                        and _aligned_fields(run, fields, unit)):
            yield run
            run = []
        run.append(_Record(i, end, fields))
    if run:
        yield run


def _bridges_gutter(token, cuts, unit):
    # 框虽跨列，逐字位置却在列界留出明显空白时，是相邻格的折行粘在一起。
    return any(token.box.left + unit < x < token.box.right - .3 * unit
               and not any(a <= x <= b and b - a >= .45 * unit
                           for (_, _, a), (_, b, _) in pairwise(token.chars))
               for x in cuts)


def _note_anchors(record, rows, cuts, rect):
    # 一笔可以完全没有附行；只把同起点的跨列长行及其续行挂到邻近短标记。
    main = rows[record.start]
    tails = [[t for t in row if t.box.left <= rect.right()]
             for row in rows[record.start+1:record.end+1]]
    tails = [line for line in tails if line]
    if not tails:
        return
    unit = median(t.box.height for t in main)
    left = tails[0][0].box.left
    if any(len(line) >= len(main) or abs(line[0].box.left - left) > unit for line in tails):
        return
    if not any(_bridges_gutter(line[0], cuts, unit) for line in tails):
        return
    right = max(line[0].box.right for line in tails)
    marker = next((t for t in main if left - unit <= t.box.left < right + 2 * unit
                   and t.box.width <= 2 * unit), None)
    x = (marker.box.center_x if marker else left) - rect.x()
    for line in tails:
        for token in line:
            box = token.box
            yield Rect(box.left - rect.x(), box.top - rect.y(), box.right - rect.x(), box.bottom - rect.y()), x


def _record_table(run, rows, separators, unit):
    if len(run) < 2:
        return
    first, last = run[0].start, run[-1].end
    if len(run) == 2:
        # 只有表头和一笔时还需笔末横线；孤立表头线不能把普通表的首笔截走。
        y = _center(rows[last])
        stop = y + 2 * unit
        if last + 1 < len(rows):
            stop = min(stop, _center(rows[last+1]) - .55 * unit)
        if not separators[round(y + .55 * unit):round(stop)].any():
            return
    # 仅靠段内字间留白可能把同一段问答拆成多列，至少有一条主行须有独立文字框佐证。
    if not any(len(rows[r.start]) >= 3 for r in run):
        return
    bands = []
    for column in zip_longest(*(r.fields for r in run)):
        spans = [span for span in column if span is not None]
        if len(spans) >= 2:
            bands.append((min(a for a, _ in spans), max(b for _, b in spans)))
    # 各笔的公共列缝也要足够宽，不能把彼此错开的词间距当成稳定列界。
    if any(c - b < .45 * unit for (_, b), (c, _) in pairwise(bands)):
        return
    cuts = [(b + c) // 2 for (_, b), (c, _) in pairwise(bands)]
    # 首行右侧超出重复列范围的独立印记不入表。附注可能比整条主行还宽，仍保留原框。
    body = [t for row in rows[first:last+1] for t in row if t.box.left < bands[-1][1] + unit]
    left, right = min(t.box.left for t in body), max(t.box.right for t in body)
    # 编号、短标签加一段正文也能逐行左对齐。独立字段起点应分布到版面的右半边。
    if bands[-1][0] - bands[0][0] < .5 * (right - left):
        return
    top, bottom = min(t.box.top for t in body), max(t.box.bottom for t in body)
    ys = [round((_center(rows[a.end]) + _center(rows[b.start])) / 2) for a, b in pairwise(run)]
    rect = QRect(left, top, right-left, bottom-top)
    notes = tuple(note for record in run for note in _note_anchors(record, rows, cuts, rect))
    if len(run) == 2 and not notes:
        return
    return rect, RecordGrid((0, *(y-top for y in ys), rect.height()),
                            (0, *(x-left for x in cuts), rect.width()), notes=notes).compact()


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
    bars = _horizontal_bars(rows, ink, unit)
    # 清零表内横线后再做列投影，防止三线表横线把相邻列粘成 1 列。
    clean_ink = ink.copy()
    clean_ink[bars > 0] = 0

    def ordinary(section):
        if section:
            for band in _bands(section, bars, unit):
                if table := _table(band, clean_ink, unit):
                    yield table

    tables = []
    start = 0
    separators = bars.any(axis=1)
    for run in _record_runs(rows, separators, clean_ink, unit):
        if table := _record_table(run, rows, separators, unit):
            tables.extend(ordinary(rows[start:run[0].start]))
            tables.append(table)
            start = run[-1].end + 1
    tables.extend(ordinary(rows[start:]))
    return tables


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
