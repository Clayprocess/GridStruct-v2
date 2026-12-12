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
    if any(c.isnumeric() for c in value):
        return "含数字"
    if (_IDENTIFIER.search(value) or re.search(r"[A-Za-z]+[-_/][A-Za-z]+", value)
            or re.fullmatch(r"[A-Za-z]+[.!]?", value) or value.isascii() and value.isupper()):
        return "疑似编号"
    return "" if any(c.isalpha() for c in value) else "非文字"


# 连写编号保留整个串；标点只在数字之间比较，避免把句末逗号当金额分隔符。
_FIELDS = re.compile(
    r"\d+年\d+月(?:\d+日)?|\d+月\d+日"
    r"|[A-Za-z\d]+(?:[-_/.][A-Za-z\d]+|(?<=\d)[,:]\d+)*"
    r"|[^\w\s]"
)


def _fields(text):
    fields = []
    for word in _FIELDS.findall(text):
        if any(c.isdecimal() for c in word):
            fields.append(word)
        elif len(word) == 1 and (unicodedata.category(word) == "Sc" or word in "+＋−－﹣%％‰±#№-()（）"):
            fields.append(word)
        # 保守保留全大写缩写及纯字母编号，排除编号标签本身。
        elif len(word) > 1 and word.isupper() and not _IDENTIFIER.fullmatch(word):
            fields.append(word)
    return fields


def integrity_warning(source, result):
    if _fields(source) != _fields(result):
        return "金额、符号、日期或编号与原文不一致，请逐项核对，已禁止复制。"
    return ""
