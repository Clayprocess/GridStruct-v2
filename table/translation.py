"""选区文字的只读快照；没有语义类型时宁可跳过混合格，不让模型处理数值。"""

from dataclasses import dataclass
import re
import unicodedata


_IDENTIFIER = re.compile(r"编号|编码|账号|序号|单号|合同号|代码|\b(?:id|no\.?|ref\.?|sku|iban|bic)\b", re.IGNORECASE)
_LATIN_WORD = re.compile(r"[A-Za-z]+[.!]?\Z")
_CODE = re.compile(r"\b[A-Za-z]+[-_/][A-Za-z]+\b")


@dataclass(frozen=True)
class SelectionText:
    text: str
    included: int
    skipped: int
    reasons: tuple[str, ...]

    @property
    def description(self):
        label = f"表格选区 · {self.included} 个文字格"
        if self.skipped:
            label += f" · 跳过 {self.skipped} 格（{'、'.join(self.reasons)}）"
        return label


def skip_reason(text):
    """保守规则，不宣称能识别无类型标签的全部纯字母编号或自然语言日期。"""
    stripped = text.strip()
    if not stripped:
        return "空白"
    if any(char.isnumeric() for char in text):
        return "含数字"
    if (any(unicodedata.category(char) == 'Sc' for char in text)
            or any(char in text for char in '%％‰')
            or stripped.startswith(('=', '+', '-', '@'))):
        return "金额或公式"
    if (_IDENTIFIER.search(stripped) or _CODE.search(stripped)
            or _LATIN_WORD.fullmatch(stripped)
            or (stripped.isascii() and stripped.isupper())):
        return "疑似编号"
    if not any(char.isalpha() for char in stripped):
        return "非文字"
    return ""


def collect_selection(document, selected_cells):
    # 调用方已有合并锚点，仍在这里归一化，避免未来其他选区入口重复发送合并格。
    anchors = sorted({document.grid.anchor(row, column) for row, column in selected_cells})
    texts, reasons = [], []
    for row, column in anchors:
        text = document.cell(row, column).text
        reason = skip_reason(text)
        if reason:
            reasons.append(reason)
        else:
            texts.append(text)
    return SelectionText("\n\n".join(texts), len(texts), len(reasons), tuple(dict.fromkeys(reasons)))
