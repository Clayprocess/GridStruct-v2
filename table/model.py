"""表格网格、单元格与文档：纯数据，坐标一律是原图物理像素。

移植自 v1 domain/models.py，只保留截图表格用到的部分。
"""

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import pairwise
from typing import Literal

from .headers import numeric_evidence
from .validation import Status, findings, pending_cells

# 模型置信度只是复核提示，不代表真实正确率；阈值沿用 v1。
LOW_CONFIDENCE_WEIGHTED = 0.85
LOW_CONFIDENCE_MINIMUM = 0.70

MIN_CELL_SIZE = 5  # 所有来源和手动编辑共用原图像素线距。

PENDING = Status.PENDING.value
CONFIRMED = Status.CONFIRMED.value
CORRECTED = Status.CORRECTED.value


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def center_x(self):
        return (self.left + self.right) / 2

    @property
    def center_y(self):
        return (self.top + self.bottom) / 2


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """同页 OCRResult 原文中的 Python 字符下标 [start, end)，不随裁框平移。"""
    item_id: str
    start: int
    end: int
    # 字框压线时，分格可能只去掉中间的空格。仅这时需要逐字映射到原文。
    indices: tuple = ()

    def select(self, positions):
        original = self.indices or range(self.start, self.end)
        indices = tuple(original[i] for i in positions)
        start, end = indices[0], indices[-1] + 1
        return SourceSpan(self.item_id, start, end, () if end - start == len(indices) else indices)


@dataclass(frozen=True, slots=True)
class Token:
    """chars：识别模型给出的逐字横向位置 ((字, left, right), ...)，不含空格；旧结果为空。
    split：OCR 把相邻两列的文字合成一个框，分格时沿列线切出来的一段。"""
    text: str
    score: float
    box: Rect
    chars: tuple = ()
    split: bool = False
    source: SourceSpan | None = None
    pdf_text: bool = False


@dataclass(frozen=True, slots=True)
class CellMerge:
    """右、下边界不含；覆盖 [top, bottom) × [left, right)。"""
    top: int
    left: int
    bottom: int
    right: int

    def contains(self, row, column):
        return self.top <= row < self.bottom and self.left <= column < self.right

    def overlaps(self, other):
        return not (self.bottom <= other.top or other.bottom <= self.top
                    or self.right <= other.left or other.right <= self.left)


