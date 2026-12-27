"""只读快照规则。数字一致不代表否定、术语和语义正确。"""

from calendar import monthrange
from dataclasses import dataclass
import re
import unicodedata

from .package import TranslationError


def detect_direction(text):
    if re.search(r"[\u3400-\u9fff]", text):
        return "zh", "en"
    if re.search("[A-Za-z]", text):
        return "en", "zh"
    raise TranslationError("无法自动识别语言，请在上方手动选择翻译方向。")


_IDENTIFIER = re.compile(r"编号|编码|账号|序号|单号|合同号|代码|\bno(?=[.:#])|\b(?:id|ref|sku|iban|bic)\b", re.I)
_CN_DATE = re.compile(r"[〇零一二三四五六七八九]{4}年[一二三四五六七八九十]{1,2}月[一二三四五六七八九十]{1,3}日")
_CN_AMOUNT = re.compile(
    r"(?:人民币(?:[(（]大写[)）])?)?[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+[元圆角分整][零壹贰叁肆伍陆柒捌玖角分整正]*"
)
_CODE = re.compile(r"[A-Z0-9]+(?:[-_/.][A-Z0-9]+)*")
_JOINED_CODE = re.compile(r"[A-Z]{1,3}(?:[-_/][A-Z]{1,3})+")


def skip_reason(text):
    """表格保留原值和整格强码，不以大小写、词数或局部连接符推断编号。"""
    value = unicodedata.normalize("NFKC", text).strip()
    if not value:
        return "空白"
    compact = re.sub(r"[ \t]+", "", value)
    if _CN_DATE.fullmatch(compact):
        return "日期"
    if _CN_AMOUNT.fullmatch(compact) or value.startswith(("=", "+", "-", "@")) or any(
        unicodedata.category(c) == "Sc" or c in "%％‰" for c in value
    ):
        return "金额或公式"
    if any(c.isdigit() for c in value):
        if _PERIOD_RANGE.fullmatch(compact) or re.fullmatch(_DATE, value):
            return "日期"
        if _AMOUNT.fullmatch(compact):
            return "金额或数字"
        if _CODE.fullmatch(value):
            return "疑似编号"
        # 表格可能把标签与数值识别到同一格，不能让模型改写其中的数字。
        return "含数字"
    if _JOINED_CODE.fullmatch(value):
        return "疑似编号"
    if identifier := _IDENTIFIER.search(value):
        # 表头本身不含编号；无数字的编码也要保护，如「编号：ABC」。
        suffix = value[identifier.end():].strip()
        if not suffix.strip(" .:#"):
            return None
        if _CODE.fullmatch(suffix) or re.fullmatch(r"[.:#]\s*[A-Za-z]+(?:[-_/.][A-Za-z]+)*", suffix):
            return "疑似编号"
    if re.fullmatch(r"[A-Za-z]|[A-Z]{2,3}", value):
        return "疑似编号"
    return "" if any(c.isalpha() for c in value) else "非文字"


_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_NUMBERS = {name[:3].lower(): i for i, name in enumerate(_MONTHS, 1)}
_MONTH = rf"(?ai:{'|'.join(_MONTHS)}|(?:{'|'.join(_MONTH_NUMBERS)}|sept)\.?)"
_YEAR = r"(?:19|20)\d{2}"
_MONTH_NUMBER = r"(?:0?[1-9]|1[0-2])"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_EN_DAY = rf"{_DAY}(?i:st|nd|rd|th)?"
_DATE = (
    r"(?<![A-Za-z\d_/.-])(?:"
    rf"{_YEAR}年{_MONTH_NUMBER}月{_DAY}日"
    rf"|(?:{_YEAR}(?P<sep>[-/]){_MONTH_NUMBER}(?P=sep){_DAY}"
    rf"|{_MONTH}\s+{_EN_DAY},?\s+{_YEAR}|{_EN_DAY}\s+{_MONTH}\s+{_YEAR})"
    r"(?![A-Za-z\d_/.-]))"
)
_CURRENCY = r"(?:CNY|RMB|CNH|USD|EUR|GBP|HKD|TWD|JPY|KRW|SGD|AUD|CAD|CHF|INR|NZD)"
_AMOUNT = re.compile(
    rf"(?P<bracket>\()?[+−-]?(?:{_CURRENCY}|人民币)?[¥$€£]?[+−-]?\d[\d,]*(?:\.\d+)?"
    rf"(?:{_CURRENCY}|[万亿美港日欧]?元|英镑)?(?(bracket)\))"
)
_PERIOD = r"\d{4}年(?:\d{1,2}月(?:\d{1,2}日)?|第?[1-4]季度)?|\d{4}Q[1-4]|Q[1-4]\d{4}"
_PERIOD_RANGE = re.compile(rf"(?:{_PERIOD})(?:[-–—~至](?:{_PERIOD}))?")


