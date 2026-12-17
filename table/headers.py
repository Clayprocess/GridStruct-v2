"""文档输出和跨页续表共用的首行表头判断。"""

import re


def has_header(document):
    labels = [cell.text.strip().casefold() for cell in document.cells[0]]
    if len(document.cells) < 2 or len(set(labels)) != len(labels) or not all(
            any(c.isalpha() for c in s) and not any(c.isdigit() for c in s) for s in labels):
        return False
    # 首行不像下方数据才视作表头。纯文本列只有明确的字段名才采用管道表。
    fields = {"name", "item", "description", "quantity", "qty", "price", "date", "amount",
              "姓名", "名称", "项目", "品名", "数量", "日期", "金额", "单价", "备注", "地址", "单位"}
    return (sum(s in fields for s in labels) >= 2 or
            any(all(re.fullmatch(r"[\d.,%+\-/: ]+", cell.text.strip()) for cell in column)
                for column in zip(*document.cells[1:])))