@dataclass(frozen=True, slots=True)
class GridSpec:
    horizontal_lines: tuple
    vertical_lines: tuple
    merges: tuple = ()
    # 空表也要把外框来源交给校对层。网格方案按几何去重，来源不参与比较。
    region_source: Literal["ruled", "borderless", "manual", "fallback"] = field(default="manual", compare=False)
    # 落格时需区分穿过字缝的实线和模型估计的列轴。证据保留裁区原坐标，不随拖线平移。
    vertical_rules: tuple = field(default=(), compare=False, repr=False)
    _merge_map: dict | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        for lines in (self.horizontal_lines, self.vertical_lines):
            if len(lines) < 2 or lines[0] != 0 or any(a >= b for a, b in pairwise(lines)):
                raise ValueError("网格线必须从 0 开始严格递增")
        for index, merge in enumerate(self.merges):
            if not (0 <= merge.top < merge.bottom <= self.row_count
                    and 0 <= merge.left < merge.right <= self.column_count):
                raise ValueError("合并单元格超出网格")
            if any(merge.overlaps(other) for other in self.merges[index + 1:]):
                raise ValueError("合并单元格不能重叠")

    @property
    def row_count(self):
        return len(self.horizontal_lines) - 1

    @property
    def column_count(self):
        return len(self.vertical_lines) - 1

    def freeze_edges(self, rows):
        # 合并区内部不能分窗，末行或末列须留给滚动区域。
        blocked = set()
        for merge in self.merges:
            start, end = (merge.top, merge.bottom) if rows else (merge.left, merge.right)
            blocked.update(range(start + 1, end))
        return (i for i in range(self.row_count if rows else self.column_count) if i not in blocked)

    def freeze_panes(self, rows, columns):
        def snap(count, vertical):
            if not count:
                return 0
            return min(self.freeze_edges(vertical), key=lambda i: (abs(i - count), -i))
        return snap(rows, True), snap(columns, False)

    def merge_at(self, row, column):
        if not self.merges:
            return None
        if self._merge_map is None:
            index = {(r, c): merge for merge in self.merges
                     for r in range(merge.top, merge.bottom)
                     for c in range(merge.left, merge.right)}
            object.__setattr__(self, "_merge_map", index)
        return self._merge_map.get((row, column))

    def anchor(self, row, column):
        merge = self.merge_at(row, column)
        return (merge.top, merge.left) if merge is not None else (row, column)

    def is_covered(self, row, column):
        return self.anchor(row, column) != (row, column)

    def cell_at(self, x, y):
        """原图坐标所在的格子（未折算合并）；框外取最近的边缘格。"""
        row = max(0, min(self.row_count - 1, bisect_right(self.horizontal_lines, y) - 1))
        column = max(0, min(self.column_count - 1, bisect_right(self.vertical_lines, x) - 1))
        return row, column

    def cell_rect(self, row, column):
        """锚点格返回整个合并区域。"""
        merge = self.merge_at(row, column)
        top, left, bottom, right = ((merge.top, merge.left, merge.bottom, merge.right) if merge is not None
                                    else (row, column, row + 1, column + 1))
        return Rect(self.vertical_lines[left], self.horizontal_lines[top],
                    self.vertical_lines[right], self.horizontal_lines[bottom])

    def lines(self, orientation):
        return self.horizontal_lines if orientation == "h" else self.vertical_lines

    def _with_lines(self, orientation, lines, merges):
        # 删线后两侧合并区域可能并到一起，后出现的重叠合并让位给先出现的。
        kept = []
        for merge in merges:
            if (merge.bottom - merge.top) * (merge.right - merge.left) > 1 and not any(merge.overlaps(m) for m in kept):
                kept.append(merge)
        if orientation == "h":
            return replace(self, horizontal_lines=tuple(lines), merges=tuple(kept))
        return replace(self, vertical_lines=tuple(lines), merges=tuple(kept))

    def compact(self):
        """移除过近的内部边界，不把模型生成的空白窄格强行撑宽；外框始终保留。"""
        grid = self
        for orientation in ("h", "v"):
            index = 1
            while index < len(grid.lines(orientation)) - 1:
                lines = grid.lines(orientation)
                if lines[index] - lines[index - 1] < MIN_CELL_SIZE or lines[-1] - lines[index] < MIN_CELL_SIZE:
                    grid = grid.without_line(orientation, index)
                else:
                    index += 1
        return grid

    def with_line(self, orientation, position):
        """插入一条线；跨过它的合并区域随之多占一行/列。"""
        lines = self.lines(orientation)
        index = bisect_right(lines, position)
        shift = lambda value: value + (value >= index)
        merges = [CellMerge(shift(m.top), m.left, shift(m.bottom), m.right) if orientation == "h"
                  else CellMerge(m.top, shift(m.left), m.bottom, shift(m.right)) for m in self.merges]
        return self._with_lines(orientation, (*lines[:index], position, *lines[index:]), merges)

    def without_line(self, orientation, index):
        """删掉第 index 条内部线，两侧的行/列并成一个。"""
        lines = self.lines(orientation)
        start = lambda value: value - (value >= index)
        end = lambda value: value - (value > index)
        merges = [CellMerge(start(m.top), m.left, end(m.bottom), m.right) if orientation == "h"
                  else CellMerge(m.top, start(m.left), m.bottom, end(m.right)) for m in self.merges]
        return self._with_lines(orientation, (*lines[:index], *lines[index + 1:]), merges)

    def with_moved_line(self, orientation, index, position):
        lines = list(self.lines(orientation))
        lines[index] = position
        return self._with_lines(orientation, lines, self.merges)

    def with_merge(self, merge):
        """新合并吞掉与它相交的旧合并。"""
        return replace(self, merges=(*(m for m in self.merges if not m.overlaps(merge)), merge))

    def without_merges(self, cells):
        return replace(self, merges=tuple(m for m in self.merges if not any(m.contains(*cell) for cell in cells)))


@dataclass(frozen=True, slots=True)
class CellCorrection:
    """保留人工文字对应的原图区域，合并后拆分时仍能找回原位置。"""
    box: Rect
    text: str
    status: str
    # 拖线会改变校正框与格子的相对位置，不能再靠坐标判断改字发生在合并前还是合并后。
    whole_merge: bool = False


