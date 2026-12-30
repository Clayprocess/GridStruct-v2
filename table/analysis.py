"""一次表格分析：OCR 文字框 + SLANet_plus 结构 + 规则网格，在后台线程跑。"""

from collections import defaultdict
from dataclasses import dataclass, replace
from statistics import median

import numpy as np
from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QImage

from . import grid
from .borderless import _column_bands, recover_lines, scan_tables
from .candidates import local_candidates
from .continuation import _CONTINUATION_CUE
from .headers import numeric_evidence
from .model import Rect, SourceSpan, Token
from .review import partition_sources, slash_slope, split_boundary, visual_rows
from .session import AnalysisYielded, text_source
from .slanet import SlanetPlus, TableStructureError


def image_to_bgr(image):
    image = image.convertToFormat(QImage.Format_BGR888)
    width, height = image.width(), image.height()
    # Qt 每行按 4 字节对齐，先按 bytesPerLine 取行再裁掉补齐字节。
    rows = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(height, image.bytesPerLine())
    return rows[:, :width * 3].reshape(height, width, 3).copy()


def tokens_from_results(results, image):
    """OCR 结果转成原图物理像素的文字框；四点框缺失的旧结果按 DPR 还原逻辑框。"""
    dpr = image.devicePixelRatio()
    tokens = []
    for result in results:
        if not result.text.strip():
            continue
        if result.polygon:
            xs = [point[0] for point in result.polygon]
            ys = [point[1] for point in result.polygon]
        else:
            box = result.box
            xs = [box.left() * dpr, (box.left() + box.width()) * dpr]
            ys = [box.top() * dpr, (box.top() + box.height()) * dpr]
        left = max(0, round(min(xs)))
        top = max(0, round(min(ys)))
        right = min(image.width(), max(left + 1, round(max(xs))))
        bottom = min(image.height(), max(top + 1, round(max(ys))))
        tokens.append(Token(result.text, float(result.score), Rect(left, top, right, bottom),
                            chars=tuple(getattr(result, "chars", ())),
                            source=SourceSpan(result.item_id, 0, len(result.text)), pdf_text=result.pdf_text))
    return tuple(tokens)


@dataclass(frozen=True, slots=True)
class _InkConflict(Token):
    ink_warning: str = ""


def _flag(token, message):
    return _InkConflict(token.text, token.score, token.box, token.chars, token.split,
                        token.source, token.pdf_text, message)


# 高度超过水平跨度的 2.4 倍时，笔画与竖直方向夹角不足 23°，不再自动补斜杠。
_MAX_SCAN_SLOPE = 2.4