def is_value_block(text):
    """正文只保护整个字段。含数字的句子和单词标题仍需要翻译。"""
    value = unicodedata.normalize("NFKC", text).strip()
    if not any(c.isalpha() for c in value):
        return True
    compact = re.sub(r"[ \t]+", "", value)
    if (re.fullmatch(_DATE, value) or _CN_DATE.fullmatch(compact) or _PERIOD_RANGE.fullmatch(compact)
            or _CN_AMOUNT.fullmatch(compact) or _AMOUNT.fullmatch(compact)
            or re.fullmatch(_CURRENCY, value)):
        return True
    # 编号保留空格和大小写差异，避免把 Year 2、3-year 和普通大写标题当成代码。
    if any(c.isdigit() for c in value):
        return bool(_CODE.fullmatch(value) or re.fullmatch(r"[A-Za-z]{1,3}[-_/]?\d+(?:[-/.]\d+)*", value))
    return bool(_JOINED_CODE.fullmatch(value))


_ID_PREFIX = re.compile(rf"(?:{_IDENTIFIER.pattern}|(?:编号|编码|单号)为|\b(?:number|reference)\b)[\s.:#]*$", re.I)
# 仅在匹配时用 ¤ 代表任意货币符号，比对时仍取原币种。
_FIELDS = re.compile(
    rf"(?P<date>{_DATE})"
    r"|[A-Za-z\d]+(?:[-_/.][A-Za-z\d]+|(?<=\d)(?:,\d{3}(?!\d)|:\d+))*"
    r"|\((?=[ \t]*¤?[ \t]*\d+(?:[,.]\d+)*[ \t]*[¤%‰]?[ \t]*\))"
    r"|(?P<separator>(?<=[A-Za-z\d])[ \t]+-[ \t]+(?=\d))"
    r"|[+±¤-](?=[ \t]*(?:[+±¤-][ \t]*)?\d)"
    r"|(?<=\d)(?:[%‰]|[ \t]*¤)"
)


def _date(value):
    numbers = [int(n) for n in re.findall(r"\d+", value)]
    if month := re.search(_MONTH, value):
        day, year = numbers
        month_number = _MONTH_NUMBERS[month[0][:3].lower()]
    else:
        year, month_number, day = numbers
    # 不存在的公历日期可能是编号，保留原有分隔符和前导零。
    if day > monthrange(year, month_number)[1]:
        return value
    return year, month_number, day


def _fields(text):
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    masked = "".join("¤" if unicodedata.category(c) == "Sc" else c for c in text)
    fields = []
    for match in _FIELDS.finditer(masked):
        if match["separator"]:
            # 10 - 20、A - 10 两侧都有空白；100 -50 的负号属于第二个数。
            continue
        word = text[match.start():match.end()].lstrip(" \t")
        if match["date"]:
            fields.append(_date(word))
        elif unit := re.fullmatch(r"(\d+)(?:-[A-Z]?[a-z]+|[xX])", word):
            fields.append(word if _ID_PREFIX.search(text, 0, match.start()) else unit[1])
        elif any(c.isdecimal() for c in word) or not word[0].isalpha():
            fields.append(word)
        elif word.isupper() and _ID_PREFIX.search(text, 0, match.start()):
            fields.append(word)
    return fields


def integrity_warning(source, result):
    if _fields(source) != _fields(result):
        return "译文中的数字、金额符号、日期或编号可能与原文不同，建议核对。"
    return ""


@dataclass(frozen=True)
class TranslationResult:
    text: str
    warning: str = ""


def check_result(source: str, text: str) -> TranslationResult:
    return TranslationResult(text, integrity_warning(source, text))