@dataclass(frozen=True, slots=True)
class TableCell:
    """status：空串为普通格；pending 待复核；confirmed 人工确认；corrected 人工改字。"""
    text: str = ""
    original_text: str = ""
    tokens: tuple = ()
    status: str = ""
    corrections: tuple = ()
    # 手工合并前各格的原值、状态和证据，整格改写后失效。
    parts: tuple = ()
    confirmed_total: tuple[str, ...] = ()
    export_type: Literal["auto", "number", "text"] = "auto"
    # 多格挤到一格后保留各自的文字位置，拆开时不能把合并后的类型套给所有文字。
    export_marks: tuple[tuple[float, float, str], ...] = ()

    @property
    def weighted_confidence(self):
        weights = [(token.score, len(token.text.strip())) for token in self.tokens]
        total = sum(count for _, count in weights)
        return sum(score * count for score, count in weights) / total if total else None

    @property
    def minimum_confidence(self):
        return min((token.score for token in self.tokens), default=None)

    @property
    def low_confidence(self):
        weighted, minimum = self.weighted_confidence, self.minimum_confidence
        return ((weighted is not None and weighted < LOW_CONFIDENCE_WEIGHTED)
                or (minimum is not None and minimum < LOW_CONFIDENCE_MINIMUM))

    @property
    def split(self):
        return any(token.split for token in self.tokens)

    @property
    def needs_review(self):
        return self.low_confidence or self.split

    @property
    def human(self):
        return self.status in (CONFIRMED, CORRECTED)


@dataclass(frozen=True)
class TableDocument:
    """cells 与网格同形；被合并覆盖的格子恒为空 TableCell。"""
    grid: GridSpec
    cells: tuple
    # 删行列仍占用原图来源，避免被正文收回或拖线后复活。
    deleted: tuple[Rect, ...] = ()
    # 续页在输出中的首行、是否已删除重复表头。去重后的首笔明细不能再猜作表头。
    page_starts: tuple[tuple[int, bool], ...] = ()
    _numeric_counts: tuple | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def source(self):
        return self.grid.region_source

    @property
    def rows(self):
        return tuple(tuple(cell.text for cell in row) for row in self.cells)

    @cached_property
    def column_types(self):
        from .excel import column_types
        return column_types(self)

    @cached_property
    def findings(self):
        return findings(self)

    @cached_property
    def pending_cells(self):
        return pending_cells(self.findings)

    @property
    def pending_count(self):
        return len(self.pending_cells)

    def cell(self, row, column):
        return self.cells[row][column]

    @property
    def numeric_counts(self):
        if self._numeric_counts is None:
            counts = tuple(sum(numeric_evidence(cell.text) for cell in column)
                           for column in zip(*self.cells[1:]))
            object.__setattr__(self, "_numeric_counts", counts)
        return self._numeric_counts

    def with_cell(self, row, column, cell):
        return self.with_cells({(row, column): cell})

    def with_cells(self, changes):
        rows = list(self.cells)
        # 续表只有在表头证据不足时才检查整列数值。沿用已算过的计数，避免改一格重扫全表。
        counts = list(self._numeric_counts or ())
        text_changed_cells = []
        for (r, c), cell in changes.items():
            old = rows[r][c]
            if cell.text != old.text:
                text_changed_cells.append((r, c))
                if counts and r:
                    counts[c] += numeric_evidence(cell.text) - numeric_evidence(old.text)
            if rows[r] is self.cells[r]:
                rows[r] = list(rows[r])
            rows[r][c] = cell
        for r in {r for r, _ in changes}:
            rows[r] = tuple(rows[r])
        document = replace(self, cells=tuple(rows))
        if counts:
            object.__setattr__(document, "_numeric_counts", tuple(counts))
        # 单格编辑或仅改导出类型时复用未变动列的列语义，避免每次编辑全表重扫。
        if (old_types := self.__dict__.get("column_types")) is not None:
            if not text_changed_cells:
                document.__dict__["column_types"] = old_types
            else:
                from .excel import _column_type, _header_rows, _header_type
                old_headers = _header_rows(self)
                new_headers = _header_rows(document)
                if old_headers == new_headers:
                    grid = document.grid
                    affected_cols = set()
                    for r, c in text_changed_cells:
                        merge = grid.merge_at(r, c)
                        if merge is not None:
                            affected_cols.update(range(merge.left, merge.right))
                        else:
                            affected_cols.add(c)
                    if len(affected_cols) < grid.column_count:
                        updated = list(old_types)
                        for c in affected_cols:
                            for r in reversed(new_headers):
                                mode = _header_type(document.cell(*grid.anchor(r, c)).text.strip())
                                if mode != "auto":
                                    break
                            else:
                                mode = _column_type([row[c].text.strip() for row in document.cells if row[c].text.strip()])
                            updated[c] = mode
                        document.__dict__["column_types"] = tuple(updated)
        return document
