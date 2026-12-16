"""文档编辑与复制共用同一份不可变页面，按阅读顺序寻址。"""

from dataclasses import replace
from difflib import SequenceMatcher
import re

from . import export
from .layout import ColumnGroup, TableBlock, TextBlock


def with_blocks(page, blocks):
    leaves = iter(blocks)
    groups = []
    for block in page.blocks:
        if isinstance(block, ColumnGroup):
            columns = tuple(replace(c, blocks=tuple(next(leaves) for _ in c.blocks)) for c in block.columns)
            groups.append(replace(block, columns=columns))
        else:
            groups.append(next(leaves))
    return replace(page, blocks=tuple(groups))


def carry_edits(page, previous):
    """改框后只按完整来源迁移。段落被拆、并或入表时交给用户选。"""
    edits = {b.lines: b for b in previous.reading_order() if isinstance(b, TextBlock) and b.edited}
    leaves = []
    for block in page.reading_order():
        if isinstance(block, TextBlock) and block.lines in edits:
            block = block.with_text(edits.pop(block.lines).text)
        leaves.append(block)
    return None if edits else with_blocks(page, leaves)


def same_structure(before, after):
    # 单元格内容或网格变化只重绘内嵌表，保留段落的原生撤销栈。
    def shape(page):
        return with_blocks(page, (replace(b, document=None) if isinstance(b, TableBlock) else b
                                  for b in page.reading_order())).blocks

    return shape(before) == shape(after)


def import_draft(page, document):
    """旧全文只有字符串。仅接收能唯一定位到非表格原文的改动。"""
    original = document.recognized_text()
    leaves = list(page.reading_order())
    anchors = []
    for i, block in enumerate(leaves):
        if isinstance(block, TextBlock) and original.count(block.text) == 1:
            start = original.index(block.text)
            anchors.append((start, start + len(block.text), i))
    for kind, a, b, x, y in reversed(SequenceMatcher(None, original, document.draft, autojunk=False).get_opcodes()):
        if kind == "equal":
            continue
        matches = [(start, i) for start, end, i in anchors if start <= a <= b <= end]
        if len(matches) != 1:
            return None
        start, i = matches[0]
        block = leaves[i]
        text = block.text[:a-start] + document.draft[x:y] + block.text[b-start:]
        leaves[i] = block.with_text(text)
    return with_blocks(page, leaves)


def escape_text(text):
    text = re.sub(r"([\\|`*_{}\[\]<>#~!&])", r"\\\1", text)
    return re.sub(r"(?m)^(\s*)([-+]|\d+[.)])(?=\s|$)",
                  lambda m: m[1] + m[2][:-1] + "\\" + m[2][-1], text)


def has_header(document):
    rows = document.rows
    labels = [s.strip().casefold() for s in rows[0]]
    if len(rows) < 2 or len(set(labels)) != len(labels) or not all(
            any(c.isalpha() for c in s) and not any(c.isdigit() for c in s) for s in labels):
        return False
    # 首行不像下方数据才视作表头。纯文本列只有明确的字段名才采用管道表。
    fields = {"name", "item", "description", "quantity", "qty", "price", "date", "amount",
              "姓名", "名称", "项目", "品名", "数量", "日期", "金额", "单价", "备注", "地址", "单位"}
    return (sum(s in fields for s in labels) >= 2 or
            any(all(re.fullmatch(r"[\d.,%+\-/: ]+", s.strip()) for s in column)
                for column in zip(*rows[1:])))


def _table(document, source):
    rows = document.rows
    if document.grid.merges or any("\n" in s or "\r" in s for row in rows for s in row) or not has_header(source):
        return export.to_html(document)
    lines = ["| " + " | ".join(map(escape_text, row)) + " |" for row in rows]
    lines.insert(1, "| " + " | ".join(["---"] * len(rows[0])) + " |")
    return "\n".join(lines)


def page_text(page, *, markdown=False, source=None):
    parts = []
    for block, original in zip(page.reading_order(), (source or page).reading_order()):
        if isinstance(block, TableBlock):
            parts.append(_table(block.document, original.document) if markdown
                         else export.to_tsv(block.document).removesuffix("\r\n"))
        elif markdown:
            prefix = "# " if block.role == "heading" else ""
            parts.append(prefix + escape_text(block.text).replace("\n", "  \n"))
        else:
            parts.append(block.text)
    return "\n\n".join(parts)
