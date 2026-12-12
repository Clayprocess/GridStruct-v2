"""只读快照规则。数字一致不代表否定、术语和语义正确。"""

import re
import unicodedata

from .package import TranslationError


def detect_direction(text):
    if re.search(r"[\u3400-\u9fff]", text):
        return "zh", "en"
    if re.search("[A-Za-z]", text):
        return "en", "zh"
    raise TranslationError("无法判断中英方向，请手动选择。")


_IDENTIFIER = re.compile(r"编号|编码|账号|序号|单号|合同号|代码|\b(?:id|no|ref|sku|iban|bic)\b", re.I)


def skip_reason(text):
    """表格没有类型标签，沿用试用版保守策略，单个英文词也跳过。"""
    value = text.strip()
    if not value:
        return "空白"
    if value.startswith(("=", "+", "-", "@")) or any(
        unicodedata.category(c) == "Sc" or c in "%％‰" for c in value
    ):
        return "金额或公式"
    if any(c.isdigit() for c in value):
        return "含数字"
    if (_IDENTIFIER.search(value) or re.search(r"[A-Za-z]+[-_/][A-Za-z]+", value)
            or re.fullmatch(r"[A-Za-z]+[.!]?", value) or value.isascii() and value.isupper()):
        return "疑似编号"
    return "" if any(c.isalpha() for c in value) else "非文字"


_MONTHS = "January February March April May June July August September October November December".split()
_MONTH = "(?i:" + "|".join(_MONTHS) + ")"
_DATE = (
    r"\d{4}年\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    rf"|{_MONTH}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{_MONTH}\s+\d{{4}}"
)
_ID_PREFIX = re.compile(rf"(?:{_IDENTIFIER.pattern})[\s.:#]*$", re.I)
# 仅在匹配时用 ¤ 代表任意货币符号，比对时仍取原币种。
_FIELDS = re.compile(
    rf"(?P<date>{_DATE})"
    r"|[A-Za-z\d]+(?:[-_/.][A-Za-z\d]+|(?<=\d)(?:,\d{3}(?!\d)|:\d+))*"
    r"|\((?=\s*¤?\s*\d+(?:[,.]\d+)*\s*[¤%‰]?\s*\))"
    r"|[+±¤-](?=[+±¤-]?\d)|(?<=\d)[%‰¤]"
)


def _date(value):
    numbers = [int(n) for n in re.findall(r"\d+", value)]
    if month := re.search(_MONTH, value):
        day, year = numbers
        return year, _MONTHS.index(month[0].title()) + 1, day
    return tuple(numbers)


def _fields(text):
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    masked = "".join("¤" if unicodedata.category(c) == "Sc" else c for c in text)
    fields = []
    for match in _FIELDS.finditer(masked):
        word = text[match.start():match.end()]
        if match["date"]:
            fields.append(_date(word))
        elif unit := re.fullmatch(r"(\d+)(?:-[a-z]+|x)", word):
            fields.append(unit[1])
        elif any(c.isdecimal() for c in word) or not word[0].isalpha():
            fields.append(word)
        elif word.isupper() and _ID_PREFIX.search(text, 0, match.start()):
            fields.append(word)
    return fields


def integrity_warning(source, result):
    if _fields(source) != _fields(result):
        return "金额、符号、日期或编号与原文不一致，请逐项核对，已禁止复制。"
    return ""
