"""表格复核与验算。以单元格为导航单位，同格可有多条原因。"""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from enum import Enum
import re
from statistics import median_low
from types import MappingProxyType

from .amounts import excel_value
from .excel import _header_type
from .headers import amount_header


class Kind(Enum):
    LOW_CONFIDENCE = "low_confidence"
    SPLIT = "split"
    COLUMN_PATTERN = "column_pattern"
    INK_CONFLICT = "ink_conflict"
    TOTAL_MISMATCH = "total_mismatch"
    INCOMPLETE = "incomplete"


class Severity(Enum):
    WARNING = "warning"
    ERROR = "error"


class Status(str, Enum):
    PENDING = "pending"
    CORRECTED = "corrected"
    CONFIRMED = "confirmed"


@dataclass(frozen=True, slots=True)
class Finding:
    kind: Kind
    severity: Severity
    location: tuple[int, int]
    message: str
    status: Status = Status.PENDING
    # 只有参与验算的明细和合计全部相同时，才能沿用上次确认。
    evidence: tuple[str, ...] = ()

    @property
    def is_total(self):
        return self.kind in (Kind.TOTAL_MISMATCH, Kind.INCOMPLETE)

    @property
    def pending(self):
        return self.status == Status.PENDING

    @property
    def exportable(self):
        return self.pending or (self.kind == Kind.TOTAL_MISMATCH and self.status == Status.CONFIRMED)


# 允许“本月合计：”等后缀标签，不把“综合计划”中的“合计”或“不计入合计”当成明细边界。
_TOTAL = re.compile(r"(?:[合总小]\s*计|\b(?:sub\s*)?total)[\s:：]*\Z", re.IGNORECASE)
_PAGE_TOTAL = re.compile(r"^\s*(?:[本当]\s*)?页\s*[合总小]\s*计[\s:：]*\Z")
_NOT_TOTAL = re.compile(
    r"(?:(?:不|未)\s*(?:计入|纳入|包含|含|包括|属于|算作|作为)|非)\s*"
    r"(?:[本当]\s*[表页次]\s*)?(?:[合总小]\s*计|\b(?:sub\s*)?total)[\s:：]*\Z",
    re.IGNORECASE,
)
_REMARK_HEADER = re.compile(r"备注|说明|附注|\b(?:comment|note|remark|memo)s?\b", re.IGNORECASE)


def _remark_columns(row):
    return frozenset(c for c, label in enumerate(row) if _REMARK_HEADER.search(label))


def _role(row, possible_header, remark_cols=()):
    if possible_header and amount_header(row):
        return "header"
    for c, text in enumerate(row):
        if c in remark_cols:
            continue
        if _TOTAL.search(text) and not _NOT_TOTAL.search(text):
            return "page" if _PAGE_TOTAL.search(text) else "total"
    return "detail"


def _classify_rows(rows, starts):
    roles = []
    remark_cols = frozenset()
    for r, row in enumerate(rows):
        role = _role(row, starts.get(r) is False, remark_cols)
        if role == "header":
            remark_cols = _remark_columns(row)
        roles.append(role)
    return roles


def _scopes(roles, starts):
    details = []
    page_start = 0
    for r, role in enumerate(roles):
        if r in starts:
            page_start = len(details)
        if role == "detail":
            details.append(r)
        elif role == "page":
            yield r, tuple(details[page_start:])
        elif role == "total":
            yield r, tuple(details)
            details.clear()
            page_start = 0


def _amount_columns(roles, rows):
    """按最近的明确表头行记录各列是否为明确金额列，续页去重表头沿用上一表头。"""
    current = ()
    result = {}
    for r, (role, row) in enumerate(zip(roles, rows)):
        if role == "header":
            current = tuple(_header_type(label) == "number" for label in row)
        elif role in ("total", "page"):
            result[r] = current
    return result


def _total(rows, r, c, scope, *, amount_column=False):
    if not scope:
        return None
    raw = rows[r][c]
    evidence = tuple(rows[i][c] for i in scope) + (raw,)
    if (value := excel_value(raw)) is not None:
        return _check_total((r, c), Decimal(value), evidence)
    if (amount_column and raw.strip()
            and any(excel_value(rows[i][c]) is not None for i in scope)):
        return Finding(Kind.INCOMPLETE, Severity.WARNING, (r, c),
                      "无法验算：合计值待核对，请对照原凭证核对。", evidence=evidence)
    return None


