"""按网格把 OCR 文字分进格子，并保护人工校对结果。

分格规则移植自 v1 domain/layout.py；"重新分格不能覆盖人工结果"移植自 v1 domain/table_review.py。
v1 只允许同形网格重跑，这里网格随拖线实时变化，所以按人工格的中心点找回新位置。
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from statistics import median
from math import isfinite
from unicodedata import east_asian_width
from uuid import uuid4

import numpy as np

from .continuation import assess, stack
from .validation import ReviewChecks
from .model import CONFIRMED, CORRECTED, PENDING, CellCorrection, CellMerge, GridSpec, Rect, TableCell, TableDocument


def slash_slope(ink, *, min_slope=.57):
    """只返回单条连续右上斜笔画的高宽比；拟合方向不受短衬线撑宽外框影响。"""
    import cv2

    h, w = ink.shape
    if h < 9 or w < 6 or not .4 * w <= h <= 3 * w:
        return None
    length = np.hypot(w, h)
    thickness = cv2.countNonZero(ink) / length
    if thickness > .16 * length:
        return None
    points = cv2.findNonZero(ink).reshape(-1, 2)
    vx, vy, x, y = cv2.fitLine(points, cv2.DIST_L2, 0, .01, .01).ravel()
    if not min_slope * vx <= -vy <= 2.75 * vx:
        return None
    # 均方差会掩盖数字顶端的短钩或勾选的短边，逐点限制到拟合线的垂距。
    distance = (points[:, 0] - x) * vy - (points[:, 1] - y) * vx
    if np.max(np.abs(distance)) <= thickness * .5 + .85 and cv2.connectedComponents(ink)[0] == 2:
        return -vy / vx


def visual_rows(tokens):
    """同一格内的文字按行聚类，行内从左到右。"""
    if not tokens:
        return ()
    height = median(token.box.height for token in tokens)
    threshold = max(2.0, height * 0.6)
    rows, centers = [], []
    for token in sorted(tokens, key=lambda item: (item.box.center_y, item.box.left)):
        # 紧密折行的框会上下相压。两段占据同一列且中心错开时，不能按缩进重排。
        if (not rows or abs(token.box.center_y - centers[-1]) > threshold
                or (token.box.center_y - centers[-1] > .3 * height and any(
                    min(t.box.right, token.box.right) - max(t.box.left, token.box.left)
                    > .5 * min(t.box.width, token.box.width) for t in rows[-1]))):
            rows.append([token])
            centers.append(token.box.center_y)
            continue
        rows[-1].append(token)
        centers[-1] = sum(item.box.center_y for item in rows[-1]) / len(rows[-1])
    return tuple(tuple(sorted(row, key=lambda item: item.box.left)) for row in rows)


def _latin(ch):
    # 拉丁字母（含带重音的西文字母）；数字、汉字、全角符号都不算。
    return ch.isalpha() and ord(ch) < 0x250


def join_lines(lines):
    """格内多行合成一行：两边都是英文字母才补空格，数字、中文不补（Clay 2026-11-03 实测决定）。

    英文句读后接字母也补空格，免得 "Hello,world"；行尾连字符原样保留、不补空格，
    不猜它是断词还是本来的连字符。
    """
    text = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if text and (_latin(text[-1]) or text[-1] in ",.;:!?)]") and _latin(line[0]):
            text += " "
        text += line
    return text


def _measured(token):
    text = token.text
    glyphs = [index for index, ch in enumerate(text) if not ch.isspace()]
    return bool(token.chars) and len(token.chars) == len(glyphs) and all(
            text[index] == ch and isfinite(left) and isfinite(right) and left < right
            and token.box.left - 1 <= (left + right) / 2 <= token.box.right + 1
            for index, (ch, left, right) in zip(glyphs, token.chars)) and all(
                a[1] + a[2] <= b[1] + b[2] for a, b in zip(token.chars, token.chars[1:]))


def split_boundary(token, edges):
    """跨表外框只按真实逐字证据切，不用估算字宽把正文切进表。"""
    if not edges or not _measured(token):
        return (token,)
    visible = [i for i, ch in enumerate(token.text) if not ch.isspace()]
    groups = {}
    for i, (_, left, right) in zip(visible, token.chars):
        groups.setdefault(bisect_right(edges, (left + right) / 2), []).append(i)
    if len(groups) == 1:
        return (token,)
    parts = []
    start = 0
    for group, indices in groups.items():
        chars = token.chars[start:start + len(indices)]
        start += len(indices)
        left = round(min(c[1] for c in chars))
        right = max(left + 1, round(max(c[2] for c in chars)))
        if group:
            left = max(left, edges[group - 1])
        if group < len(edges):
            right = min(right, edges[group])
            left = min(left, edges[group] - 1)
        if left >= right:
            return (token,)
        box = Rect(left, token.box.top, right, token.box.bottom)
        parts.append(_fragment(token, range(indices[0], indices[-1] + 1), box, chars, True))
    return tuple(parts)


def partition_sources(tokens, sources):
    """按已入表的原文下标切出正文，改框或跨界后也不重新猜一次归属。"""
    claims = defaultdict(list)
    for source in sources:
        claims[source.item_id].append(source)
    outside, shared = [], []
    for token in tokens:
        source = token.source
        spans = claims[source.item_id]
        if not spans:
            outside.append(token)
            continue
        edges = sorted({source.start, source.end, *(s.start for s in spans), *(s.end for s in spans)})
        for start, end in zip(edges, edges[1:]):
            count = sum(s.start <= start and s.end >= end for s in spans)
            if count == 1:
                continue
            part = token
            if start != source.start or end != source.end:
                # 只有具备逐字证据的原框才会被表边界切分。
                visible = [i for i, ch in enumerate(token.text) if not ch.isspace()]
                chars = tuple(c for i, c in zip(visible, token.chars) if start <= i < end)
                if not chars:
                    continue
                box = Rect(round(chars[0][1]), token.box.top, round(chars[-1][2]), token.box.bottom)
                part = _fragment(token, range(start, end), box, chars, True)
            (outside if not count else shared).append(part)
    return tuple(outside), tuple(shared)


def _char_spans(token):
    """表内分格允许按字宽估算，中文等全角字算 1，西文算 0.55，空格算 0.35。"""
    text = token.text
    if _measured(token):
        glyphs = [index for index, ch in enumerate(text) if not ch.isspace()]
        spans = [None] * len(text)
        for index, (_, left, right) in zip(glyphs, token.chars):
            spans[index] = (left, right)
        edge = token.box.left
        for index, span in enumerate(spans):
            # 空格跟着前一个字，切开后会被 strip 掉。
            spans[index] = span or (edge, edge)
            edge = spans[index][1]
        return spans
    weights = [0.35 if ch.isspace() else 1.0 if east_asian_width(ch) in "WF" else 0.55 for ch in text]
    total = sum(weights) or 1.0
    scale = token.box.width / total
    spans, edge = [], token.box.left
    for weight in weights:
        spans.append((edge, edge + weight * scale))
        edge += weight * scale
    return spans


def _fragment(token, positions, box, chars, split):
    # 相同文字可在一行反复出现，必须沿用切分时的下标，不能在原文里搜索。
    source = token.source.select(positions) if token.source is not None else None
    text = "".join(token.text[i] for i in positions)
    return replace(token, text=text, box=box, chars=chars, source=source, split=split)


def compact_edge(token, cut, vertical_rules=()):
    """紧凑词框的边缘擦线。保留明确字间空隙、跨列长框和 PDF 字形的逐字归属。"""
    box = token.box
    spill = min(cut - box.left, box.right - cut)
    if (token.pdf_text or len(token.text) < 3 or not 0 < spill <= min(.4 * box.height, .2 * box.width)
            or len(token.text.split()) != 1 or box.width > len(token.text) * box.height * 1.1):
        return False
    # 字间有实线时即使缝窄也分列。轴线穿过字形或没有实线时仍保护紧凑词尾。
    solid = any(start <= box.top and end >= box.bottom
                for line in vertical_rules if line.position == cut
                for start, end in line.runs) and _measured(token)
    return not any(a <= cut <= b and (b - a >= .25 * box.height or solid and a < cut < b)
                   for (_, _, a), (_, b, _) in zip(token.chars, token.chars[1:]))


def split_at_columns(token, grid):
    """OCR 常把同一基线上、分属相邻两列的文字合成一个框（长账号顶满列宽、窄列文字贴线）。

    按中心点整条落格会让左列多吃、右列丢字，所以分格前沿列线把框切开：
    每个字按自己的中心归到列线某一侧。合并格内部的线两侧本是同一格，不切。
    检测框只是略微压线、字都在一侧时按字的位置落格，不算切开。
    """
    row = grid.cell_at(token.box.center_x, token.box.center_y)[0]
    lines = grid.vertical_lines
    cuts = [lines[index] for index in range(1, len(lines) - 1)
            if token.box.left < lines[index] < token.box.right
            and grid.anchor(row, index - 1) != grid.anchor(row, index)]
    if grid.region_source == "ruled" and cuts and all(compact_edge(token, x, grid.vertical_rules) for x in cuts):
        return (token,)
    if not cuts:
        return (token,)
    groups = {}
    spans = _char_spans(token)
    for i, (left, right) in enumerate(spans):
        groups.setdefault(bisect_right(cuts, (left + right) / 2), []).append(i)
    parts = []
    for group, indices in sorted(groups.items()):
        visible = [i for i in indices if not token.text[i].isspace()]
        if not visible:
            continue
        positions = [i for i in indices if visible[0] <= i <= visible[-1]]
        glyphs = tuple((token.text[i], *spans[i]) for i in visible)
        # 字框可能横跨切线；落格区域限制在已按字中心选定的列内，不能再次按框中心串列。
        left = max(cuts[group - 1] if group else token.box.left,
                   round(min(left for _, left, _ in glyphs)))
        # 亚像素窄字左缘取整可能恰好落在线上，零宽框的中心会被再次算进右列。
        if group < len(cuts):
            left = min(left, cuts[group] - 1)
        right = min(cuts[group] if group < len(cuts) else token.box.right,
                    max(left + 1, round(max(right for _, _, right in glyphs))))
        box = Rect(left, token.box.top, right, token.box.bottom)
        parts.append((positions, box, glyphs))
    if not parts:
        return (token,)
    return tuple(_fragment(token, positions, box, glyphs, token.split or len(parts) > 1)
                 for positions, box, glyphs in parts)


@dataclass(frozen=True, slots=True)
class RecordGrid(GridSpec):
    """分笔时确认的附行原框及挂靠横坐标。拖线后按新网格落格，不重猜普通折行。"""
    notes: tuple[tuple[Rect, float], ...] = ()


def record_notes(grid):
    if not isinstance(grid, RecordGrid):
        return {}
    return {box: grid.anchor(*grid.cell_at(x, box.center_y)) for box, x in grid.notes}


def build_document(tokens, grid):
    """文字按中心点落格，落进合并区域的归锚点格；跨列线的文字框先沿线切开。"""
    buckets = [[[] for _ in range(grid.column_count)] for _ in range(grid.row_count)]
    notes = record_notes(grid)
    for token in tokens:
        if token.box in notes:
            row, column = notes[token.box]
            buckets[row][column].append(token)
            continue
        for part in split_at_columns(token, grid):
            row, column = grid.anchor(*grid.cell_at(part.box.center_x, part.box.center_y))
            buckets[row][column].append(part)
    cells = []
    for row_tokens in buckets:
        row = []
        for cell_tokens in row_tokens:
            lines = visual_rows(tuple(cell_tokens))
            attached = any(t.box in notes for t in cell_tokens)
            texts = (" ".join(token.text.strip() for token in line) for line in lines)
            text = "\n".join(texts) if attached else join_lines(texts)
            cell = TableCell(text, text, tuple(token for line in lines for token in line))
            row.append(replace(cell, status=PENDING) if attached or cell.needs_review else cell)
        cells.append(tuple(row))
    return TableDocument(grid, tuple(cells))


class _BoxIndex:
    """按纵坐标分桶索引矩形区域，使 carry_over / _outside_boxes 按 O(1) 排除未命中区间。"""
    __slots__ = ("_step", "_buckets", "_tall", "_min_y", "_max_y")

    def __init__(self, regions):
        heights = [b.bottom - b.top for b in regions if b.bottom > b.top]
        step = max(16, int(median(heights))) if heights else 32
        self._step = step
        self._min_y = min(b.top for b in regions)
        self._max_y = max(b.bottom for b in regions)
        buckets = defaultdict(list)
        tall = []
        for box in regions:
            if box.bottom <= box.top:
                continue
            start = box.top // step
            end = (box.bottom - 1) // step
            if end - start > 64:
                tall.append(box)
            else:
                for bucket in range(start, end + 1):
                    buckets[bucket].append(box)
        self._buckets = {k: tuple(v) for k, v in buckets.items()}
        self._tall = tuple(tall)

    def hit(self, token):
        box = token.box
        y = (box.top + box.bottom) * 0.5
        if y < self._min_y or y >= self._max_y:
            return ()
        candidates = self._buckets.get(int(y // self._step))
        tall = self._tall
        if not candidates and not tall:
            return ()
        left = box.left - 2
        right = box.right + 2
        hits = []
        if candidates:
            for region in candidates:
                if region.top <= y < region.bottom and region.left <= right and left < region.right:
                    hits.append(region)
        if tall:
            for region in tall:
                if region.top <= y < region.bottom and region.left <= right and left < region.right:
                    hits.append(region)
        return hits


def _clip_token(token, boxes):
    spans = _char_spans(token)
    keep = [not any(box.left <= (left + right) / 2 < box.right for box in boxes)
            for left, right in spans]
    if all(keep):
        return (token,)
    # 新列线会改变 token 分段；逐字排除旧人工区域，不能用新段的中心整段删留。
    parts = []
    start = 0
    while start < len(keep):
        if not keep[start]:
            start += 1
            continue
        end = start + 1
        while end < len(keep) and keep[end]:
            end += 1
        raw = token.text[start:end]
        text = raw.strip()
        chars = tuple((ch, *span) for ch, span in zip(raw, spans[start:end]) if not ch.isspace())
        if text:
            left = max(token.box.left, round(min(left for _, left, _ in chars)))
            right = min(token.box.right, max(left + 1, round(max(right for _, _, right in chars))))
            first = start + len(raw) - len(raw.lstrip())
            box = Rect(left, token.box.top, right, token.box.bottom)
            parts.append(_fragment(token, range(first, first + len(text)), box, chars, split=True))
        start = end
    return tuple(parts)


def _outside_indexed(tokens, box_index):
    if not tokens:
        return tokens
    remaining = None
    for i, token in enumerate(tokens):
        boxes = box_index.hit(token)
        if not boxes:
            if remaining is not None:
                remaining.append(token)
            continue
        parts = _clip_token(token, boxes)
        if len(parts) == 1 and parts[0] is token:
            if remaining is not None:
                remaining.append(token)
            continue
        if remaining is None:
            remaining = list(tokens[:i])
        remaining.extend(parts)
    return tokens if remaining is None else tuple(remaining)


def unreplaced_tokens(tokens, corrections):
    """排除人工区域内的原文，避免重新分格或确认时复活已替换文字。"""
    return _outside_boxes(tokens, tuple(part.box for part in corrections))


def _outside_boxes(tokens, regions):
    if not regions or not tokens:
        return tokens
    if len(regions) > 4:
        return _outside_indexed(tokens, _BoxIndex(regions))
    remaining = None
    for i, token in enumerate(tokens):
        box = token.box
        y = box.center_y
        left = box.left - 2
        right = box.right + 2
        boxes = [r for r in regions if r.top <= y < r.bottom and r.left <= right and left < r.right]
        if not boxes:
            if remaining is not None:
                remaining.append(token)
            continue
        parts = _clip_token(token, boxes)
        if len(parts) == 1 and parts[0] is token:
            if remaining is not None:
                remaining.append(token)
            continue
        if remaining is None:
            remaining = list(tokens[:i])
        remaining.extend(parts)
    return tokens if remaining is None else tuple(remaining)


def _cell_corrections(document, row, column):
    cell = document.cell(row, column)
    if cell.corrections or not cell.human:
        return cell.corrections
    grid = document.grid
    return (CellCorrection(grid.cell_rect(row, column), cell.text, cell.status,
                           whole_merge=grid.merge_at(row, column) is not None),)


def _export_marks(cell, corrections, masked):
    if cell.export_marks:
        return cell.export_marks
    # 人工改字跟随校正框，原文跟随实际字位。跨线拆开的两段也各自保留指定类型。
    marks = [(part.box.center_x, part.box.center_y, cell.export_type) for part in corrections]
    if corrections and not cell.corrections:
        return tuple(marks)
    # 旧文字可能留在校正框相邻的格子里，不能让它以另一种类型再次参与归属。
    for token in unreplaced_tokens(cell.tokens, masked):
        for char, span in zip(token.text, _char_spans(token)):
            if not char.isspace():
                marks.append((sum(span) / 2, token.box.center_y, cell.export_type))
    return tuple(marks)


def _combined_type(modes):
    # 冲突时先保留原文，避免后到的数值覆盖前面的编号。
    return next(iter(modes)) if len(modes) == 1 else "text"


def _with_export_type(cell, mode):
    # 合并后显式指定的类型也适用于拆分和部分删除后的留存格。
    parts = tuple(tuple(_with_export_type(part, mode) for part in row) for row in cell.parts)
    return replace(cell, export_type=mode, export_marks=(), parts=parts)


def _type_locations(base, grid, offset):
    if not any(cell.export_type != "auto" for row in base.cells for cell in row):
        return {}, {}
    masked = tuple(p for row in base.cells for cell in row for p in cell.corrections)
    marks, empty = defaultdict(list), {}
    for r, row in enumerate(base.cells):
        for c, cell in enumerate(row):
            if base.grid.is_covered(r, c):
                continue
            sources = _export_marks(cell, _cell_corrections(base, r, c), masked)
            if not sources and cell.export_type != "auto":
                # 整列设置也包括空格。无文字定位时不能把类型带到相邻的非空格。
                empty[r, c] = cell.export_type
            for x, y, mode in sources:
                x, y = x + offset[0], y + offset[1]
                if 0 <= x < grid.vertical_lines[-1] and 0 <= y < grid.horizontal_lines[-1]:
                    marks[grid.anchor(*grid.cell_at(x, y))].append((x, y, mode))
    return marks, empty


def carry_over(base, recognized, offset=(0, 0)):
    """校正按原区域落格；合并只改变展示，拆分时仍使用各条校正的原位置。"""
    grouped, confirmed = {}, {}
    dx, dy = offset
    grid = recognized.grid
    max_x, max_y = grid.vertical_lines[-1], grid.horizontal_lines[-1]
    base_has_merges = bool(base.grid.merges)
    has_export_type = False
    for row, values in enumerate(base.cells):
        for column, cell in enumerate(values):
            if cell.export_type != "auto":
                has_export_type = True
            if not cell.confirmed_total and not cell.corrections and cell.status not in (CONFIRMED, CORRECTED):
                continue
            if base_has_merges and base.grid.is_covered(row, column):
                continue
            if cell.confirmed_total:
                # 合计确认只随原图位置移动，不能像改字那样覆盖新识别的金额。
                rect = base.grid.cell_rect(row, column)
                x, y = rect.center_x + dx, rect.center_y + dy
                if 0 <= x < max_x and 0 <= y < max_y:
                    confirmed[grid.anchor(*grid.cell_at(x, y))] = cell.confirmed_total
            for correction in _cell_corrections(base, row, column):
                box = correction.box
                x, y = box.center_x + dx, box.center_y + dy
                # 裁出外框的校正只留在撤销快照，不能被 cell_at 夹到边缘格。
                if 0 <= x < max_x and 0 <= y < max_y:
                    if dx or dy:
                        correction = replace(correction, box=Rect(box.left + dx, box.top + dy,
                                                                  box.right + dx, box.bottom + dy))
                    grouped.setdefault(grid.anchor(*grid.cell_at(x, y)), []).append(correction)
    marks, empty_types = _type_locations(base, grid, offset) if has_export_type else ({}, {})
    if not grouped and not confirmed and not marks and not empty_types:
        return recognized
    box_index = _BoxIndex(tuple(part.box for parts in grouped.values() for part in parts)) if grouped else None
    notes = record_notes(grid) if isinstance(grid, RecordGrid) else None
    grouped_get = grouped.get
    has_extras = bool(marks or empty_types or confirmed)
    cells = []
    for row, values in enumerate(recognized.cells):
        updated = None
        for column, fresh in enumerate(values):
            cell = fresh
            if has_extras:
                if marks and (sources := marks.get((row, column))):
                    modes = {m for _, _, m in sources}
                    if modes != {"auto"}:
                        cell = replace(cell, export_type=_combined_type(modes),
                                       export_marks=tuple(sources) if len(modes) > 1 else ())
                elif (empty_types and (row, column) in empty_types and not cell.text
                      and (row, column) not in grouped and not grid.is_covered(row, column)):
                    cell = replace(cell, export_type=empty_types[row, column])
                if confirmed and (row, column) in confirmed:
                    cell = replace(cell, confirmed_total=confirmed[row, column])
            if box_index is not None:
                raw_corrections = grouped_get((row, column))
                # 校正区域可能被新线切开，所有格子都排除已被校正替代的原文，避免拆分后重复出现。
                remaining = _outside_indexed(cell.tokens, box_index)
                attached = notes is not None and any(token.box in notes for token in cell.tokens)
                # 未命中任何校正且无原文被剔除的常规格直接复用 fresh，跳过重复排布与复核计算。
                if raw_corrections is not None or remaining is not cell.tokens or attached:
                    corrections = tuple(raw_corrections) if raw_corrections is not None else ()
                    lines = visual_rows((*remaining, *(part for part in corrections if part.text)))
                    text = join_lines(" ".join(part.text for part in line) for line in lines)
                    status = (CORRECTED if any(part.status == CORRECTED for part in corrections) else CONFIRMED) if corrections else ""
                    if any(part.status == PENDING for part in corrections) or TableCell(tokens=remaining).needs_review:
                        status = PENDING
                    # 保留原文证据供“改回原文”恢复复核状态；删除列线后的部分原文仍须提示切分。
                    evidence = tuple(replace(token, split=True) for token in cell.tokens) if any(token.split for token in remaining) else cell.tokens
                    cell = replace(cell, text=text, tokens=evidence, status=status, corrections=corrections)
            if cell is not fresh:
                if updated is None:
                    updated = list(values)
                updated[column] = cell
        cells.append(values if updated is None else tuple(updated))
    return replace(recognized, cells=tuple(cells))


def _regrid(base, tokens, grid, offset=(0, 0)):
    recognized = build_document(_outside_boxes(tokens, base.deleted), grid)
    return carry_over(base, replace(recognized, deleted=base.deleted), offset)


def _change_merges(base, tokens, grid, *, rewrites=()):
    """仅合拆时按格的阅读顺序组合，避免 OCR 框高低不齐导致改字串行。"""
    removed = set(base.grid.merges) - set(grid.merges)
    added = set(grid.merges) - set(base.grid.merges)
    cells = [list(row) for row in base.cells]
    if any(not base.cell(m.top, m.left).parts for m in removed):
        # 识别自带的合并格或整格改写后的拆分，按原图位置重新归属。
        flat = _regrid(base, tokens, replace(base.grid, merges=()))
    for m in removed:
        parts = base.cell(m.top, m.left).parts
        for r in range(m.top, m.bottom):
            cells[r][m.left:m.right] = parts[r - m.top] if parts else flat.cells[r][m.left:m.right]
    if added:
        masked = tuple(p for row in cells for cell in row for p in cell.corrections)
    for m in added:
        parts = tuple(tuple(row[m.left:m.right]) for row in cells[m.top:m.bottom])
        values = [cell for row in parts for cell in row]
        corrections = []
        modes = {v.export_type for v in values if v.text} or {v.export_type for v in values}
        mixed = len(modes) > 1 or any(v.export_marks for v in values)
        marks = []
        for r in range(m.top, m.bottom):
            for c in range(m.left, m.right):
                cell = cells[r][c]
                pieces = cell.corrections
                if cell.human and not pieces:
                    box = Rect(grid.vertical_lines[c], grid.horizontal_lines[r],
                               grid.vertical_lines[c + 1], grid.horizontal_lines[r + 1])
                    pieces = (CellCorrection(box, cell.text, cell.status),)
                corrections.extend(pieces)
                if mixed:
                    marks.extend(_export_marks(cell, pieces, masked))
                cells[r][c] = TableCell()
        statuses = {cell.status for cell in values}
        status = next((s for s in (PENDING, CORRECTED, CONFIRMED) if s in statuses), "")
        cells[m.top][m.left] = TableCell(
            " ".join(cell.text for cell in values if cell.text.strip()),
            " ".join(cell.original_text for cell in values if cell.original_text.strip()),
            tuple(token for cell in values for token in cell.tokens), status, tuple(corrections), parts,
            export_type=_combined_type(modes), export_marks=tuple(marks))
    # 部分删行列时，整格改写跟随留存主格。原文证据取自留存格，后续拖线按新格范围屏蔽旧原文。
    for r, c, text, mode in rewrites:
        cells[r][c] = replace(cells[r][c], text=text, status=CORRECTED, corrections=(), parts=(),
                              export_type=mode, export_marks=())
    return replace(base, grid=grid, cells=tuple(map(tuple, cells)))


class TableReview:
    """网格与校对的唯一状态源，带撤销/重做。

    拖线时 set_grid(final=False) 只更新预览，始终从拖动前的状态重新分格，
    划过其他格子的中间位置不会把人工结果挤丢。
    """

    def __init__(self, tokens, grid, origin=(0, 0)):
        # 改框、撤销沿用来源占位。同坐标重新画出的表拥有独立身份。
        self.region_id = uuid4().hex
        self.revision = 0
        self._tokens = tuple(tokens)
        self.origin = tuple(origin)
        self.document = build_document(self._tokens, grid)
        self._base = None
        self._undo = []
        self._redo = []

    @property
    def sources(self):
        return tuple(token.source for token in self._tokens)

    @property
    def document(self):
        return self._document

    @document.setter
    def document(self, value):
        self._document = value
        self._checks = None
        self._previous = ()
        self._alignment = None
        self.revision += 1

    def check_continuation(self, previous):
        # 续表范围由当前分组决定，不能随本页的撤销快照恢复旧的上页金额。
        alignment = assess(previous[0], self.document) if previous else None
        if (alignment == self._alignment and len(previous) == len(self._previous)
                and all(a is b for a, b in zip(previous, self._previous))):
            return
        self._previous = tuple(previous)
        self._alignment = alignment
        self._checks = None

    @property
    def _validation(self):
        if self._checks is None:
            if self._previous:
                sheet = stack([*self._previous, self.document], remove_repeated_headers=True)
                columns = self._alignment.columns
            else:
                sheet = self.document
                columns = tuple(range(sheet.grid.column_count))
            self._checks = ReviewChecks(self.document, sheet, columns)
        return self._checks

    @property
    def findings(self):
        return self._validation.findings

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def _settle(self):
        """拖线中途被打断（切工具、翻页、换表时没收到松开）：先把预览按松开记下。
        否则后续改字落在预览上，下一次拖线又从拖动前的旧状态算起，把改字盖掉。"""
        if self._base is not None:
            if self.document != self._base:
                self._record(self._base)
            self._base = None

    def cancel_grid_preview(self):
        if self._base is not None:
            self.document = self._base
            self._base = None

    def set_grid(self, grid, *, final=True):
        if self._base is None:
            self._base = self.document
        # 换分格方案（包括手动画线）没有重新框表，外框来源只随 replace_source 改变。
        if grid.region_source != self._base.source:
            grid = replace(grid, region_source=self._base.source)
        old = self._base.grid
        if (grid.horizontal_lines, grid.vertical_lines) == (old.horizontal_lines, old.vertical_lines):
            self.document = _change_merges(self._base, self._tokens, grid)
        else:
            self.document = _regrid(self._base, self._tokens, grid)
        if final:
            if self.document != self._base:
                self._record(self._base)
            self._base = None

    def delete_sections(self, orientation, sections):
        self._settle()
        base = self.document
        grid = base.grid
        lines = grid.lines(orientation)
        keep = [i for i in range(len(lines) - 1) if i not in sections]
        if not keep or len(keep) == len(lines) - 1:
            return
        horizontal = orientation == "h"
        # 保持原图外框和其余行列的位置，空出的区域并给相邻格。
        edges = (0, *(lines[i] for i in keep[1:]), lines[-1])
        deleted = tuple(Rect(0, lines[i], grid.vertical_lines[-1], lines[i + 1]) if horizontal
                        else Rect(lines[i], 0, lines[i + 1], grid.horizontal_lines[-1]) for i in sections)
        # 只拆开被删行列穿过的合并格。其余合并格整体平移，保留识别时的原文。
        intact, shifted, merges = [], [], []
        rewrites = []
        for m in grid.merges:
            start, end = (m.top, m.bottom) if horizontal else (m.left, m.right)
            a, b = bisect_left(keep, start), bisect_left(keep, end)
            moved = CellMerge(a, m.left, b, m.right) if horizontal else CellMerge(m.top, a, m.bottom, b)
            if b - a == end - start:
                intact.append(m)
                shifted.append(moved)
            elif a < b:
                cell = base.cell(m.top, m.left)
                parts = _cell_corrections(base, m.top, m.left)
                if (cell.status == CORRECTED and not cell.parts and len(parts) == 1
                        and parts[0].whole_merge and parts[0].text == cell.text):
                    rewrites.append((moved.top, moved.left, cell.text, cell.export_type))
            if (moved.bottom - moved.top) * (moved.right - moved.left) > 1:
                merges.append(moved)
        flat = _change_merges(base, self._tokens, replace(grid, merges=tuple(intact)))
        rows = keep if horizontal else range(grid.row_count)
        columns = range(grid.column_count) if horizontal else keep
        cells = tuple(tuple(flat.cell(r, c) for c in columns) for r in rows)
        target = replace(grid, merges=tuple(merges),
                         horizontal_lines=edges if horizontal else grid.horizontal_lines,
                         vertical_lines=grid.vertical_lines if horizontal else edges)
        reduced = TableDocument(replace(target, merges=tuple(shifted)), cells, base.deleted + deleted)
        self._record(base)
        self.document = _change_merges(reduced, self._tokens, target, rewrites=rewrites)

    def replace_source(self, tokens, grid, origin):
        """外框重分析保留校对；校正位置随原图原点平移，整次范围变化可撤销。"""
        self._settle()
        tokens, origin = tuple(tokens), tuple(origin)
        dx, dy = self.origin[0] - origin[0], self.origin[1] - origin[1]
        deleted = tuple(Rect(b.left + dx, b.top + dy, b.right + dx, b.bottom + dy) for b in self.document.deleted)
        base = replace(self.document, deleted=deleted)
        document = _regrid(base, tokens, grid, (dx, dy))
        if (document != self.document or document.source != self.document.source
                or tokens != self._tokens or origin != self.origin):
            self._record(self.document)
            self.document, self._tokens, self.origin = document, tokens, origin

    def edit(self, row, column, text):
        return self.edit_many([(row, column, text)], manual=True)

    def edit_many(self, changes, *, manual=False):
        """整批只入栈一次。清空、填充与手工改字一致，格式化则保留待核对。"""
        self._settle()
        document = self.document
        updates = {}
        for row, column, text in changes:
            cell = updates.get((row, column), document.cell(row, column))
            if text == cell.text:
                continue
            corrections = ()
            if manual:
                # 改回原文等于撤销人工修改，格子回到识别时的状态。
                status = CORRECTED if text != cell.original_text else PENDING if cell.needs_review else ""
            elif cell.status == PENDING:
                # 格式化不确认 OCR 内容；按原区域保留格式值，重新分格也不能漏掉复核。
                status = PENDING
                corrections = (CellCorrection(document.grid.cell_rect(row, column), text, PENDING),)
            elif text != cell.original_text:
                status = CORRECTED
            else:
                status = CONFIRMED if cell.human else ""
            updates[row, column] = replace(cell, text=text, status=status, corrections=corrections,
                                           parts=(), confirmed_total=(), export_marks=())
        return self._commit_cells(updates)

    def set_export_type(self, positions, mode):
        self._settle()
        return self._commit_cells({pos: _with_export_type(self.document.cell(*pos), mode) for pos in positions})

    def _commit_cells(self, updates):
        changed = {pos: cell for pos, cell in updates.items() if cell != self.document.cell(*pos)}
        if not changed:
            return set()
        self._record(self.document, tuple(changed))
        return self._apply_cells(self.document.with_cells(changed), changed)

    def _apply_cells(self, document, positions):
        before = self.document
        self._document = document
        self.revision += 1
        affected = set(positions)
        if self._checks:
            # 类型覆盖只改导出格式，合计与 OCR 证据均不变。
            edited = [pos for pos in positions
                      if before.cell(*pos).export_type == document.cell(*pos).export_type]
            if edited:
                affected.update(self._checks.update(document, edited))
        return affected

    def confirm(self, row, column):
        self._settle()
        cell = self.document.cell(row, column)
        items = self.findings.get((row, column), ())
        if not any(item.pending for item in items):
            return False
        for item in items:
            if item.is_total:
                cell = replace(cell, confirmed_total=item.evidence)
        if any(item.pending and not item.is_total for item in items):
            cell = self._confirm_ocr(cell)
        self._commit_cells({(row, column): cell})
        return True

    def _confirm_ocr(self, cell):
        # 确认不是整格重写：保留原校正的位置，并分别记住剩余文字已确认。
        existing = tuple(part for values in self.document.cells for value in values for part in value.corrections)
        remaining = unreplaced_tokens(cell.tokens, existing)
        corrections = tuple(replace(part, status=CONFIRMED) if part.status == PENDING else part
                            for part in cell.corrections)
        corrections += tuple(CellCorrection(token.box, token.text.strip(), CONFIRMED) for token in remaining)
        return replace(cell, status=CONFIRMED, corrections=corrections, parts=())

    @property
    def pending_count(self):
        return len(self._validation.pending)

    def pending_cells(self):
        return sorted(self._validation.pending)

    def undo(self):
        self._settle()
        return self._restore(self._undo, self._redo)

    def redo(self):
        self._settle()
        if not self._redo:
            # 被打断的拖线算一次新改动，已清空重做；这次 Ctrl+Y 只把拖线记下。
            return
        return self._restore(self._redo, self._undo)

    def _restore(self, source, target):
        document, tokens, origin, positions = source.pop()
        target.append((self.document, self._tokens, self.origin, positions))
        if positions:
            return self._apply_cells(document, positions)
        self.document, self._tokens, self.origin = document, tokens, origin

    def _record(self, document, positions=()):
        # 仅存文档会让撤销外框后仍用新坐标的 OCR 再分格，下一次拖线就串位。
        self._undo.append((document, self._tokens, self.origin, positions))
        self._redo.clear()
