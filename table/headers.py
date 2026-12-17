"""文档输出和跨页续表共用的首行表头判断。"""

import re

HEADER_FIELDS = {
    "name", "item", "description", "quantity", "qty", "price", "date", "amount",
    "姓名", "名称", "项目", "品名", "数量", "日期", "金额", "单价", "备注", "地址", "单位",
}


def has_numeric_column(document):
    """首行以下有整列数值。列名重复不影响判断，但映射列时必须另查歧义。"""
    # 单独的 "-"、"--" 或其他标点只是占位符，不能据此把上一行判成表头。
    return any(all(re.fullmatch(r"(?=.*[0-9])[0-9.,%+\-/: ]+", cell.text.strip()) for cell in column)
               for column in zip(*document.cells[1:]))


def has_header(document):
    labels = [cell.text.strip().casefold() for cell in document.cells[0]]
    if len(document.cells) < 2 or len(set(labels)) != len(labels) or not all(
            any(c.isalpha() for c in s) and not any(c.isdigit() for c in s) for s in labels):
        return False
    # 首行不像下方数据才视作表头。纯文本列只有明确的字段名才采用管道表。
    return sum(s in HEADER_FIELDS for s in labels) >= 2 or has_numeric_column(document)