def _cell_slash(gray, box, word=None):
    import cv2

    # 只向内退到格线末端，不能固定切掉一个百分比，否则会漏看贴边的其他字符。
    def edge(strip):
        ruled = np.count_nonzero(strip[:len(strip)//8], axis=1) > .35 * strip.shape[1]
        return int(np.flatnonzero(ruled).max(initial=0)) + 3

    cell = gray[box.top:box.bottom, box.left:box.right]
    ink = cv2.threshold(cell, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    left, top = edge(ink.T), edge(ink)
    inside = ink[top:box.height-edge(ink[::-1]), left:box.width-edge(ink.T[::-1])]
    if not inside.size:
        return None
    x, y, w, h = cv2.boundingRect(inside)
    if not x or not y or x+w == inside.shape[1] or y+h == inside.shape[0]:
        return None
    mark = QRect(box.left + left + x, box.top + top + y, w, h)
    center = mark.center()
    if word and not (word.left <= center.x() < word.right and word.top <= center.y() < word.bottom):
        return None
    if slope := slash_slope(inside[y:y+h, x:x+w]):
        return mark, slope


def _trailing_ink(gray, box, words):
    # 小表没有足够的同列样本。长号折行后若仍有整块未解释的重墨，不能当作已读完。
    digits = [t for t in words if t.text.isdecimal()]
    if len(digits) < 2 or sum(len(t.text) for t in digits) < 10:
        return False
    unit = median(t.box.height for t in digits)
    bottom = max(t.box.bottom for t in digits)
    if bottom - min(t.box.top for t in digits) < 1.6 * unit:
        return False
    pad = max(3, round(unit / 4))
    tail = gray[bottom:box.bottom-pad, box.left+pad:box.right-pad]
    return tail.shape[0] >= .6 * unit and np.count_nonzero(tail < 150) >= .75 * unit ** 2


def _scan_column(gray, spec, column, cells, tokens, revised, origin):
    marks = {}
    numeric = False
    for row, ids in cells.items():
        words = [_shift(tokens[i], *origin) for i in ids]
        box = spec.cell_rect(row, column)
        if _trailing_ink(gray, box, words):
            revised[ids[0]] = _flag(tokens[ids[0]], "长编号下方有额外墨迹，请对照原图核对。")
        if (len(words) == 1 and words[0].text in ("1", "/") and not words[0].split
                and (stroke := _cell_slash(gray, box, words[0].box))):
            mark, slope = stroke
            # 近竖直时，斜体 1 的钩和底衬可能只剩一两个像素；不能靠同列重复推翻模型强证据。
            ambiguous = slope > _MAX_SCAN_SLOPE or slope > 2 and (words[0].score >= .98 or mark.height() < 16)
            if words[0].text == "1" and ambiguous:
                revised[ids[0]] = _flag(tokens[ids[0]], "笔画接近斜体数字，请核对是数字还是斜杠。")
            else:
                marks[row] = mark
                continue
        numeric |= any(numeric_evidence(t.text) for t in words)
    for row in marks:
        i, = cells[row]
        token = tokens[i]
        if token.text == "1":
            if numeric:
                revised[i] = _flag(token, "笔画倾斜且同列还有数字，请核对是数字还是斜杠。")
            else:
                revised[i] = replace(token, text="/", chars=tuple(("/", a, b) for _, a, b in token.chars))
    return {} if numeric else marks


def _missing_slashes(gray, spec, column, cells, marks):
    height = median(m.height() for m in marks.values())
    center = median(m.center().x() for m in marks.values())
    for row in range(spec.row_count):
        if row not in cells and (stroke := _cell_slash(gray, spec.cell_rect(row, column))):
            mark, slope = stroke
            if (slope <= _MAX_SCAN_SLOPE and .75 * height <= mark.height() <= 1.25 * height
                    and abs(mark.center().x() - center) < height):
                yield mark


def _scan_marks(pixels, tokens, areas, image, *, result_count, masks=None):
    """只在有闭合格线的扫描表内复核，保留原 OCR 框的来源、分数和原文下标。"""
    import cv2
    from ocr import OCRResult

    revised = list(tokens)
    extra = []
    crop_rules = {}
    for area_index, (rect, _) in enumerate(areas):
        left, top, w, h = rect.getRect()
        indices = [i for i, t in enumerate(tokens) if left <= t.box.center_x < left+w
                   and top <= t.box.center_y < top+h]
        if not any(tokens[i].text in ("1", "/") or len(tokens[i].text) >= 5 and tokens[i].text.isdecimal()
                   for i in indices):
            continue
        crop = pixels[top:top+h, left:left+w]
        rules = grid.detect_rules(crop, masks)
        crop_rules[area_index] = rules
        spec = grid.closed_grid(rules)
        if not spec:
            continue
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        columns = defaultdict(lambda: defaultdict(list))
        for i in indices:
            box = tokens[i].box
            row, col = spec.cell_at(box.center_x-left, box.center_y-top)
            columns[col][row].append(i)
        for col, cells in columns.items():
            marks = _scan_column(gray, spec, col, cells, tokens, revised, (left, top))
            # 漏检格也要有自己的整页证据；复用已有全文草稿时不增加来源。
            if result_count is None or len(marks) < 2:
                continue
            for mark in _missing_slashes(gray, spec, col, cells, marks):
                mark.translate(left, top)
                # 跨列原框的中心可能在邻格，已覆盖的日期分隔符不能再补一次。
                center = mark.center()
                if any(t.box.left <= center.x() < t.box.right and t.box.top <= center.y() < t.box.bottom
                       for t in tokens):
                    continue
                x, y, width, depth = mark.getRect()
                dpr = image.devicePixelRatio()
                box = QRectF(x/dpr, y/dpr, width/dpr, depth/dpr).toAlignedRect()
                polygon = ((x, y), (x+width, y), (x+width, y+depth), (x, y+depth))
                extra.append(OCRResult(box, "/", .99, polygon=polygon, raw_index=result_count + len(extra)))
    return tuple(revised) + tokens_from_results(extra, image), tuple(extra), crop_rules


def content_rect(tokens, pixels):
    """只裁掉与整页最亮背景完全一致的均匀页边，保留浅色表格线和 OCR 文字框。"""
    height, width = pixels.shape[:2]
    # 浅灰线也可能是表格边界；颜色或噪声有差异就保留，宁可多留页边。
    background = pixels.max(axis=(0, 1))
    ink = np.any(pixels != background, axis=2)
    rows, columns = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    if not rows.size:
        return QRect(0, 0, width, height)
    left, right = columns[0], columns[-1] + 1
    top, bottom = rows[0], rows[-1] + 1
    if tokens:
        # 检测框比字形略宽，收到墨迹时不能把文字框切掉。
        left = min(left, min(token.box.left for token in tokens))
        top = min(top, min(token.box.top for token in tokens))
        right = max(right, max(token.box.right for token in tokens))
        bottom = max(bottom, max(token.box.bottom for token in tokens))
    margin = 2
    left, top = max(0, left - margin), max(0, top - margin)
    right, bottom = min(width, right + margin), min(height, bottom + margin)
    return QRect(int(left), int(top), int(right - left), int(bottom - top))


# 整页找表格：表格线连通块够大、框内除外框还有分隔线才算一张表。
MIN_TABLE_WIDTH_RATIO = 0.10
MIN_TABLE_HEIGHT_RATIO = 0.02
MIN_TABLE_SIDE = 40
TABLE_LINE_COVERAGE = 0.5
MIN_TABLE_LINES = 5  # 横线 + 竖线条数；只有外框（4 条）的是文本框或页框，不当表格


def _line_count(mask, axis, extent):
    """掩膜里贯穿大半个区域的线条数，相邻的像素行/列算一条。"""
    full = np.count_nonzero(mask, axis=axis) >= extent * TABLE_LINE_COVERAGE
    return int(np.count_nonzero(full[1:] & ~full[:-1]) + full[0]) if full.size else 0


def _trim_extensions(across, down, xs, ys, gap):
    """裁掉越过闭合横边的孤立竖线。局部合计格即使不足半宽也要保留。"""
    height, width = across.shape
    coverage = np.count_nonzero(across, axis=1) / width
    borders = np.flatnonzero(coverage >= .85)
    if not borders.size or borders[-1] - borders[0] < .5 * height:
        return
    sides = (down[:, xs[0]:xs[0] + 2 * gap + 1], down[:, xs[-1] - 2 * gap:xs[-1] + 1])
    for edge, direction in ((0, 1), (-1, -1)):
        y = borders[edge]
        if abs(y - ys[edge]) <= gap:
            continue
        outside = slice(y - direction * gap, None, -direction)
        # 最后一行可能只剩一格，不能要求两条竖边仍位于整表左右两端。
        if across[outside].any() and _line_count(down[outside], 0, abs(y - ys[edge]) - gap + 1) >= 2:
            continue
        if (all(side[y-gap:y+gap+1].any() for side in sides)
                and not all(side[outside].any() for side in sides)
                and not np.any(coverage[outside] >= TABLE_LINE_COVERAGE)):
            ys[edge] = y


def table_regions(pixels, masks=None):
    """整页里由表格线围成的表格区域，按阅读顺序；一张都没有返回空，由调用方退回整块内容。

    这里只认有线表。无框线表另按对齐的文字与墨迹投影判断。
    """
    import cv2
    height, width = pixels.shape[:2]
    horizontal, vertical = grid.rule_masks(pixels) if masks is None else masks
    # 扫描件的表格线常有断点，膨胀几像素再取连通块，同一张表连成一块。
    gap = max(3, round(min(width, height) * 0.004))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * gap + 1, 2 * gap + 1))
    lines = cv2.bitwise_or(horizontal, vertical)
    joined = cv2.dilate(lines, kernel)
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(joined, connectivity=8)
    regions = []
    for index, (left, top, w, h, _area) in enumerate(stats[1:count], 1):
        if w < max(MIN_TABLE_SIDE, width * MIN_TABLE_WIDTH_RATIO) or h < max(MIN_TABLE_SIDE, height * MIN_TABLE_HEIGHT_RATIO):
            continue
        area = np.s_[top:top + h, left:left + w]
        component = labels[area] == index
        across = horizontal[area] * component
        down = vertical[area] * component
        rows = _line_count(across, 1, w)
        columns = _line_count(down, 0, h)
        if rows >= 2 and columns < 2:
            # 长扫描线虽连续，轻微倾斜后单个像素列的覆盖可能不足一半。
            columns = sum(length >= h * TABLE_LINE_COVERAGE and thickness <= gap + length * .01
                          for _, _, thickness, length, _ in cv2.connectedComponentsWithStats(down)[2][1:])
        if rows < 2 or columns < 2 or rows + columns < MIN_TABLE_LINES:
            continue
        # 按膨胀前的线条定边，再留 2 像素让外框线完整落在裁出的图里（贴着图边的表也不切线）。
        block = across | down
        ys, xs = np.flatnonzero(block.any(axis=1)), np.flatnonzero(block.any(axis=0))
        _trim_extensions(across, down, xs, ys, gap)
        x0, y0 = max(0, left + xs[0] - 2), max(0, top + ys[0] - 2)
        x1, y1 = min(width, left + xs[-1] + 3), min(height, top + ys[-1] + 3)
        regions.append(QRect(int(x0), int(y0), int(x1 - x0), int(y1 - y0)))
    return reading_order(regions)


def reading_order(regions):
    """表格编号顺序：从上到下，同一行并排的先左后右（顶边相差不到最上面那张表高度的一半算同一行）。"""
    remaining = sorted(regions, key=lambda rect: (rect.top(), rect.left()))
    ordered = []
    while remaining:
        first = remaining[0]
        row = [rect for rect in remaining if rect.top() < first.top() + first.height() / 2]
        ordered += sorted(row, key=QRect.left)
        remaining = [rect for rect in remaining if not any(rect is other for other in row)]
    return ordered


def document_regions(pixels, tokens, masks=None):
    """沿用整页有线表标准。局部窗口截断的线框不能当作另一张表。"""
    regions = table_regions(pixels, masks)
    page = QRect(0, 0, pixels.shape[1], pixels.shape[0])
    for area in local_candidates(pixels, tokens, regions):
        crop = pixels[area.top():area.bottom() + 1, area.left():area.right() + 1]
        local_masks = grid.rule_masks(crop)
        for local in table_regions(crop, local_masks):
            rect = local.translated(area.topLeft())
            if not area.contains(rect.adjusted(-1, -1, 1, 1).intersected(page)):
                continue
            if any(rect.intersects(other) for other in regions):
                continue
            # 放大字的笔画也能围成网格。小表要有细线和足够的格内空白。
            area_slice = np.s_[local.top():local.bottom() + 1, local.left():local.right() + 1]
            horizontal, vertical = (m[area_slice] for m in local_masks)
            if (np.count_nonzero(horizontal | vertical) > .32 * horizontal.size
                    or np.count_nonzero(horizontal, axis=1).max() < .8 * local.width()
                    or np.count_nonzero(vertical, axis=0).max() < .8 * local.height()):
                continue
            regions.append(rect)
    # 内外两套框都选中同一批原文时保留能覆盖全部来源的外框。手框不经过这里。
    kept = []
    for rect in sorted(regions, key=lambda r: r.width() * r.height(), reverse=True):
        if not any(_duplicates(rect, other, tokens) for other in kept):
            kept.append(rect)
    return reading_order(kept)


def _duplicates(rect, other, tokens):
    overlap = rect.intersected(other)
    if overlap.width() * overlap.height() < .9 * rect.width() * rect.height():
        return False
    sources = {t.source for t in _inside(tokens, rect) if t.source is not None}
    return bool(sources) and sources <= {t.source for t in _inside(tokens, other)}


def _shift(token, dx, dy):
    box = token.box
    return replace(token, box=Rect(box.left - dx, box.top - dy, box.right - dx, box.bottom - dy),
                   chars=tuple((ch, left - dx, right - dx) for ch, left, right in token.chars))


@dataclass(frozen=True)
class TableResult:
    """一张表的分析结果。rect 为它在整页里的位置（None 表示整张图），tokens 已换算到区域坐标。"""
    rect: object
    tokens: tuple
    suggestion: object
    note: str = ""
    text_source: str = "ocr"

    @property
    def source(self):
        return self.suggestion.selected.grid.region_source


def unassigned_sources(tokens, tables):
    """按整页顺序分别列出表外、被多个表框同时选中的原文片段。分格前核对，避免按字面去重。"""
    return partition_sources(tokens, (t.source for table in tables for t in table.tokens))


def _inside(tokens, rect):
    for token in tokens:
        box = token.box
        if not rect.top() <= box.center_y < rect.top() + rect.height():
            continue
        edges = [x for x in (rect.left(), rect.left() + rect.width()) if box.left < x < box.right]
        for part in split_boundary(token, edges):
            if rect.left() <= part.box.center_x < rect.left() + rect.width():
                yield _shift(part, rect.left(), rect.top())


def analyze_region(pixels, tokens, rect=None, *, masks=None, rules=None, region_source="manual", projected=None,
                   quick=False, selected_only=False, structure_recognizer=None, cancelled=None, foreground=False):
    """在整页像素里裁出 rect 分析；有逐字证据时先沿表边界切分，再按中心落框。"""
    source = text_source(tokens)
    if rect is not None:
        area = np.s_[rect.top():rect.bottom() + 1, rect.left():rect.right() + 1]
        pixels = pixels[area].copy()
        tokens = tuple(_inside(tokens, rect))
    if rules is None:
        rules = grid.detect_rules(pixels, masks)
    if quick and tokens and (rules.strong or projected is not None or all(t.pdf_text for t in tokens)):
        suggestion = grid.suggest(pixels, tokens, rules=rules, region_source=region_source,
                                  projected=projected)
        if grid.can_skip_structure(suggestion.selected, tokens, rules, selected_only=selected_only):
            return TableResult(rect, tokens, suggestion, text_source=source)
    note = ""
    try:
        model = SlanetPlus() if structure_recognizer is None else structure_recognizer
        structure = model.suggest_grid(pixels, cancelled=cancelled, foreground=foreground)
    except TableStructureError as exc:
        if cancelled is not None and cancelled.is_set():
            raise
        # 结构模型对无线表、碎表经常给不出自洽结构；规则网格仍可用，不算失败。
        structure, note = None, str(exc)
    suggestion = grid.suggest(pixels, tokens, structure, rules=rules, region_source=region_source,
                              projected=projected)
    return TableResult(rect, tokens, suggestion, note, source)


def _refine_ruled_regions(regions, tokens, masks):
    horizontal, vertical = masks
    for index, original in enumerate(regions):
        rect = QRect(original)
        top, bottom = rect.top(), rect.bottom() + 1
        body = [t for t in tokens if top <= t.box.center_y < bottom]
        sides = []
        for edge in (rect.left(), rect.right() + 1):
            strip = vertical[top:bottom, max(0, edge - 4):edge + 5]
            sides.append(strip.any(axis=1).mean() >= .70)
            crossing = [t for t in body if t.box.left < edge < t.box.right]
            if sides[-1] or len(visual_rows(crossing)) < 2:
                continue
            # 断开的横线可能从折行短尾的中间才恢复，必须在逐字裁切前找回整列。
            if edge == rect.left():
                rect.setLeft(max(0, min(t.box.left for t in crossing) - 2))
            else:
                rect.setRight(min(vertical.shape[1] - 1, max(t.box.right for t in crossing) + 1))

        data = [t for t in body if rect.left() <= t.box.center_x < rect.right() + 1]
        if data:
            _include_header(rect, data, body, tokens, horizontal, sides)
        # 两张表相交时，文档排版会把其中一张整表留待人工核对。
        if rect != original and not any(rect.intersects(r) for r in regions if r is not original):
            regions[index] = rect


def _include_header(rect, data, body, tokens, horizontal, sides):
    top, left, right = rect.top(), rect.left(), rect.right() + 1
    unit = median(t.box.height for t in data)
    above = visual_rows([t for t in tokens
                         if t.box.center_y < top and top - t.box.bottom <= 2.2 * unit
                         and left - 2 * unit <= t.box.right and t.box.left < right])
    if not above:
        return
    header = above[-1]
    # 窄列表头可能只剩一个折行尾框，不能越过独立正文去找上一行。
    if len(header) == 1 and len(above) > 1:
        tail = header[0].box
        if tail.width <= 4 * unit and any(
                abs(t.box.left - tail.left) < unit and tail.top - t.box.bottom < .6 * unit
                for t in above[-2]):
            header = above[-2] + header
    if any(":" in t.text or "：" in t.text or _CONTINUATION_CUE.search(t.text) for t in header):
        return
    centers = [t.box.center_x for t in header if left <= t.box.center_x < right]
    if len(centers) < 2:
        return
    rows = visual_rows(data)
    if len(rows[0]) == 1 and rows[0][0].box.width > .6 * rect.width():
        return
    # 列区间之间至少相距四分之一字高，每侧只放宽一半，避免同一个框命中两列。
    hits = sum(any(a - .125 * unit <= x <= b + .125 * unit for x in centers)
               for a, b in _column_bands(rows, unit))
    if hits < 2:
        return
    # 无外框时，表区第一条横线可能就是表头底线。
    start = min(t.box.top for t in header)
    end = top + 5 if any(sides) else top
    if np.any(np.count_nonzero(horizontal[start:end, left:right], axis=1) >= .9 * rect.width()):
        return
    rect.setTop(max(0, start - 2))
    narrow = min((t.box.left for t in header if t.box.center_x < left and t.box.width <= 4 * unit),
                 default=left)
    if narrow < left and not sides[0] and not any(narrow - 2 <= t.box.center_x < left for t in body):
        rect.setLeft(max(0, narrow - 2))


def _side_label(rect, tokens, unit):
    # 横排正文旁的侧向标签也可能有框线；空表不靠文字方向判断。
    boxes = [t.box for t in tokens if rect.left() <= t.box.center_x <= rect.right()
             and rect.top() <= t.box.center_y <= rect.bottom()]
    return bool(boxes) and all(b.height > max(1.5 * b.width, 1.8 * unit) for b in boxes)


def _auto_regions(pixels, tokens, *, fallback=True):
    masks = grid.rule_masks(pixels)
    ruled = document_regions(pixels, tokens, masks)
    if ruled and tokens and not any(t.pdf_text for t in tokens):
        unit = median(t.box.height for t in tokens)
        ruled = [rect for rect in ruled if not _side_label(rect, tokens, unit)]
    if ruled:
        _refine_ruled_regions(ruled, tokens, masks)
        areas, source = [(rect, None) for rect in ruled], "ruled"
    elif scanned := scan_tables(pixels, tokens):
        areas, source = scanned, "borderless"
    elif not fallback:
        return [], None, None
    else:
        areas, source = [(content_rect(tokens, pixels), None)], "fallback"
    # 二值化依赖图内亮度，形态学核长取决于宽高。只有整页原样分析才可复用。
    if len(areas) != 1 or areas[0][0] != QRect(0, 0, pixels.shape[1], pixels.shape[0]):
        masks = None
    return areas, source, masks


@dataclass
class AnalysisResume:
    """让路中断时的中间进度：避免丢掉待执行的 recover_lines 或重复计算已完成的表。"""
    results: tuple | None = None
    recover_pending: bool = False
    tokens: tuple | None = None
    pixels: object = None
    areas: list | None = None
    source: str = ""
    masks: object = None
    crop_rules: dict | None = None
    completed_tables: list = None

    def __post_init__(self):
        if self.completed_tables is None:
            self.completed_tables = []


def analyze(image, results=None, on_stage=None, tokens=None, regions=None, on_results=None,
            *, recognizer=None, structure_recognizer=None, cancelled=None, foreground=False,
            should_yield=None, resume: AnalysisResume | None = None, skip_fallback: bool = False):
    """返回 (整页文字框, 每张表的 TableResult)。

    先找有线表，再按对齐文字找扫描表。证据不足时裁掉空白边当一张表。
    regions 为用户框选的区域时按框分析；tokens 为这张图已有的文字框时不再识别，
    改框后重新分析只跑结构，不重跑 OCR。on_results 在结构分析前交出完整 OCR 证据，
    不用分格用的轴对齐 Token 反造文字结果，保留旋转四点框与逐字位置。
    """
    is_cancelled = lambda: cancelled is not None and cancelled.is_set()
    if is_cancelled():
        return (), ()
    if resume is not None and resume.areas is not None:
        tokens = resume.tokens
        pixels = resume.pixels
        areas = resume.areas
        source = resume.source
        masks = resume.masks
        crop_rules = resume.crop_rules or {}
        table_results = list(resume.completed_tables)
    else:
        resuming_recover = resume is not None and resume.recover_pending
        from_results = tokens is None
        fresh = from_results and (results is None or resuming_recover)
        if fresh and not resuming_recover:
            if should_yield is not None and should_yield():
                raise AnalysisYielded()
            if recognizer is None:
                from ocr import OCREngine
                recognizer = OCREngine()
            results = recognizer.recognize_image(image, on_stage=on_stage,
                                                 cancelled=cancelled, foreground=foreground)
            if is_cancelled():
                return (), ()
        elif resuming_recover:
            results = resume.results
        if from_results:
            results = tuple(results)
            tokens = tokens_from_results(results, image)
        yielded = False
        crop_rules = {}
        try:
            pixels = image_to_bgr(image)
            if regions is None:
                areas, source, masks = _auto_regions(pixels, tokens, fallback=not skip_fallback)
                if source == "ruled" and not any(t.pdf_text for t in tokens):
                    tokens, extra, crop_rules = _scan_marks(pixels, tokens, areas, image,
                                                            result_count=len(results) if fresh else None,
                                                            masks=masks)
                    if extra:
                        results += extra
                if fresh and source == "borderless":
                    results = recover_lines(pixels, tokens, results, areas, image.devicePixelRatio(),
                                            recognizer=recognizer, cancelled=cancelled,
                                            foreground=foreground, should_yield=should_yield)
                    if is_cancelled():
                        return (), ()
                    tokens = tokens_from_results(results, image)
            else:
                areas, source, masks = [(rect, None) for rect in regions], "manual", None
        except AnalysisYielded:
            # 补识未完成前绝不把原始中间结果当完整证据落盘或交给调用方。
            yielded = True
            raise AnalysisYielded(AnalysisResume(results=results, recover_pending=fresh))
        finally:
            # 即使找框失败也先交付文字，重试复用本页证据。手动改框不能重置全文草稿。
            if from_results and on_results is not None and not yielded and not is_cancelled():
                on_results(results)
        table_results = []
    if is_cancelled():
        return tokens, ()
    if on_stage is not None:
        on_stage("structure")
    for area_index, (rect, projected) in enumerate(areas[len(table_results):], start=len(table_results)):
        if is_cancelled():
            return tokens, ()
        if should_yield is not None and should_yield():
            raise AnalysisYielded(AnalysisResume(
                tokens=tokens, pixels=pixels, areas=areas, source=source,
                masks=masks, crop_rules=crop_rules, completed_tables=table_results,
            ))
        try:
            table_results.append(analyze_region(
                pixels, tokens, rect, masks=masks, rules=crop_rules.get(area_index),
                region_source=source, quick=True, projected=projected,
                structure_recognizer=structure_recognizer,
                cancelled=cancelled, foreground=foreground,
            ))
        except TableStructureError:
            if is_cancelled():
                return tokens, ()
            raise
    return tokens, tuple(table_results)
