"""只统计能明确读作数字的选区内容，百分数始终用百分点表示。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re


@dataclass(frozen=True)
class Summary:
    count: int
    total: str = ""
    average: str = ""


_NUMBER = re.compile(
    r"(?:(?P<prefix>[+−-](?:\s*[¥￥$€£])?|[¥￥$€£](?:\s*[+−-])?)\s*)?"
    r"(?P<value>(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?|\.[0-9]+)"
    r"(?:\s*(?P<percent>%))?"
)

# OCR 只有文本边界。取完整字段，避免从日期、编号或错误的千分位里截出数字。
_FIELD = re.compile(
    r"(?<![^\s:：;；，、|])(?<!\d[:：])(?P<opening>\(\s*)?" + _NUMBER.pattern
    + r"(?(opening)\s*\))(?=$|[\s;；，、|]|,(?=\s))"
)


def summarize_text(text):
    return summarize(match[0] for line in text.splitlines() for match in _FIELD.finditer(line))


def _parse(text):
    text = text.strip()
    accounting = text.startswith("(") and text.endswith(")")
    match = _NUMBER.fullmatch(text[1:-1].strip() if accounting else text)
    if not match:
        return None
    prefix, value, percent = match.groups("")
    if accounting and any(sign in prefix for sign in "+−-"):
        return None
    if percent and any(symbol in prefix for symbol in "¥￥$€£"):
        return None
    # 裸括号年份常是期间注释，保留带币种、分组、小数或百分号的明确数值。
    if accounting and not prefix and not percent and re.fullmatch(r"(?:19|20)[0-9]{2}", value):
        return None
    negative = accounting or "-" in prefix or "−" in prefix
    return Decimal(("-" if negative else "") + value.replace(",", "")), percent


def summarize(texts):
    numbers = [parsed for text in texts if (parsed := _parse(text))]
    count = len(numbers)
    if count < 2:
        return None
    suffix = numbers[0][1]
    if any(unit != suffix for _, unit in numbers):
        return Summary(count)

    # Decimal 默认的 28 位精度也会截去大额合计的分位。给进位和均值舍入留出空间。
    places = max(-value.as_tuple().exponent for value, _ in numbers)
    digits = max(value.adjusted() for value, _ in numbers) + 1
    with localcontext() as context:
        context.prec = max(1, digits) + places + 2 * len(str(count)) + 3
        context.rounding = ROUND_HALF_UP
        total = sum(value for value, _ in numbers)
        mean = round(total / count, max(places, 2))
        average = f"{mean if mean else abs(mean):,f}"
        if places < 2:
            average = average.rstrip("0").rstrip(".")
        return Summary(count, f"{total:,.{places}f}" + suffix, average + suffix)
