"""表格复核与验算。以单元格为导航单位，同格可有多条原因。"""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from enum import Enum
import re
from types import MappingProxyType

from .amounts import excel_value
from .headers import amount_header


class Kind(Enum):
    LOW_CONFIDENCE = "low_confidence"
    SPLIT = "split"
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


# 允许“本月合计：”等后缀标签，不把“综合计划”中的“合计”当成明细边界。
_TOTAL = re.compile(r"(?:[合总小]\s*计|\b(?:sub\s*)?total)[\s:：]*\Z", re.IGNORECASE)
_PAGE_TOTAL = re.compile(r"^\s*(?:[本当]\s*)?页\s*[合总小]\s*计[\s:：]*\Z")


def total_findings(rows, page_starts=()):
    starts = dict(page_starts)
    starts[0] = False
    details = []
    page_start = 0
    for r, row in enumerate(rows):
        if r in starts:
            page_start = len(details)
            if not starts[r] and amount_header(row):
                continue
        if not any(_TOTAL.search(text) for text in row):
            details.append(r)
            continue
        # 本页小计不进跨页总计，也不能让前几页明细从总计中消失。
        local = any(_PAGE_TOTAL.search(text) for text in row)
        scope = details[page_start:] if local else details
        if scope:
            for c, text in enumerate(row):
                value = excel_value(text)
                if value is not None:
                    evidence = tuple(rows[i][c] for i in scope) + (text,)
                    yield from _check_total((r, c), Decimal(value), evidence)
        if not local:
            details.clear()
            page_start = 0


def _check_total(location, current, evidence):
    amounts = evidence[:-1]
    values = [excel_value(raw) for raw in amounts]
    if None in values:
        # 脏字和歧义分隔符都不能当作分界线，更不能只比较其下方的部分明细。
        reason = "有空白金额" if any(not raw.strip() for raw in amounts) else "有金额无法确定"
        yield Finding(Kind.INCOMPLETE, Severity.WARNING, location,
                      f"无法完整验算：上方明细{reason}，请对照原凭证核对。", evidence=evidence)
        return
    details = list(map(Decimal, values))
    numbers = [current, *details]
    # 大额与多位小数混排时也要保留最后一位差额。
    with localcontext() as context:
        context.prec = (max(n.adjusted() for n in numbers) + 1 + len(str(len(numbers)))
                        - min(n.as_tuple().exponent for n in numbers))
        expected = sum(details)
        difference = current - expected
    if difference:
        yield Finding(Kind.TOTAL_MISMATCH, Severity.ERROR, location,
                      f"合计不符：上方明细合计 {expected:,f}，当前值 {current:,f}，差额 {difference:+,f}",
                      evidence=evidence)


def findings(document):
    totals = {item.location: item for item in total_findings(document.rows, document.page_starts)}
    result = {}
    for r, row in enumerate(document.cells):
        for c, cell in enumerate(row):
            items = []
            if total := totals.get((r, c)):
                if cell.confirmed_total == total.evidence:
                    prefix = "已确认原凭证" if total.kind == Kind.TOTAL_MISMATCH else "已确认原值，"
                    total = replace(total, status=Status.CONFIRMED, message=prefix + total.message)
                items.append(total)
            if cell.status == Status.PENDING or (cell.status and cell.needs_review):
                if cell.split:
                    kind, reason = Kind.SPLIT, "原文字跨越多列，已按表格线自动拆分"
                else:
                    kind, reason = Kind.LOW_CONFIDENCE, "该单元格识别把握较低"
                items.append(Finding(kind, Severity.WARNING, (r, c), reason, Status(cell.status)))
            if items:
                result[r, c] = tuple(items)
    return MappingProxyType(result)


def pending_cells(items_by_cell):
    return tuple(pos for pos, items in items_by_cell.items() if any(item.pending for item in items))


def severity(items):
    return Severity.ERROR if any(item.severity == Severity.ERROR for item in items) else Severity.WARNING
