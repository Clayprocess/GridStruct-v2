"""自动网格：原图表格线 + OCR 行列空白 + SLANet_plus 结构，打分择优。

整体移植自 v1 infrastructure/hybrid_grid_suggester.py（Clay 在 v1 实测过的方案），
常量与打分权重保持原值，只改成 numpy BGR 图像输入、去掉 v1 的协议层。
"""

from bisect import bisect_left, bisect_right
import math
from dataclasses import dataclass, replace
from itertools import pairwise
from statistics import median

import numpy as np

from .model import CellMerge, GridSpec, Rect, MIN_CELL_SIZE
from .review import compact_edge, record_notes

# 表格线检测：核长按原图比例，始终在原分辨率上做，不缩放。
MIN_RULE_KERNEL = 12
RULE_KERNEL_RATIO = 0.04
RULE_EVIDENCE_THRESHOLD = 0.10
STRONG_RULE_SUPPORT = 0.34
FULL_RULE_SUPPORT = 0.93
STRONG_RULE_SPAN = 0.42
MIN_HORIZONTAL_RULES = 2
MIN_VERTICAL_RULES = 2
MIN_RULE_INTERSECTIONS = 4
MIN_INTERSECTION_DENSITY = 0.35
ADAPTIVE_THRESHOLD_C = 7

# OCR 行列版面。
ROW_OVERLAP_THRESHOLD = 0.45
ROW_CENTER_DISTANCE_RATIO = 0.68
MIN_TEXT_ROWS = 2
MIN_COLUMN_GAP_HEIGHT_RATIO = 0.90
MIN_COLUMN_GAP_WIDTH_RATIO = 0.018
COLUMN_ALIGNMENT_TOLERANCE_RATIO = 0.035
COLUMN_REPEAT_RATIO = 0.45
MIN_COLUMN_REPEAT = 2
BULLET_WIDTH_HEIGHT_RATIO = 0.90
BULLET_LEFT_MARGIN_RATIO = 0.08
BULLET_MARKS = frozenset("•·●○▪▫■□◆◇▶▷►▸-–—*+☐☑✓✔")

# 几何与打分。
TOKEN_INSET_RATIO = 0.10
MIN_GRID_CELL_SIZE = MIN_CELL_SIZE
MIN_SNAP_RADIUS = 8
SNAP_RADIUS_RATIO = 0.025
MAX_SNAP_RADIUS = 56
RULE_MATCH_TOLERANCE_RATIO = 0.008
RULE_MATCH_MIN_TOLERANCE = 3

SCORE_BASE = 0.08
NON_CROSSING_WEIGHT = 0.28
RULE_SUPPORT_WEIGHT = 0.24
WHITESPACE_SUPPORT_WEIGHT = 0.12
REPEATED_ALIGNMENT_WEIGHT = 0.08
TOPOLOGY_VALIDITY_WEIGHT = 0.18
STRATEGY_EVIDENCE_WEIGHT = 0.06
CROSSING_PENALTY_WEIGHT = 0.42
UNEXPLAINED_RULE_PENALTY_WEIGHT = 0.30
TEXT_TOPOLOGY_VALIDITY = 0.65
MIN_AUTOMATIC_SCORE = 0.45
RULE_SNAP_SUPPORT_WEIGHT = 0.75
RULE_SNAP_SPAN_WEIGHT = 0.25
RULE_SNAP_DISTANCE_PENALTY = 0.10
WHITESPACE_DISTANCE_PENALTY = 0.05
WEAK_STRUCTURE_ALIGNMENT_SCALE = 0.67
MULTICOLUMN_TEXT_EVIDENCE = 0.50

STRUCTURE = "structure"
TEXT_ROWS = "text_rows"
MANUAL = "manual"
RULES = "rules"
PDF_COLUMNS = "pdf_columns"
BORDERLESS = "borderless"
STRATEGY_LABELS = {STRUCTURE: "自动网格", TEXT_ROWS: "按文字行", MANUAL: "仅留外框",
                   RULES: "按表格线", BORDERLESS: "按对齐列", PDF_COLUMNS: "按文字坐标"}
MESSAGES = {
    BORDERLESS: "已按列间留白和对齐的记录起点划分",
    RULES: "已按原图表格线划分",
    PDF_COLUMNS: "已按文字坐标划分",
    STRUCTURE: "已按原图表格线自动生成网格",
    TEXT_ROWS: "未检测到明显列线，已按文字行划分",
    MANUAL: "表格线不明显，已保留外框，可手动添加行列线",
}


@dataclass(frozen=True, slots=True)
class RuleLine:
    position: int
    support: float
    span_start: int
    span_end: int
    radius: int = 0
    runs: tuple = ()

    @property
    def span(self):
        return self.span_end - self.span_start


@dataclass(frozen=True, slots=True)
class RuleEvidence:
    horizontal_lines: tuple
    vertical_lines: tuple
    strong: bool
    image_width: int
    image_height: int
    local_divider: bool = False


@dataclass(frozen=True, slots=True)
class Candidate:
    grid: GridSpec
    strategy: str
    score: float


@dataclass(frozen=True, slots=True)
class Suggestion:
    selected: Candidate
    alternatives: tuple
    message: str


@dataclass(slots=True)
class _TextRow:
    tokens: list
    top: int
    bottom: int

    @property
    def center_y(self):
        return (self.top + self.bottom) / 2


