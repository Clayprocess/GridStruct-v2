"""表格复核与验算。以单元格为导航单位，同格可有多条原因。"""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from enum import Enum
import re
from types import MappingProxyType

from .amounts import excel_value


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


def total_findings(rows):
    start = 0
    for r, row in enumerate(rows):
        if not any(_TOTAL.search(text) for text in row):
            continue
        for c, text in enumerate(row):
            value = excel_value(text)
            if value is None:
                continue
            details = []
            blank = False
            first = r
            for i in range(r - 1, start - 1, -1):
                raw = rows[i][c]
                if not raw.strip():
                    blank = True
                elif (part := excel_value(raw)) is not None:
                    details.append(Decimal(part))
                else:
                    # 表头、含义不明的金额仍是边界，不能跨过去取数。
                    break
                first = i
            if blank:
                # 空白不能当作零，也不能只把空白下方的金额拿来比较。
                yield Finding(Kind.INCOMPLETE, Severity.WARNING, (r, c),
                              "无法完整验算：上方明细有空白金额，请对照原凭证核对。",
                              evidence=tuple(rows[j][c] for j in range(first, r + 1)))
                continue
            if not details:
                continue
            current = Decimal(value)
            numbers = [current, *details]
            # 大额与多位小数混排时也要保留最后一位差额。
            with localcontext() as context:
                context.prec = (max(n.adjusted() for n in numbers) + 1 + len(str(len(numbers)))
                                - min(n.as_tuple().exponent for n in numbers))
                expected = sum(details)
                difference = current - expected
            if difference:
                yield Finding(Kind.TOTAL_MISMATCH, Severity.ERROR, (r, c),
                              f"合计不符：上方明细合计 {expected:,f}，当前值 {current:,f}，差额 {difference:+,f}",
                              evidence=tuple(rows[j][c] for j in range(first, r + 1)))
        start = r + 1


def findings(document):
    totals = {item.location: item for item in total_findings(document.rows)}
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


def severity(items):
    return Severity.ERROR if any(item.severity == Severity.ERROR for item in items) else Severity.WARNING
