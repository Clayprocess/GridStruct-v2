"""文档输出和跨页续表共用的首行表头判断。"""

import re

HEADER_FIELDS = {
    "name", "item", "description", "quantity", "qty", "price", "date", "amount",
    "姓名", "名称", "项目", "品名", "数量", "日期", "金额", "单价", "备注", "地址", "单位",
}

COLUMN_FIELDS = HEADER_FIELDS | {"部门", "负责人", "期初", "期末", "余额", "编号", "科目", "本期", "上期"}
PERIOD = re.compile(
    r"Q[1-4]|FY(?:19|20|21)?[0-9]{2}|"
    r"(?:19|20|21)[0-9]{2}(?:年度?|[-/.](?:0?[1-9]|1[0-2])|[- ]?Q[1-4])?", re.I
)


def amount_header(row):
    """四位数也可能是明细金额，只有字段名能佐证时才把年份当列名。"""
    names = {value.strip().casefold() for value in row if value.strip()}
    fields = names & COLUMN_FIELDS
    if any(not PERIOD.fullmatch(name) and (any(c.isdigit() for c in name) or not any(c.isalpha() for c in name))
           for name in names):
        return False
    if any(re.fullmatch(r"(?:(?:借方|贷方|本期|上期)?金额|余额|单价|数量|发生额|amount|price|qty)(?:[（(].+[）)])?", name)
           for name in names):
        return True
    return len(fields) >= 2 or bool(fields and any(PERIOD.fullmatch(name) for name in names))


def numeric_evidence(text):
    return bool(re.fullmatch(r"(?=.*[0-9])[0-9.,%+\-/: ]+", text.strip()))


def has_numeric_column(document):
    """首行以下有整列数值。列名重复不影响判断，但映射列时必须另查歧义。"""
    # 单独的 "-"、"--" 或其他标点只是占位符，不能据此把上一行判成表头。
    return len(document.cells) > 1 and len(document.cells) - 1 in document.numeric_counts


def has_header(document):
    labels = [cell.text.strip().casefold() for cell in document.cells[0]]
    if len(document.cells) < 2 or len(set(labels)) != len(labels) or not all(
            any(c.isalpha() for c in s) and not any(c.isdigit() for c in s) for s in labels):
        return False
    # 首行不像下方数据才视作表头。纯文本列只有明确的字段名才采用管道表。
    return sum(s in HEADER_FIELDS for s in labels) >= 2 or has_numeric_column(document)