def total_findings(rows, page_starts=()):
    starts = dict(page_starts)
    starts[0] = False
    roles = _classify_rows(rows, starts)
    amount_cols = _amount_columns(roles, rows)
    for r, scope in _scopes(roles, starts):
        flags = amount_cols.get(r, ())
        for c in range(len(rows[r])):
            is_amount = c < len(flags) and flags[c]
            if item := _total(rows, r, c, scope, amount_column=is_amount):
                yield item


def _check_total(location, current, evidence):
    amounts = evidence[:-1]
    values = [excel_value(raw) for raw in amounts]
    if None in values:
        # 脏字和歧义分隔符都不能当作分界线，更不能只比较其下方的部分明细。
        reason = "有空白金额" if any(not raw.strip() for raw in amounts) else "有金额无法确定"
        return Finding(Kind.INCOMPLETE, Severity.WARNING, location,
                      f"无法完整验算：上方明细{reason}，请对照原凭证核对。", evidence=evidence)
    details = list(map(Decimal, values))
    numbers = [current, *details]
    # 大额与多位小数混排时也要保留最后一位差额。
    with localcontext() as context:
        context.prec = (max(n.adjusted() for n in numbers) + 1 + len(str(len(numbers)))
                        - min(n.as_tuple().exponent for n in numbers))
        expected = sum(details)
        difference = current - expected
    if difference:
        return Finding(Kind.TOTAL_MISMATCH, Severity.ERROR, location,
                      f"合计不符：上方明细合计 {expected:,f}，当前值 {current:,f}，差额 {difference:+,f}",
                      evidence=evidence)


def _column_outliers(rows, roles, c):
    """只从明细推断长编号的常见位数；短表和长度分散的列不作推断。"""
    # 非金额表头也可能单独标出数量或单价，沿用 Excel 的列名判定。
    types = {_header_type(row[c]) for r, row in enumerate(rows) if r == 0 or roles[r] == "header"}
    if len(rows) < 4 or "number" in types:
        return set()
    values = {r: "".join(row[c].split()) for r, row in enumerate(rows)
              if roles[r] == "detail" and row[c].strip()}
    # 未识别为金额表头的首行也可能只有列名。续页首行的长号仍参与统计。
    if 0 in values and not any(ch.isdecimal() for ch in values[0]):
        del values[0]
    lengths = [len(s) for s in values.values() if len(s) >= 10 and s.isdecimal()]
    if len(lengths) < 3 or 2 * len(lengths) <= len(values):
        return set()
    # 单个小数点可能是识别杂点。无明确列名时，非纯数字格中须有重复且占多数的数值证据。
    if "text" not in types:
        mixed = [s for s in values.values() if not s.isdecimal()]
        numbers = sum(excel_value(s, allow_long=True) is not None for s in mixed)
        if numbers >= 2 and 2 * numbers > len(mixed):
            return set()
    length = median_low(lengths)
    support = sum(abs(n - length) <= 1 for n in lengths)
    if support < 3 or 2 * support <= len(values):
        return set()
    return {r for r, s in values.items() if (s.isdecimal() and abs(len(s) - length) > 1)
            or (not s.isdecimal() and len(s) > 1)}


def _cell_findings(pos, cell, total, outlier):
    items = []
    if total:
        if cell.confirmed_total == total.evidence:
            prefix = "已确认原凭证" if total.kind == Kind.TOTAL_MISMATCH else "已确认原值，"
            total = replace(total, status=Status.CONFIRMED, message=prefix + total.message)
        items.append(total)
    warning = next((t.ink_warning for t in cell.tokens if getattr(t, "ink_warning", "")), "")
    if outlier or warning:
        kind = Kind.COLUMN_PATTERN if outlier else Kind.INK_CONFLICT
        message = "与同列长编号的字符或位数不符，请对照原图核对。" if outlier else warning
        items.append(Finding(kind, Severity.WARNING, pos, message, Status(cell.status or Status.PENDING)))
    if cell.status == Status.PENDING or (cell.status and cell.needs_review):
        if cell.split:
            kind, reason = Kind.SPLIT, "原文字跨越多列，已按表格线自动拆分"
        else:
            kind, reason = Kind.LOW_CONFIDENCE, "该单元格识别把握较低"
        items.append(Finding(kind, Severity.WARNING, pos, reason, Status(cell.status)))
    return tuple(items)


