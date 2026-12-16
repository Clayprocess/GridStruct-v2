"""用 licenses/ECDICT.txt 指定的原始数据离线生成：python -m dictionary.build ecdict.csv"""

import csv
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import zlib

from . import _BLOCKS, _PATH, _WORD, _bucket

_SOURCE = "d1ecbdf9ee2b920afb6f430ca6b6bb9f559588cf0dff86e04bd255f9390843cc"
# 语料频次对连字符和较新的办公术语覆盖不足。
_EXTRA = set("""
accounting banking billing bookkeeping building earnings funding goods meeting
marketing manufacturing management reporting savings securities shipping trading training
accrual amortization amortisation cashflow compliance counterparty creditor debit depreciation
dividend escrow fifo gaap goodwill impairment indemnity inventory ledger
liquidity materiality payable payroll prepayment provision receivable reconciliation withholding
email pdf spreadsheet workflow e-mail e-commerce cash-flow cost-effective due-date follow-up
full-time high-quality long-term non-profit part-time short-term state-of-the-art tax-free
well-being well-known write-off year-end year-on-year up-to-date self-employed decision-making
co-worker co-operate co-founder non-current post-tax pre-tax break-even one-time
""".split())
# 原词库的部分词条只收了普通义或其他学科的缩写，补入日常办公与审计语境。
_OFFICE = {
    "a": "art. 一，一个",
    "account": r"n. 账户，账目，说明，报告\nv. 解释，说明，占（一定比例）",
    "accounting": "n. 会计，会计核算，会计学",
    "amortization": "n. 摊销，分期偿还",
    "audit": r"n. 审计，核查\nv. 审计，查账，旁听",
    "balance": r"n. 余额，差额，平衡\nv. 结算，使收支平衡，权衡",
    "cash-flow": "n. 现金流，现金流量",
    "cashflow": "n. 现金流，现金流量",
    "compliance": "n. 合规，遵从",
    "confirmation": "n. 确认，证实，函证",
    "credit": r"n. 贷方，信用，贷款，学分\nv. 记入贷方，归功于",
    "ebit": "abbr. 息税前利润",
    "ebitda": "abbr. 息税折旧摊销前利润",
    "email": r"n. 电子邮件\nv. 发送电子邮件",
    "entry": "n. 记录，条目，会计分录，入口",
    "financials": "n. 财务报表，财务数据",
    "gdp": "abbr. 国内生产总值",
    "ifrs": "abbr. 国际财务报告准则",
    "ledger": "n. 分类账，账簿",
    "loss": "n. 亏损，损失，丧失",
    "payable": r"adj. 应付的，到期应付的\nn. 应付款项",
    "receivable": r"adj. 应收的，可接受的\nn. 应收款项",
    "reconciliation": "n. 对账，核对，调节，和解",
    "statement": "n. 报表，对账单，声明，陈述",
}
_FORMS = {"s": "复数", "p": "过去式", "d": "过去分词", "i": "现在分词",
          "3": "第三人称单数", "r": "比较级", "t": "最高级"}
_PHONETIC = str.maketrans("ә'ː:є^", "əˈːːeg")


def _senses(text):
    result = []
    for line in text.split(r"\n"):
        line = line.strip()
        tag, _, meaning = line.partition(" ")
        if not re.fullmatch(r"[a-z]{1,6}\.|\[经\]", tag):
            continue
        if re.search("[\u4e00-\u9fff]", meaning):
            label = {"a.": "adj.", "[经]": "经贸"}.get(tag, tag)
            meaning = meaning.replace(", ", "，").replace("; ", "；")
            if label != "经贸" or not any(value == meaning for _, value in result):
                result.append([label, meaning])
    if not result:
        line = text.split(r"\n")[0].strip()
        if re.search("[\u4e00-\u9fff]", line):
            result.append(["", line])
    return result


def _entries(source):
    entries, aliases, displayed = {}, {}, {}
    for row in csv.DictReader(source):
        word = row["word"].lower()
        if not _WORD.fullmatch(word):
            continue
        exchange = dict(pair.split(":", 1) for pair in row["exchange"].split("/") if ":" in pair)
        base = exchange.get("0", word).lower()
        if base != word and word not in _EXTRA:
            aliases[word] = base
            continue
        frequent = any(0 < int(row[field]) <= 35000 for field in ("bnc", "frq"))
        if not (frequent or row["collins"] or row["tag"] or word in _EXTRA or word in _OFFICE
                or "[经]" in row["translation"]):
            continue
        senses = _senses(_OFFICE.get(word, row["translation"]))
        if not senses:
            continue
        if word == "email":
            exchange = {"s": "emails", "p": "emailed", "d": "emailed", "i": "emailing"}
        forms = {}
        for kind, label in _FORMS.items():
            form = exchange.get(kind, "").lower()
            if not _WORD.fullmatch(form) or (form == word and kind not in ("p", "d")):
                continue
            if form != word:
                displayed.setdefault(form, word)
            # 同形的过去式和分词只展示一次，复数与三单相同时优先显示复数。
            if kind == "3" and form in forms:
                continue
            forms.setdefault(form, []).append(label)
        sound = row["phonetic"].split(";")[0].translate(_PHONETIC)
        sound = "" if "\\" in sound else re.sub(r"^[.,]", "ˌ", sound)
        entries[word] = [sound, senses, ["、".join(labels) + " " + form
                                         for form, labels in forms.items()]]
    for word, text in _OFFICE.items():
        entries.setdefault(word, ["", _senses(text), []])
    aliases.update(am="be", are="be", traveling="travel")
    for word in ("am", "are", "traveling"):
        entries.pop(word, None)
    print(f"{len(entries)} 个词头")
    # 原始反查可能指向未收录的词头（如 factored → factore），只补缺失项。
    for form, word in displayed.items():
        if aliases.get(form) not in entries:
            aliases[form] = word
    entries.update({word: base for word, base in aliases.items()
                    if word not in entries and base in entries})
    return entries


def build(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != _SOURCE:
        raise ValueError("请使用 licenses/ECDICT.txt 指定的原始 CSV")
    with path.open(encoding="utf-8", newline="") as source:
        entries = _entries(source)
    buckets = [{} for _ in range(_BLOCKS)]
    for word, entry in entries.items():
        buckets[_bucket(word)][word] = entry
    offsets = [4 * (_BLOCKS + 1)]
    data = bytearray()
    for bucket in buckets:
        raw = json.dumps(bucket, ensure_ascii=False, separators=(",", ":")).encode()
        data.extend(zlib.compress(raw, 9))
        offsets.append(offsets[0] + len(data))
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    _PATH.write_bytes(struct.pack(f"<{len(offsets)}I", *offsets) + data)
    print(f"含词形 {len(entries)} 条，{_PATH.stat().st_size} 字节")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