def _rule_ink(gray):
    """Otsu 叠加自适应阈值，兼顾浅色细线和扫描底色。"""
    import cv2
    height, width = gray.shape
    threshold_type = cv2.THRESH_BINARY_INV if float(np.median(gray)) >= 128 else cv2.THRESH_BINARY
    _, ink = cv2.threshold(gray, 0, 255, threshold_type | cv2.THRESH_OTSU)
    block = min(width, height, 51)
    if block >= 15:
        block -= 0 if block % 2 else 1
        adaptive = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, threshold_type,
                                         block, ADAPTIVE_THRESHOLD_C)
        ink = cv2.bitwise_or(ink, adaptive)
    return ink


def rule_masks(image, *, with_ink=False):
    """原分辨率上的长横线、竖线掩膜。"""
    import cv2
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ink = _rule_ink(gray)
    horizontal_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(MIN_RULE_KERNEL, round(width * RULE_KERNEL_RATIO)), 1)))
    vertical_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(
        cv2.MORPH_RECT, (1, max(MIN_RULE_KERNEL, round(height * RULE_KERNEL_RATIO)))))
    vertical_mask = _supported_verticals(gray, horizontal_mask, vertical_mask)
    if with_ink:
        return horizontal_mask, vertical_mask, ink
    return horizontal_mask, vertical_mask


