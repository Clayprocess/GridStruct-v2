"""离线财务词条与十进制量级换算。"""

from decimal import Decimal, localcontext
import re

from .terms import TERMS

_INDEX = {word.lower(): pair for word, pair in TERMS.items()}
_HOMOGRAPHS = {"so", "mom", "tin", "roe", "vat", "cogs"}
_CURRENCY = {"$": "美元", "USD": "美元", "¥": "元", "￥": "元", "CNY": "元", "RMB": "元"}
_POWER = {"K": 3, "M": 6, "B": 9, "千": 3, "万": 4, "亿": 8, "万亿": 12}
_AMOUNT = re.compile(
    r"([+−－-]?)(?:(USD|CNY|RMB|[$¥￥])[ \t]*)?"
    r"((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)[ \t]*"
    r"([Bb][Pp][Ss]|K|M|B|千|万亿|万|亿)(美元|元)?"
)
# 截图按整段查找，不能把日期、版本、错误分组或编号的尾段当成独立金额。
HOVER_PATTERN = (
    r"(?<![A-Za-z0-9_$¥￥+−－./-])(?<![0-9],)" + _AMOUNT.pattern
    # 千克、千瓦等不能截成单独的量级。带元的完整金额可以紧接中文。
    + r"(?!(?<=[千万亿])\p{Han})"
    + r"(?![A-Za-z0-9_万亿千]|[./-][0-9])"
    + r"|(?<![A-Za-z0-9_-])[A-Za-z_’'-]+(?:&[A-Za-z]+)*(?![A-Za-z0-9_-])"
)


def finance_entry(word):
    key = word.lower()
    if key in _HOMOGRAPHS and not word.isupper() and word != "MoM":
        return None
    if key in _INDEX:
        title, note = _INDEX[key]
        result = f"{title}\n{note}"
        return dict(word=word, headword=key, phonetic="", senses=[["", result]], forms=[], result=result)

    match = _AMOUNT.fullmatch(word)
    if not match:
        return None
    sign, prefix, number, scale, suffix = match.groups()
    percent = scale.lower() == "bps"
    if (percent and (prefix or suffix)) or (prefix and suffix):
        return None
    digits = ("-" if sign in ("-", "−", "－") else "") + number.replace(",", "")
    with localcontext() as context:
        context.prec = max(28, len(digits))
        value = Decimal(digits).scaleb(-2 if percent else _POWER[scale])
    plain = format(value, "f")
    if "." in plain:
        plain = plain.rstrip("0").rstrip(".")
    if percent:
        whole, _, decimals = plain.partition(".")
        plain = f"{whole}.{decimals.ljust(2, '0')}%"
        result = f"= {plain}"
    else:
        currency = _CURRENCY.get(prefix, suffix or "")
        result = f"= {Decimal(plain):,f}" + (f" {currency}" if currency else "")
    return dict(word=word, headword=key, phonetic="", senses=[["", result]], forms=[],
                result=result, copyValue=plain)
