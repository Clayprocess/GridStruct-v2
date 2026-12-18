"""从完整列判断用途，再为每格生成 Excel 值和格式。"""

from decimal import Decimal
import re

from .amounts import excel_value

_TEXT_HEADER = re.compile(
    r"科目(?:代码|编号|编码|号|$)|代码|编码|编号|序号|单号|单据号|发票号|票号|凭证号|流水号|账号|帐号|账户号|卡号|税号|识别号|"
    r"身份证|证件|手机|电话|号码|日期|期间|年份|年度|年月|月份|时间|^年$|^月$|^账户$|^流水$|"
    r"\b(?:id|code|date|year|period|phone|account|invoice|number|no)\b", re.I)
_NUMBER_HEADER = re.compile(
    r"金额|余额|借方|贷方|发生额|数量|单价|税额|小计|合计|总计|比例|比率|税率|占比|"
    r"\b(?:amount|balance|debit|credit|quantity|qty|price|total|rate|percent)\b", re.I)
_PERIOD = re.compile(r"(?:19|20|21)[0-9]{2}(?:[.]?(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])?)?")
_IDENTIFIER = re.compile(r"0[0-9]+|[0-9]{12,}|1[3-9][0-9]{9}|[A-Za-z]+-?[0-9]+|[0-9]+[-/][0-9/-]+")
_SIGNED_REFERENCE = re.compile(r"[+-]\s*(?:RMB|CNY|USD|HKD|EUR)[0-9]", re.I)


def _column_type(column):
    samples = [cell.text.strip() for cell in column if cell.text.strip()]
    if not samples:
        return "auto"
    header = re.sub(r"(?<=[一-龥])\s+(?=[一-龥])", "", samples[0])
    if _TEXT_HEADER.search(header):
        return "text"
    if _NUMBER_HEADER.search(header):
        return "number"
    # 无明确列名时，只在同列还有相似编号的情况下扩大保护范围。
    digits = [s for s in samples if s.isascii() and s.isdigit()]
    tagged = [s for s in samples if any(c.isdigit() for c in s)]
    if digits and any(_IDENTIFIER.fullmatch(s) for s in tagged) and all(
            s.isdigit() or _IDENTIFIER.fullmatch(s) for s in tagged):
        return "text"
    # 只有层级相符的四位、六位组合才提示科目编码，避免泛化到普通金额。
    if tagged == digits and {len(s) for s in digits} == {4, 6} and all(s[0] in "123456" for s in digits):
        return "text"
    return "auto"


def column_types(document):
    return tuple(_column_type(column) for column in zip(*document.cells))


def output_type(cell, column_type):
    if cell.export_type != "auto":
        return cell.export_type
    text = cell.text.strip()
    if column_type == "auto" and (_PERIOD.fullmatch(text) or _IDENTIFIER.fullmatch(text)):
        return "text"
    return column_type


def excel_cell(cell, column_type):
    """即使主动选择数值，也不猜测分隔符、丢前导零或越过 Excel 精度上限。"""
    mode = output_type(cell, column_type)
    text = cell.text.strip()
    if mode == "text" or _SIGNED_REFERENCE.match(text):
        return cell.text, "@"
    if (text[:1], text[-1:]) in (("(", ")"), ("（", "）")) and text[1:-1].rstrip().endswith(("%", "％")):
        text = "(" + text[1:-1].rstrip()[:-1] + ")%"
    percent = text.endswith(("%", "％"))
    raw = text[:-1].rstrip() if percent else text
    if percent and re.search(r"[A-Za-z¥￥$€£]", raw):
        return cell.text, "@"
    number = excel_value(raw, allow_long=mode == "number")
    if number is None or sum(c.isdigit() for c in number) > 15:
        return cell.text, "@"
    decimals = len(number.partition(".")[2])
    pattern = "#,##0" if re.search(r"[0-9][,\s]+[0-9]", raw) else "0"
    if decimals:
        pattern += "." + "0" * decimals
    if percent:
        return Decimal(number).scaleb(-2), pattern + "%"
    if currency := re.search(r"[¥￥$€£]|RMB|CNY|USD|HKD|EUR", raw, re.I):
        pattern = f'"{currency[0]}"{pattern}'
    return Decimal(number), pattern