def _supported_verticals(gray, horizontal, vertical):
    """以横线的对比度为参照。淡线须在两端接上横线，不能沿扫描纹跨越表间空白。"""
    import cv2
    if not horizontal.any() or not vertical.any():
        return vertical
    paper = cv2.mean(gray)[0]
    contrast = paper - cv2.mean(gray, mask=horizontal)[0]
    if contrast <= 2 * ADAPTIVE_THRESHOLD_C:
        return vertical
    dark = cv2.inRange(gray, 0, round(paper - .25 * contrast))
    core = vertical & cv2.dilate(dark, np.ones((7, 3), np.uint8))
    if np.array_equal(core, vertical):
        return vertical
    # 两端恰好落在不同表的横线上时，还须有并行竖线支撑中间的格距。
    parallel = np.count_nonzero(vertical, axis=1)
    for contour in cv2.findContours(vertical, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        strip = horizontal[:, max(0, x - 2):x + w + 2]
        if (strip[max(0, y - 3):y + 3].any() and strip[y + h - 3:y + h + 3].any()
                and np.mean(parallel[y:y+h] > w) >= FULL_RULE_SUPPORT):
            core[y:y+h, x:x+w] = vertical[y:y+h, x:x+w]
    return core


def detect_rules(image, masks=None):
    """在原分辨率上找长横线/竖线。"""
    height, width = image.shape[:2]
    if masks is None:
        horizontal_mask, vertical_mask, ink = rule_masks(image, with_ink=True)
    else:
        horizontal_mask, vertical_mask = masks
        ink = None
    horizontal = _extract_lines(horizontal_mask, np.count_nonzero(horizontal_mask, axis=1) / width, True)
    vertical = _extract_lines(vertical_mask, np.count_nonzero(vertical_mask, axis=0) / height, False)

    strong_horizontal = _strong(horizontal, width)
    strong_vertical = _strong(vertical, height)
    strong_intersections = sum(
        1 for h in strong_horizontal for v in strong_vertical
        if h.span_start - 2 <= v.position <= h.span_end + 2 and v.span_start - 2 <= h.position <= v.span_end + 2)
    possible = len(strong_horizontal) * len(strong_vertical)
    strong = (len(strong_horizontal) >= MIN_HORIZONTAL_RULES and len(strong_vertical) >= MIN_VERTICAL_RULES
              and strong_intersections >= MIN_RULE_INTERSECTIONS
              and strong_intersections / possible >= MIN_INTERSECTION_DENSITY)
    local = strong and _has_local_divider(image, horizontal, vertical, horizontal_mask, vertical_mask, ink=ink)
    return RuleEvidence(horizontal, vertical, strong, width, height, local)


def _strong(lines, extent):
    return tuple(line for line in lines
                 if line.support >= STRONG_RULE_SUPPORT and line.span / extent >= STRONG_RULE_SPAN)


def _extract_lines(mask, evidence, horizontal):
    groups = []
    for index in np.flatnonzero(evidence >= RULE_EVIDENCE_THRESHOLD):
        if groups and index == groups[-1][-1] + 1:
            groups[-1].append(int(index))
        else:
            groups.append([int(index)])
    lines = []
    for group in groups:
        weights = np.maximum(evidence[group], 1e-6)
        position = round(float(np.dot(group, weights) / weights.sum()))
        region = mask[group, :] if horizontal else mask[:, group]
        runs = _runs(np.any(region > 0, axis=0 if horizontal else 1))
        start, end = max(runs, key=lambda run: run[1] - run[0])
        radius = max(position - group[0], group[-1] - position)
        lines.append(RuleLine(position, min(1.0, float(evidence[group].max())), start, end, radius, runs))
    return tuple(lines)


def _runs(values):
    padded = np.concatenate(([False], values, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1]).tolist()
    return tuple(zip(edges[::2], edges[1::2]))


# ---- 按 OCR 行和列空白建网格 ----

def _has_local_divider(image, horizontal, vertical, horizontal_mask, vertical_mask, *, ink=None):
    # 一格长的分隔线在长表中可能不足整轴的 10%。按相邻框线之间的跨度
    # 查贯通墨迹，避免把重复对齐、彼此断开的字形当成分隔线。
    import cv2
    borders = [[line for line in lines
                if line.support >= FULL_RULE_SUPPORT or line.span >= FULL_RULE_SUPPORT * extent]
               for lines, extent in ((horizontal, image.shape[1]), (vertical, image.shape[0]))]
    if min(map(len, borders)) < 2:
        return False
    for axis, mask in enumerate((vertical_mask, horizontal_mask.T)):
        kernel = max(MIN_RULE_KERNEL, round(len(mask) * RULE_KERNEL_RATIO))
        limit = max(kernel, len(mask) * RULE_EVIDENCE_THRESHOLD)
        for first, last in pairwise(borders[axis]):
            start, end = first.position, last.position
            if end - start > limit + 2:
                continue
            # 比形态学核更短的线会在开运算时消失，优先复用 rule_masks 已生成的 ink 图。
            source = mask
            if end - start < kernel + 2:
                if ink is None:
                    ink = _rule_ink(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
                source = ink if axis == 0 else ink.T
            band = source[start+1:end]
            through = np.count_nonzero(band, axis=0) >= len(band) * FULL_RULE_SUPPORT
            for line in borders[1-axis]:
                radius = max(3, line.radius + 1)
                through[max(0, line.position - radius):line.position + radius + 1] = False
            if through.any():
                return True
    return False


def _ruled_grid(rules, *, scan):
    """只在横竖线完整贯通时直接还原网格，局部断线仍交给结构模型识别合并格。"""
    if rules.local_divider:
        return None
    axes = []
    for lines, extent in ((rules.horizontal_lines, rules.image_height),
                          (rules.vertical_lines, rules.image_width)):
        full = [line.position for line in lines if line.support >= FULL_RULE_SUPPORT]
        if (len(full) < 2 or full[0] > 6 or full[-1] < extent - 7
                or any(STRONG_RULE_SUPPORT <= line.support < FULL_RULE_SUPPORT for line in lines)):
            return None
        axes.append(full)
    if scan:
        # 中段小断口可能使最长连续段失效。回退到总覆盖时也不能少掉一整格。
        for lines, length, edges in ((rules.horizontal_lines, rules.image_width, axes[1]),
                                     (rules.vertical_lines, rules.image_height, axes[0])):
            minimum = edges[-1] - edges[0] - min(b - a for a, b in pairwise(edges)) / 3
            if any(line.support >= FULL_RULE_SUPPORT and line.support * length < minimum for line in lines):
                return None
    if len(axes[0]) + len(axes[1]) >= 5:
        return GridSpec((0, *axes[0][1:-1], rules.image_height),
                        (0, *axes[1][1:-1], rules.image_width)).compact()


def closed_grid(rules):
    """扫描线可能横移几个线宽。要求每条连续线都抵达对边，不能只看单列像素数。"""
    if rules.local_divider:
        return None
    axes = []
    for lines, extent, length in ((rules.horizontal_lines, rules.image_height, rules.image_width),
                                  (rules.vertical_lines, rules.image_width, rules.image_height)):
        margin = max(6, round(min(.08 * length, .015 * max(extent, length))))
        full = [line.position for line in lines
                if line.span_start <= margin and line.span_end >= length - margin]
        if len(full) < 2 or full[0] > margin or full[-1] < extent - margin - 1:
            return None
        axes.append(full)
    # 触及两个交点的短线可能界定合并格。孤立的字形笔画不算。
    for lines, positions, edges in ((rules.horizontal_lines, *axes),
                                    (rules.vertical_lines, *axes[::-1])):
        # 按交点到外框的距离复核。宽表的倾斜容差不能吞掉一整行矮表头或合计格。
        tolerance = min(b - a for a, b in pairwise(edges)) / 3
        for line in lines:
            if line.position in positions:
                if line.span_start > edges[0] + tolerance or line.span_end < edges[-1] - tolerance:
                    return None
            elif sum(line.span_start - 2 <= edge <= line.span_end + 2 for edge in edges) >= 2:
                return None
    if sum(map(len, axes)) >= 5:
        return GridSpec((0, *axes[0][1:-1], rules.image_height),
                        (0, *axes[1][1:-1], rules.image_width)).compact()


def _pdf_grid(tokens, width, height):
    """按 PDF 字框的公共空隙分列。折行次数与记录数无关，支持度只看跨列基线。"""
    rows = _cluster_rows(tokens)
    unit = median(t.box.height for t in tokens)
    # 同基线的两列可能仍在同一个文本框，投影必须用字框，不能用整行的外接矩形。
    spans = [[(left, right) for t in row.tokens for _, left, right in t.chars] for row in rows]
    gap = max(3, .35 * unit)
    aligned = [i for i, line in enumerate(spans)
               if any(b[0] - a[1] >= gap for a, b in pairwise(line))]
    if len(aligned) < 2:
        return None
    first = aligned[0]
    bands = []
    for left, right in sorted(span for line in spans[first:] for span in line):
        if not bands or left - bands[-1][1] >= gap:
            bands.append([left, right])
        else:
            bands[-1][1] = max(bands[-1][1], right)
    if len(bands) < 2:
        return None
    cuts = [round((a[1] + b[0]) / 2) for a, b in pairwise(bands)]
    vertical = (0, *cuts, width)
    # 至少两条满列基线，避免把只出现一次的词间距切开。
    anchors = [i for i in aligned
               if len({bisect_right(cuts, (x + end) / 2) for x, end in spans[i]}) == len(bands)]
    if len(anchors) < 2:
        return None
    # 满列行之间优先找明确的段间留白。日期、备注的续行只占少数列，跟随同段。
    gaps = [b.top - a.bottom for a, b in pairwise(rows)]
    breaks = set(range(1, first + 1))
    for start, end in pairwise(anchors):
        boundary = max(range(start, end), key=gaps.__getitem__)
        breaks.add(boundary + 1 if gaps[boundary] > .75 * unit else end)
    breaks.update(i + 1 for i, gap in enumerate(gaps) if gap > 1.5 * unit)
    horizontal = [0, *(round((rows[i-1].bottom + rows[i].top) / 2) for i in sorted(breaks)), height]
    merges = tuple(CellMerge(i, 0, i + 1, len(bands)) for i in range(first)
                   if any(rows[i].tokens[0].box.left < x < rows[i].tokens[-1].box.right for x in cuts))
    return GridSpec(tuple(horizontal), vertical, merges).compact()


def text_grid(tokens, width, height, *, insets=None):
    """返回 (网格, 列对齐重复度)；文字行不足时返回 None。"""
    if insets is None:
        usable = [token for token in tokens if token.text.strip()]
        if len(usable) < MIN_TEXT_ROWS:
            return None
        insets = [_inset(token.box) for token in usable]
    else:
        pairs = [(token, box) for token, box in zip(tokens, insets) if token.text.strip()]
        if len(pairs) < MIN_TEXT_ROWS:
            return None
        usable, insets = [p[0] for p in pairs], [p[1] for p in pairs]
    rows = _cluster_rows(usable)
    if len(rows) < MIN_TEXT_ROWS:
        return None
    axis = _axis_clearance(insets, height, True)
    horizontal = [0]
    for previous, following in pairwise(rows):
        horizontal.append(_nearest_clear(round((previous.bottom + following.top) / 2),
                                         round(previous.center_y) + 1, round(following.center_y) - 1,
                                         axis))
    horizontal.append(height)
    vertical, alignment = _column_lines(rows, width, insets)
    return GridSpec(_regularize(horizontal, height), vertical).compact(), alignment


def _cluster_rows(tokens):
    median_height = float(median(token.box.height for token in tokens))
    rows = []
    for token in sorted(tokens, key=lambda item: (item.box.center_y, item.box.left)):
        best, best_distance = None, math.inf
        for row in rows[-3:]:
            overlap = max(0, min(row.bottom, token.box.bottom) - max(row.top, token.box.top))
            ratio = overlap / min(row.bottom - row.top, token.box.height)
            distance = abs(row.center_y - token.box.center_y)
            if ((ratio >= ROW_OVERLAP_THRESHOLD or distance <= median_height * ROW_CENTER_DISTANCE_RATIO)
                    and distance < best_distance):
                best, best_distance = row, distance
        if best is None:
            rows.append(_TextRow([token], token.box.top, token.box.bottom))
        else:
            best.tokens.append(token)
            best.top = min(best.top, token.box.top)
            best.bottom = max(best.bottom, token.box.bottom)
    for row in rows:
        row.tokens.sort(key=lambda item: item.box.left)
    rows.sort(key=lambda row: row.center_y)
    return rows


def _column_lines(rows, extent, insets):
    """同一位置的列间空白在足够多行里重复出现才算一列；行首项目符号不算。"""
    median_height = float(median(token.box.height for row in rows for token in row.tokens))
    minimum_gap = max(median_height * MIN_COLUMN_GAP_HEIGHT_RATIO, extent * MIN_COLUMN_GAP_WIDTH_RATIO)
    observations = []
    for row_index, row in enumerate(rows):
        for pair_index, (left, right) in enumerate(pairwise(row.tokens)):
            if right.box.left - left.box.right < minimum_gap:
                continue
            if pair_index == 0 and _is_bullet(left, median_height, extent):
                continue
            observations.append((row_index, left.box.right, right.box.left))
    tolerance = max(6, round(extent * COLUMN_ALIGNMENT_TOLERANCE_RATIO))
    clusters = []
    for observation in sorted(observations, key=lambda value: value[2]):
        matching = [cluster for cluster in clusters
                    if abs(median(item[2] for item in cluster) - observation[2]) <= tolerance]
        if matching:
            min(matching, key=lambda cluster: abs(median(item[2] for item in cluster) - observation[2])).append(observation)
        else:
            clusters.append([observation])
    required = max(MIN_COLUMN_REPEAT, math.ceil(len(rows) * COLUMN_REPEAT_RATIO))
    accepted = [cluster for cluster in clusters if len({item[0] for item in cluster}) >= required]
    if not accepted:
        return (0, extent), 0.0

    axis = _axis_clearance(insets, extent, False)
    positions, supports = [], []
    for cluster in accepted:
        corridor_start = max(item[1] for item in cluster)
        corridor_end = min(item[2] for item in cluster)
        target = (round((corridor_start + corridor_end) / 2) if corridor_start < corridor_end
                  else round(median(item[2] for item in cluster)))
        position = _nearest_clear(target, max(MIN_GRID_CELL_SIZE, target - tolerance),
                                  min(extent - MIN_GRID_CELL_SIZE, target + tolerance), axis)
        if not positions or abs(position - positions[-1]) >= MIN_GRID_CELL_SIZE:
            positions.append(position)
            supports.append(min(1.0, len({item[0] for item in cluster}) / len(rows)))
    vertical = _regularize((0, *sorted(positions), extent), extent)
    return vertical, _clamp(sum(supports) / len(supports))


def _is_bullet(token, median_height, extent):
    value = token.text.strip()
    return bool(value) and len(value) <= 2 and (
        all(character in BULLET_MARKS for character in value)
        or (token.box.width <= median_height * BULLET_WIDTH_HEIGHT_RATIO
            and token.box.left <= extent * BULLET_LEFT_MARGIN_RATIO))


# ---- 把 SLANet 的近似坐标吸到原图证据上，拓扑不变 ----

def snap_grid(grid, rules, tokens, *, insets=None):
    if insets is None:
        insets = [_inset(token.box) for token in tokens]
    horizontal = _snap_axis(grid.horizontal_lines, rules.image_height, rules.horizontal_lines, insets, True)
    vertical = _snap_axis(grid.vertical_lines, rules.image_width, rules.vertical_lines, insets, False)
    return GridSpec(horizontal, vertical, grid.merges).compact()


def _avoid_words(spec, rules, tokens, vertical_rules):
    """只移动缺少贯通线支撑的模型轴。真实列线旁的框边重叠在落格时处理。"""
    if spec.merges:
        return spec, 1.
    topology = 1.
    vertical = spec.vertical_lines
    boxes = [t.box for t in tokens]
    axis = None
    for i, cut in enumerate(vertical[1:-1], 1):
        # 整列是否固定看各段总覆盖。某行断口处的词尾由落格时单独保护。
        if any(abs(line.position - cut) <= 2 for line in vertical_rules):
            continue
        crossing = [t for t in tokens if compact_edge(t, cut, vertical_rules)]
        if not crossing:
            continue
        radius = round(.5 * median(t.box.height for t in crossing))
        if axis is None:
            axis = _axis_clearance(boxes, rules.image_width, False)
        x = _nearest_clear(cut, max(vertical[i-1] + MIN_CELL_SIZE, cut - radius),
                           min(vertical[i+1] - MIN_CELL_SIZE, cut + radius), axis)
        if axis[0][x] < axis[0][cut]:
            spec = spec.with_moved_line("v", i, x)
            vertical = spec.vertical_lines
        if any(compact_edge(t, vertical[i], vertical_rules) for t in crossing):
            topology = 0.

    # 两条基线在同列上下分离且相邻整行空着，才把错位的横轴移到两者之间。
    rows = [[] for _ in range(spec.row_count)]
    for box in boxes:
        r, c = spec.cell_at(box.center_x, box.center_y)
        rows[r].append((c, box))
    for i in range(1, len(rows)):
        above, below = rows[i-1], rows[i]
        if bool(above) == bool(below):
            continue
        cut = spec.horizontal_lines[i]
        if any(abs(line.position - cut) <= 2 and line.span >= .5 * rules.image_width
               for line in rules.horizontal_lines):
            continue
        ordered = sorted(above or below, key=lambda item: (item[0], item[1].top))
        gaps = [(a.bottom, b.top) for (c, a), (d, b) in pairwise(ordered)
                if c == d and b.top - a.bottom >= max(a.height, b.height)
                and max(a.left, b.left) < min(a.right, b.right)]
        if not gaps:
            continue
        y = round(median((a + b) / 2 for a, b in gaps))
        if (spec.horizontal_lines[i-1] + MIN_CELL_SIZE <= y <= spec.horizontal_lines[i+1] - MIN_CELL_SIZE
                and all(a <= y <= b for a, b in gaps) and not any(b.top < y < b.bottom for b in boxes)):
            spec = spec.with_moved_line("h", i, y)
            rows[i] = [item for item in ordered if item[1].center_y >= y]
        else:
            topology = 0.
    return spec, topology


def _snap_axis(lines, extent, rule_lines, insets, horizontal):
    axis = None
    snapped = [0]
    for index, target in enumerate(lines[1:-1], start=1):
        neighbour = max(MIN_SNAP_RADIUS, min(target - lines[index - 1], lines[index + 1] - target) // 2)
        radius = min(MAX_SNAP_RADIUS, max(MIN_SNAP_RADIUS, round(extent * SNAP_RADIUS_RATIO)), neighbour)
        candidates = [line for line in rule_lines
                      if abs(line.position - target) <= radius and line.support >= RULE_EVIDENCE_THRESHOLD]
        if candidates:
            snapped.append(max(candidates, key=lambda line: (
                line.support * RULE_SNAP_SUPPORT_WEIGHT + min(1.0, line.span / extent) * RULE_SNAP_SPAN_WEIGHT
                - abs(line.position - target) / radius * RULE_SNAP_DISTANCE_PENALTY)).position)
        else:
            if axis is None:
                axis = _axis_clearance(insets, extent, horizontal)
            snapped.append(_nearest_clear(target, max(MIN_GRID_CELL_SIZE, target - radius),
                                          min(extent - MIN_GRID_CELL_SIZE, target + radius), axis))
    snapped.append(extent)
    return _regularize(snapped, extent)


# ---- 打分：不同来源的候选在同一套原图证据上比较 ----

def score(grid, strategy, tokens, rules, *, alignment, topology, insets=None):
    if insets is None:
        insets = tuple(_inset(token.box) for token in tokens)
    crossing = _crossing_ratio(grid, tokens, insets=insets)
    if strategy == STRUCTURE:
        evidence = 1.0 if rules.strong else alignment * WEAK_STRUCTURE_ALIGNMENT_SCALE
    else:
        evidence = 1.0 if not rules.strong and grid.column_count == 1 else MULTICOLUMN_TEXT_EVIDENCE
    raw = (SCORE_BASE
           + NON_CROSSING_WEIGHT * (1.0 - crossing)
           + RULE_SUPPORT_WEIGHT * _rule_support(grid, rules)
           + WHITESPACE_SUPPORT_WEIGHT * _whitespace_support(grid, tokens, insets=insets)
           + REPEATED_ALIGNMENT_WEIGHT * _clamp(alignment)
           + TOPOLOGY_VALIDITY_WEIGHT * _clamp(topology)
           + STRATEGY_EVIDENCE_WEIGHT * evidence
           - CROSSING_PENALTY_WEIGHT * crossing
           - UNEXPLAINED_RULE_PENALTY_WEIGHT * _unexplained_rules(grid, rules))
    return Candidate(grid, strategy, _clamp(raw))


def _crossing_ratio(grid, tokens, *, insets=None):
    """被网格线穿过的文字占比；合并单元格内部不画的线不算穿过。"""
    if not tokens:
        return 0.0
    boxes = tuple(_inset(token.box) for token in tokens) if insets is None else insets
    h_lines = grid.horizontal_lines
    v_lines = grid.vertical_lines
    h_last = len(h_lines) - 1
    v_last = len(v_lines) - 1
    merges = grid.merges
    crossed = 0
    for token, box in zip(tokens, boxes):
        h_lo = bisect_right(h_lines, box.top)
        if h_lo < 1:
            h_lo = 1
        h_hi = bisect_left(h_lines, box.bottom)
        if h_hi > h_last:
            h_hi = h_last
        v_lo = bisect_right(v_lines, box.left)
        if v_lo < 1:
            v_lo = 1
        v_hi = bisect_left(v_lines, box.right)
        if v_hi > v_last:
            v_hi = v_last
        if h_lo >= h_hi and v_lo >= v_hi:
            continue
        row = column = None
        hit = False
        if h_lo < h_hi:
            if not merges:
                hit = True
            else:
                row, column = grid.cell_at(round(token.box.center_x), round(token.box.center_y))
                for index in range(h_lo, h_hi):
                    if not any(m.top < index < m.bottom and m.left <= column < m.right for m in merges):
                        hit = True
                        break
        if not hit and v_lo < v_hi:
            for index in range(v_lo, v_hi):
                value = v_lines[index]
                if token.pdf_text and not any(left < value < right for _, left, right in token.chars):
                    continue
                if not merges:
                    hit = True
                    break
                if row is None:
                    row, column = grid.cell_at(round(token.box.center_x), round(token.box.center_y))
                if not any(m.left < index < m.right and m.top <= row < m.bottom for m in merges):
                    hit = True
                    break
        crossed += hit
    return crossed / len(tokens)


def _rule_support(grid, rules):
    values = (_axis_rule_support(grid.horizontal_lines, rules.horizontal_lines, rules.image_height)
              + _axis_rule_support(grid.vertical_lines, rules.vertical_lines, rules.image_width))
    return sum(values) / len(values)


def _axis_rule_support(lines, rule_lines, extent):
    tolerance = max(RULE_MATCH_MIN_TOLERANCE, round(extent * RULE_MATCH_TOLERANCE_RATIO))
    return [max((rule.support for rule in rule_lines if abs(rule.position - line) <= tolerance), default=0.0)
            for line in lines]


def _unexplained_rules(grid, rules):
    """有线表里明显的线没被网格用上，说明候选漏了行列。"""
    if not rules.strong:
        return 0.0
    pairs = ((_strong(rules.horizontal_lines, rules.image_width), grid.horizontal_lines, rules.image_height),
             (_strong(rules.vertical_lines, rules.image_height), grid.vertical_lines, rules.image_width))
    total = unexplained = 0.0
    for strong, lines, extent in pairs:
        tolerance = max(RULE_MATCH_MIN_TOLERANCE, round(extent * RULE_MATCH_TOLERANCE_RATIO))
        for rule in strong:
            total += rule.support
            if not any(abs(rule.position - line) <= tolerance for line in lines):
                unexplained += rule.support
    return unexplained / total if total else 0.0


def _whitespace_support(grid, tokens, *, insets=None):
    internal = grid.row_count - 1 + grid.column_count - 1
    if internal <= 0 or not tokens:
        return 0.0
    boxes = tuple(_inset(token.box) for token in tokens) if insets is None else insets
    h_lines = grid.horizontal_lines
    v_lines = grid.vertical_lines
    h_last = len(h_lines) - 1
    v_last = len(v_lines) - 1
    h_crossed = bytearray(len(h_lines))
    v_crossed = bytearray(len(v_lines))
    for box in boxes:
        lo = bisect_right(h_lines, box.top)
        if lo < 1:
            lo = 1
        hi = bisect_left(h_lines, box.bottom)
        if hi > h_last:
            hi = h_last
        for index in range(lo, hi):
            h_crossed[index] = 1
        lo = bisect_right(v_lines, box.left)
        if lo < 1:
            lo = 1
        hi = bisect_left(v_lines, box.right)
        if hi > v_last:
            hi = v_last
        for index in range(lo, hi):
            v_crossed[index] = 1
    supported = internal - sum(h_crossed) - sum(v_crossed)
    return supported / internal


def _repeated_alignment(grid, tokens):
    internal = grid.vertical_lines[1:-1]
    if not internal or not tokens:
        return 0.0
    # 中心落在横线上的文字同时参与相邻两行的对齐评分。
    rows = [[token.box for token in tokens if top <= token.box.center_y <= bottom]
            for top, bottom in pairwise(grid.horizontal_lines)]
    values = []
    for line in internal:
        aligned = 0
        for boxes in rows:
            if (any(box.right <= line for box in boxes)
                    and any(box.left >= line for box in boxes)
                    and not any(box.left < line < box.right for box in boxes)):
                aligned += 1
        values.append(min(1.0, aligned / max(2, grid.row_count * COLUMN_REPEAT_RATIO)))
    return sum(values) / len(values)


# ---- 汇总 ----

def _empty_top_row(grid, tokens, rules):
    lines = grid.horizontal_lines
    if (grid.row_count < 2 or any(m.top == 0 for m in grid.merges)
            or any(t.box.center_y < lines[1] for t in tokens)):
        return False
    if not any(line.position <= 6 and line.support >= .70 for line in rules.horizontal_lines):
        return True
    # 有顶线时只消除模型在留白里虚构的短行，保留实际有线分隔的空表头。
    return (lines[1] < .65 * median(b - a for a, b in pairwise(lines))
            and not any(abs(line.position - lines[1]) <= RULE_MATCH_MIN_TOLERANCE
                        for line in rules.horizontal_lines)
            and not any(line.support >= .70 and (line.position <= 6 or line.position >= rules.image_width - 7)
                        for line in rules.vertical_lines))


def _complete_axis(lines, edges, count):
    # 长表缺一格时整线覆盖仍可能超过 93%。最长连续段必须连接两侧外框。
    borders = [line.position for line in edges if line.support >= FULL_RULE_SUPPORT]
    if len(borders) < 2:
        return False
    pitch = min(b - a for a, b in pairwise(borders))
    full = 0
    for line in lines:
        if line.support >= FULL_RULE_SUPPORT:
            if line.span_start > borders[0] + 2 or line.span_end < borders[-1] - 1:
                return False
            full += 1
        elif line.span >= pitch - 2:
            # 只有一行的短分隔线也可能是合并证据，排除不足一格的字形笔画。
            return False
    return full == count + 1


def _has_priority(candidate, rules, *, records=False):
    return candidate.score >= MIN_AUTOMATIC_SCORE and (
        candidate.strategy in (RULES, PDF_COLUMNS)
        or (candidate.strategy == BORDERLESS and (records or not _strong(rules.horizontal_lines, rules.image_width)))
    )


def _has_deep_crossing(spec, tokens, *, tolerance=2):
    """区分 1-2px 擦线与真正跨线合并/溢出文字；后者绝不跳过结构模型。"""
    h_lines = spec.horizontal_lines
    v_lines = spec.vertical_lines
    h_last = len(h_lines) - 1
    v_last = len(v_lines) - 1
    for token in tokens:
        box = _inset(token.box)
        if box.bottom - box.top > 2 * tolerance:
            lo = max(1, bisect_right(h_lines, box.top + tolerance))
            hi = min(h_last, bisect_left(h_lines, box.bottom - tolerance))
            if lo < hi:
                return True
        if box.right - box.left > 2 * tolerance:
            lo = max(1, bisect_right(v_lines, box.left + tolerance))
            hi = min(v_last, bisect_left(v_lines, box.right - tolerance))
            for index in range(lo, hi):
                value = v_lines[index]
                if not token.pdf_text or any(left < value < right for _, left, right in token.chars):
                    return True
    return False


def can_skip_structure(candidate, tokens, rules, *, selected_only=False):
    """工作台要保留可切换的候选，只有规则能独立定格时才跳过结构推理。"""
    # 无强横线时加入模型不会移除对齐列，STRUCTURE 又没有排序优先权。
    if selected_only and candidate.strategy == BORDERLESS and _has_priority(candidate, rules):
        return True
    spec = candidate.grid
    if spec.merges or min(spec.row_count, spec.column_count) < 2 or not tokens:
        return False
    if candidate.strategy == RULES:
        h, v = rules.horizontal_lines, rules.vertical_lines
        if not (_complete_axis(h, v, spec.row_count) and _complete_axis(v, h, spec.column_count)):
            return False
        crossing = _crossing_ratio(spec, tokens)
        if not crossing:
            return True
        # 完整贯通的矢量闭合表允许极少数 1-2px 擦线跳过模型；凡真正深跨框线一律交给 SLANet 核查合并格。
        return (crossing <= 0.02 and all(t.pdf_text for t in tokens)
                and not _has_deep_crossing(spec, tokens))

    if candidate.strategy not in (BORDERLESS, PDF_COLUMNS) or spec.row_count < 3:
        return False
    if (_strong(rules.horizontal_lines, rules.image_width)
            or _strong(rules.vertical_lines, rules.image_height)):
        return False
    # 无线表须逐行满列且有公共列缝。空格、多行、粘连框或跨列表头交给模型。
    if len(tokens) != spec.row_count * spec.column_count or any(t.score < .85 for t in tokens):
        return False
    rows = [[] for _ in range(spec.row_count)]
    columns = [[] for _ in range(spec.column_count)]
    unit = median(t.box.height for t in tokens)
    for token in tokens:
        box = token.box
        r, c = spec.cell_at(box.center_x, box.center_y)
        if (c and box.left < spec.vertical_lines[c] + .15 * unit
                or c + 1 < spec.column_count and box.right > spec.vertical_lines[c+1] - .15 * unit):
            return False
        rows[r].append((c, box.center_y))
        columns[c].append((box.left, box.center_x, box.right))
    for row in rows:
        if len({c for c, _ in row}) != spec.column_count:
            return False
        centers = [y for _, y in row]
        if max(centers) - min(centers) > .4 * unit:
            return False
    for column in columns:
        if min(max(xs) - min(xs) for xs in zip(*column)) > unit:
            return False
    return not _crossing_ratio(spec, tokens)


def suggest(image, tokens, structure=None, *, masks=None, region_source="manual", projected=None,
            rules=None):
    """structure 为 SLANet 网格（失败时 None）；返回按分数排好的候选。"""
    height, width = image.shape[:2]
    if rules is None:
        rules = detect_rules(image, masks)
    insets = tuple(_inset(token.box) for token in tokens)
    candidates = []
    notes = {}
    if projected is not None:
        # 跨列附注不参与列缝投影，也不应作为列线切字的反证。
        notes = record_notes(projected)
        main = [t for t in tokens if t.box not in notes]
        main_insets = tuple(box for t, box in zip(tokens, insets) if t.box not in notes)
        candidates.append(score(projected, BORDERLESS, main, rules, alignment=1., topology=1., insets=main_insets))
    pdf = any(t.pdf_text for t in tokens)
    scan = region_source == "ruled" and bool(tokens) and not pdf
    # 闭合判断仍看最长连续段；避让和落格时断口两侧各自有效，多个断口也不能丢掉短段。
    vertical_rules = ()
    if scan:
        vertical_rules = tuple(line for line in rules.vertical_lines
                               if line.support >= STRONG_RULE_SUPPORT
                               and sum(b - a for a, b in line.runs) >= height * STRONG_RULE_SPAN)
    ruled = closed_grid(rules) if scan else None
    if ruled is None and tokens and (structure is None or pdf) and rules.strong:
        ruled = _ruled_grid(rules, scan=scan)
    elif tokens and all(t.pdf_text for t in tokens) and not rules.strong:
        projected = _pdf_grid(tokens, width, height)
        if projected:
            candidates.append(score(projected, PDF_COLUMNS, tokens, rules, alignment=1., topology=1., insets=insets))
    if structure is not None:
        snapped = snap_grid(structure, rules, tokens, insets=insets)
        topology = 1.
        if scan:
            snapped, topology = _avoid_words(snapped, rules, tokens, vertical_rules)
        if region_source != "manual" and tokens and _empty_top_row(snapped, tokens, rules):
            snapped = snapped.without_line("h", 1)
        candidates.append(score(snapped, STRUCTURE, tokens, rules,
                                alignment=_repeated_alignment(snapped, tokens), topology=topology, insets=insets))
    if ruled and (not scan or structure is None or ruled != snapped):
        candidates.append(score(ruled, RULES, tokens, rules, alignment=1., topology=1., insets=insets))
    text = text_grid(tokens, width, height, insets=insets) if tokens else None
    if text is not None:
        candidates.append(score(text[0], TEXT_ROWS, tokens, rules, alignment=text[1],
                                topology=TEXT_TOPOLOGY_VALIDITY, insets=insets))

    # 完整框线或纯空白对齐列优先；存在明显横线（如三线表）时按分数与结构模型择优。
    ranked, seen = [], set()
    def rank(item):
        # 分笔横线并非三线表的边框；结构模型常把每条附注当作单独的一行。
        return _has_priority(item, rules, records=bool(notes)), item.score, rules.strong and item.strategy == STRUCTURE

    for candidate in sorted(candidates, key=rank, reverse=True):
        if candidate.grid not in seen:
            seen.add(candidate.grid)
            spec = replace(candidate.grid, region_source=region_source, vertical_rules=vertical_rules)
            ranked.append(replace(candidate, grid=spec))
    if not ranked or ranked[0].score < MIN_AUTOMATIC_SCORE:
        manual = Candidate(GridSpec((0, height), (0, width), region_source=region_source), MANUAL, 0.0)
        return Suggestion(manual, tuple(item for item in ranked if item.grid != manual.grid),
                          MESSAGES[MANUAL])
    selected, alternatives = ranked[0], tuple(ranked[1:])
    return Suggestion(selected, alternatives, MESSAGES[selected.strategy])


# ---- 几何工具 ----

def _inset(rect):
    """文字框四边各收 10%，避免框边擦线被误判为穿过。"""
    dx = min(max(1, round(rect.width * TOKEN_INSET_RATIO)), max(1, (rect.width - 1) // 2))
    dy = min(max(1, round(rect.height * TOKEN_INSET_RATIO)), max(1, (rect.height - 1) // 2))
    left, right, top, bottom = rect.left + dx, rect.right - dx, rect.top + dy, rect.bottom - dy
    if right <= left:
        left, right = rect.left, rect.right
    if bottom <= top:
        top, bottom = rect.top, rect.bottom
    return Rect(left, top, right, bottom)


def _axis_clearance(boxes, extent, horizontal):
    """按轴一次计算每个像素穿过的文字框数及最近框边距离。"""
    if not boxes:
        return [0] * (extent + 1), [0] * (extent + 1)
    starts = np.fromiter((b.top if horizontal else b.left for b in boxes), np.intp, len(boxes))
    ends = np.fromiter((b.bottom if horizontal else b.right for b in boxes), np.intp, len(boxes))
    # 按中心裁表后文字框可能伸出裁区，框外的边仍参与距离计算。
    offset = max(0, -starts.min(), -ends.min())
    starts += offset
    ends += offset
    size = max(extent + offset, starts.max(), ends.max()) + 1
    edges = np.zeros(size, dtype=bool)
    edges[starts] = edges[ends] = True
    valid = starts < ends
    left = np.bincount(starts[valid], minlength=size)
    right = np.bincount(ends[valid], minlength=size)
    # 两端都不算穿字，当前位置结束的框先扣，开始的框到下一像素才计入。
    crossings = np.cumsum(left - right) - left
    positions = np.arange(size)
    previous = np.maximum.accumulate(np.where(edges, positions, -size))
    following = np.minimum.accumulate(np.where(edges, positions, size * 2)[::-1])[::-1]
    distance = np.minimum(positions - previous, following - positions)
    return crossings[offset:].tolist(), distance[offset:].tolist()


def _nearest_clear(target, lower, upper, axis):
    """区间内穿过文字最少、离文字边缘最远且靠近目标的位置。"""
    if lower > upper:
        return target
    crossings, distance = axis
    best_count, best_score = math.inf, -math.inf
    for position in range(lower, upper + 1):
        count = crossings[position]
        if count > best_count:
            continue
        score = distance[position] - abs(position - target) * WHITESPACE_DISTANCE_PENALTY
        if count < best_count or score > best_score:
            best, best_count, best_score = position, count, score
    return best


def _regularize(lines, extent):
    result = [0]
    internal = len(lines) - 2
    for offset, value in enumerate(lines[1:-1]):
        lower = result[-1] + 1
        upper = extent - (internal - offset)
        if lower > upper:
            raise ValueError("网格放不进图像范围")
        result.append(max(lower, min(upper, round(value))))
    result.append(extent)
    return tuple(result)


def _clamp(value):
    return max(0.0, min(1.0, float(value)))
