"""金额分隔符的保守预览：含义不唯一时保留原文，不使用浮点数。"""

from dataclasses import dataclass
from decimal import Decimal, localcontext
import re
from typing import Literal


@dataclass(frozen=True)
class AmountPreview:
    before: str
    after: str
    status: Literal["changed", "unchanged", "ambiguous", "skipped"]
    reason: str = ""


_FORMATS = ((".", ","), (",", "."), (" ", ","), (" ", "."), ("'", "."))


def _candidate(text: str, group: str, decimal: str) -> str | None:
    parts = text.split(decimal)
    if len(parts) > 2 or (len(parts) == 2 and not re.fullmatch(r"[0-9]+", parts[1])):
        return None
    integer = parts[0]
    if not re.fullmatch(r"[0-9]+", integer) and not re.fullmatch(
        r"[0-9]{1,3}(?:" + re.escape(group) + r"[0-9]{3})+", integer
    ):
        return None
    digits = integer.replace(group, "")
    # 前导零常见于编号；不猜测它是否是金额，也不丢失这些零。
    if len(digits) > 1 and digits.startswith("0"):
        return None
    formatted = re.sub(r"\B(?=([0-9]{3})+(?![0-9]))", ",", digits)
    return formatted + ("." + parts[1] if len(parts) == 2 else "")


def preview_amount(raw: str) -> AmountPreview:
    """返回原表预览；调用方只应用 changed，并将整批应用放入一次撤销。"""
    if not isinstance(raw, str):
        raise TypeError("金额单元格必须是字符串")
    text = raw.strip()
    if not text:
        return AmountPreview(raw, raw, "skipped", "空白")

    prefix = suffix = ""
    if text.startswith("(") and text.endswith(")"):
        prefix, suffix, text = "(", ")", text[1:-1]
    elif text[0] in "+-−":
        prefix, text = text[0], text[1:]
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("’", "'")
    candidates = {
        prefix + value + suffix
        for group, decimal in _FORMATS
        if (value := _candidate(text, group, decimal)) is not None
    }
    if not candidates:
        return AmountPreview(raw, raw, "skipped", "非金额格式，保持原样")
    if len(candidates) > 1:
        return AmountPreview(raw, raw, "ambiguous", "格式无法唯一确定，保持原样")
    after = candidates.pop()
    return AmountPreview(raw, after, "unchanged" if after == raw else "changed")


_CURRENCY = r"(?:[¥￥$€£]|RMB|CNY|USD|HKD|EUR)"
_EXCEL_AMOUNT = re.compile(
    rf"(?:(?P<sign>[+−-]) *)?(?:(?P<prefix>{_CURRENCY}) *(?:(?P<inner>[+−-]) *)?)?"
    # 同一整数只能采用一种分组方式，逗号旁的空格不算独立分组。
    r"(?P<number>(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:(?: *, *[0-9]{3})+|(?: +[0-9]{3})+))(?:\.[0-9]+)?)"
    rf" *(?P<suffix>{_CURRENCY})?",
    re.IGNORECASE | re.ASCII,
)


def _excel_value(raw: str) -> str | None:
    text = raw.strip().replace("\u00a0", " ").replace("\u202f", " ").replace("　", " ")
    accounting = (text[:1], text[-1:]) in (("(", ")"), ("（", "）"))
    match = _EXCEL_AMOUNT.fullmatch(text[1:-1].strip() if accounting else text)
    if not match:
        return None
    sign, prefix, inner, number, suffix = match.groups("")
    if (prefix and suffix) or (sign and inner) or (accounting and (sign or inner)):
        return None
    if not (prefix or suffix):
        if accounting and re.fullmatch(r"(?:19|20)[0-9]{2}\.(?:0?[1-9]|1[0-2])", number):
            return None
        # 孤立的三位尾数可能是小数，也可能是千分组。
        if re.fullmatch(r"[1-9][0-9]{0,2}[,.][0-9]{3}", number):
            return None
    value = number.replace(",", "").replace(" ", "")
    # 与剪贴板的长整数保护保持一致，避免把分组账号改写成金额。
    if "." not in value and len(value) >= 12:
        return None
    return ("-" if accounting or (sign or inner) in ("-", "−") else "") + value


def clean_excel_amount(raw: str) -> str:
    """只清洗整格可辨的金额，保留小数位和无法判断的原文。"""
    return _excel_value(raw) or raw


# 允许“本月合计：”等后缀标签，不把“综合计划”中的“合计”当成明细边界。
_TOTAL = re.compile(r"(?:[合总小]\s*计|\b(?:sub\s*)?total)[\s:：]*\Z", re.IGNORECASE)


def total_warnings(rows):
    """只验算同列连续明细，上一条合计、空白和不确定的金额都是边界。"""
    totals = {r for r, row in enumerate(rows) if any(_TOTAL.search(text) for text in row)}
    warnings = {}
    for r in totals:
        for c, text in enumerate(rows[r]):
            value = _excel_value(text)
            if value is None:
                continue
            details = []
            for i in range(r - 1, -1, -1):
                if i in totals or (part := _excel_value(rows[i][c])) is None:
                    break
                details.append(Decimal(part))
            if not details:
                continue
            current = Decimal(value)
            numbers = [current, *details]
            # 大额与多位小数混排时也要保留最后一位差额。
            with localcontext() as context:
                context.prec = (max(n.adjusted() for n in numbers) + 1 + len(str(len(numbers)))
                                - min(n.as_tuple().exponent for n in numbers))
                expected = sum(details)
                difference = expected - current
                if difference:
                    warnings[r, c] = f"明细之和 {expected:,f}，当前识别 {current:,f}（差 {difference:,f}）"
    return warnings