def findings(document):
    rows = document.rows
    totals = {item.location: item for item in total_findings(rows, document.page_starts)}
    roles = _classify_rows(rows, {**dict(document.page_starts), 0: False})
    outliers = [_column_outliers(rows, roles, c) for c in range(document.grid.column_count)]
    result = {}
    for r, row in enumerate(document.cells):
        for c, cell in enumerate(row):
            pos = r, c
            if items := _cell_findings(pos, cell, totals.get(pos), r in outliers[c]):
                result[pos] = items
    return MappingProxyType(result)


class ReviewChecks:
    """工作台只维护当前页异常。续表按输出坐标取证，按当前页坐标呈现。"""

    def __init__(self, document, sheet, columns):
        self.columns = columns
        self.offset = len(sheet.cells) - len(document.cells)
        self.rows = list(sheet.rows)
        self.starts = dict(sheet.page_starts)
        self.starts[0] = False
        self.skip = int(bool(sheet.page_starts and sheet.page_starts[-1][1]))
        self.roles = _classify_rows(self.rows, self.starts)
        self.outliers = [_column_outliers(self.rows, self.roles, c) for c in columns]
        self._index()
        self._items = {}
        self.findings = MappingProxyType(self._items)
        self.pending = set()
        for r, row in enumerate(document.cells):
            for c, cell in enumerate(row):
                self._check((r, c), cell)

    def _index(self):
        self.scopes = dict(_scopes(self.roles, self.starts))
        self.amount_cols = _amount_columns(self.roles, self.rows)
        self.dependents = {}
        for total, scope in self.scopes.items():
            for r in scope:
                self.dependents.setdefault(r, []).append(total)

    def _check(self, pos, cell):
        r, c = pos
        i = r + self.offset
        total = None
        if r >= self.skip and i in self.scopes:
            col = self.columns[c]
            flags = self.amount_cols.get(i, ())
            is_amount = col < len(flags) and flags[col]
            total = _total(self.rows, i, col, self.scopes[i], amount_column=is_amount)
            if total:
                total = replace(total, location=pos)
        items = _cell_findings(pos, cell, total, r >= self.skip and i in self.outliers[c])
        if self._items.get(pos, ()) == items:
            return False
        if items:
            self._items[pos] = items
        else:
            del self._items[pos]
        if any(item.pending for item in items):
            self.pending.add(pos)
        else:
            self.pending.discard(pos)
        return True

    def update(self, document, changed):
        targets = set(changed)
        edits = {}
        columns = set()
        for r, c in changed:
            i, j = r + self.offset, self.columns[c]
            value = document.cell(r, c).text
            if r >= self.skip and self.rows[i][j] != value:
                if i not in edits:
                    edits[i] = list(self.rows[i])
                edits[i][j] = value
                columns.add(c)
                targets.update((t - self.offset, c) for t in self.dependents.get(i, ()))
        boundary = False
        header_changed = False
        for i, row in edits.items():
            self.rows[i] = tuple(row)
            if self.roles[i] == "header":
                header_changed = True
        if header_changed:
            new_roles = _classify_rows(self.rows, self.starts)
            if new_roles != self.roles:
                self.roles = new_roles
                boundary = True
        else:
            for i in edits:
                role = _role(self.rows[i], self.starts.get(i) is False, self._active_remark_cols(i))
                if self.roles[i] != role:
                    self.roles[i] = role
                    boundary = True
        if boundary or header_changed:
            # 明细变成小计（或反向）或表头变化会改变取证范围或金额列语义，只重验受影响的汇总行。
            old = self.scopes
            old_amount_cols = self.amount_cols
            self._index()
            for i in old.keys() | self.scopes.keys():
                if i >= self.offset and (
                        old.get(i) != self.scopes.get(i) or old_amount_cols.get(i) != self.amount_cols.get(i)):
                    targets.update((i - self.offset, c) for c in range(len(self.columns)))
        for c in range(len(self.columns)) if boundary else columns:
            current = _column_outliers(self.rows, self.roles, self.columns[c])
            targets.update((i - self.offset, c) for i in current ^ self.outliers[c] if i >= self.offset + self.skip)
            self.outliers[c] = current
        affected = set()
        for pos in targets:
            if self._check(pos, document.cell(*pos)):
                affected.add(pos)
        return affected

    def _active_remark_cols(self, row_index):
        for i in range(row_index - 1, -1, -1):
            if self.roles[i] == "header":
                return _remark_columns(self.rows[i])
        return frozenset()


def pending_cells(items_by_cell):
    return tuple(pos for pos, items in items_by_cell.items() if any(item.pending for item in items))


def severity(items):
    return Severity.ERROR if any(item.severity == Severity.ERROR for item in items) else Severity.WARNING
