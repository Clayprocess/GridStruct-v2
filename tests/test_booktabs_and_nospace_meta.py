"""v0.4.0 封版前外科修复回归：无空格 OCR 元数据防穿透（#214）与三线表（Booktabs）完整提取。"""

import os
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen

from ocr import OCRResult
from table import TableDialog, analysis, export, grid
from table.continuation import (
    AmountMeta,
    PageContext,
    assess,
    extract_amount_meta,
    should_auto_join,
)
from table.grid import BORDERLESS, STRUCTURE, Candidate, Suggestion
from table.model import GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage
from table.review import build_document
from table.validation import Kind


def _cjk_font(request, size=13):
    if sys.platform == "win32":
        for name in ("arial.ttf", "msyh.ttc"):
            font_id = QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / name))
            request.addfinalizer(lambda fid=font_id: QFontDatabase.removeApplicationFont(fid))
        return QFont("Microsoft YaHei", size)
    if sys.platform == "darwin":
        return QFont("PingFang SC", size)
    return QFont("Sans Serif", size)


def _doc(*rows):
    spec = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(spec, tuple(tuple(TableCell(v, v) for v in row) for row in rows))


def _tok(text, left, top, right=None, bottom=None, score=1.0):
    return Token(
        text,
        score,
        Rect(left, top, left + 260 if right is None else right, top + 20 if bottom is None else bottom),
    )


def _apply(dialog, page, rows, *, meta_lines=(), meta_boxes=()):
    rect = QRect(40, 220, 400, 40 * len(rows))
    cols = len(rows[0])
    col_w = rect.width() // cols
    spec = GridSpec(
        tuple(range(0, 40 * len(rows) + 1, 40)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    table_tokens = tuple(
        Token(value, 1.0, Rect(c * col_w + 5, r * 40 + 5, (c + 1) * col_w - 5, r * 40 + 25))
        for r, row in enumerate(rows) for c, value in enumerate(row) if value
    )
    page_tokens = tuple(
        Token(value, 1.0, Rect(rect.x() + c * col_w + 5, rect.y() + r * 40 + 5,
                               rect.x() + (c + 1) * col_w - 5, rect.y() + r * 40 + 25))
        for r, row in enumerate(rows) for c, value in enumerate(row) if value
    )
    extra = tuple(
        _tok(line, rect.x(), rect.y() - 32 - 24 * i, rect.x() + 360, rect.y() - 12 - 24 * i)
        for i, line in enumerate(meta_lines)
    )
    # 同一行多个独立 OCR 框，模拟真实识别把「币种/单位/预算单位」拆成三框。
    extra += tuple(
        _tok(text, rect.x() + 130 * i, rect.y() - 32, rect.x() + 130 * i + 120, rect.y() - 12)
        for i, text in enumerate(meta_boxes)
    )
    dialog.apply_analysis(
        extra + page_tokens,
        [analysis.TableResult(rect, table_tokens, Suggestion(Candidate(spec, STRUCTURE, 1), (), ""))],
        page=page,
        page_height=1000,
    )


def _dialog(page_count=2):
    image = QImage(500, 1000, QImage.Format_RGB32)
    image.fill(0)
    return TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(page_count)],
                       initial_mode="table")


# ---- 1. 无空格 OCR 元数据解析与 #214 红线回归 ----

@pytest.mark.parametrize("line, expected", [
    ("币种：人民币单位：元", AmountMeta("CNY", "元")),
    ("币种：人民币单位：万元", AmountMeta("CNY", "万元")),
    ("币种：美元单位：元", AmountMeta("USD", "元")),
    ("币种：美元金额单位：元", AmountMeta("USD", "元")),
    ("币种：人民币金额单位：万元", AmountMeta("CNY", "万元")),
    ("币种：人民币，单位：万元", AmountMeta("CNY", "万元")),
    ("币种：人民币单位：某公司", AmountMeta("CNY", "")),
    ("币种：人民币编制单位：星辰制造有限公司", AmountMeta("CNY", "")),
    ("编制单位：星辰制造有限公司", AmountMeta("", "")),
    ("其他单位：元", AmountMeta("", "")),
    ("单位：人民币元日期：2026-12-31", AmountMeta("CNY", "元")),
    ("日期：2026-12-31单位：万元", AmountMeta("", "万元")),
    ("单位：人民币万元制表：示例", AmountMeta("CNY", "万元")),
    ("币种：CNY单位：万元", AmountMeta("CNY", "万元")),
    ("币种：人民币 单位：元 预算单位：星辰制造有限公司", AmountMeta("CNY", "元")),
    ("币种：人民币 单位：元 对方单位：甲公司", AmountMeta("CNY", "元")),
    ("币种：人民币 单位：元 往来单位：乙公司", AmountMeta("CNY", "元")),
    ("币种：人民币单位：元预算单位：星辰制造有限公司", AmountMeta("CNY", "元")),
    ("币种：人民币单位：元对方单位：甲公司", AmountMeta("CNY", "元")),
    ("币种：人民币单位：元往来单位：乙公司", AmountMeta("CNY", "元")),
    ("日期：2026-12-31 原币种：美元 币种：人民币 单位：元", AmountMeta("CNY", "元")),
    ("日期：2026-12-31原币种：美元币种：人民币单位：元", AmountMeta("CNY", "元")),
    ("原币种：美元", AmountMeta("", "")),
    ("预算单位：元", AmountMeta("", "")),
    ("对方单位：元", AmountMeta("", "")),
    ("往来单位：元", AmountMeta("", "")),
    ("单位：元第1页", AmountMeta("", "元")),
    ("单位：万元第 2 页", AmountMeta("", "万元")),
    ("单位：元制表人：张三", AmountMeta("", "元")),
    ("单位：万元制表人：李四", AmountMeta("", "万元")),
    # 公司名后紧接显式键：无论前面是不是数字或已知金额值都须切出新子句，且按最长键匹配不拆碎复合键。
    ("单位：星辰制造有限公司币种：人民币", AmountMeta("CNY", "")),
    ("单位：星辰制造有限公司币种：美元", AmountMeta("USD", "")),
    ("单位：星辰制造有限公司货币：港币", AmountMeta("HKD", "")),
    ("币种：人民币编制单位：星辰制造有限公司金额单位：元", AmountMeta("CNY", "元")),
    ("币种：人民币编制单位：星辰制造有限公司金额单位：万元", AmountMeta("CNY", "万元")),
    ("单位：星辰制造有限公司金额单位：千元制表日期：2026-12-31", AmountMeta("", "千元")),
    ("预算单位：星辰制造有限公司币种：人民币审核人：王五", AmountMeta("CNY", "")),
    ("收款单位：甲公司付款单位：乙公司开票单位：丙公司币种：美元", AmountMeta("USD", "")),
    ("对方单位：甲公司往来单位：乙公司页码：1币种：欧元", AmountMeta("EUR", "")),
    ("单位：星辰制造有限公司原币种：美元", AmountMeta("", "")),
    ("单位：星辰制造有限公司原币种：美元币种：人民币", AmountMeta("CNY", "")),
    ("单位：星辰制造有限公司计价单位：元", AmountMeta("", "")),
    # 任意未穷举的复合非金额键（交易日期/报表日期/记账日期/结算币种等）与「元」开头公司名反例。
    ("币种：人民币 单位：元 交易日期：2026-12-31", AmountMeta("CNY", "元")),
    ("币种：人民币 单位：万元 交易日期：2026-12-31", AmountMeta("CNY", "万元")),
    ("币种：人民币 报表日期：2026-12-31", AmountMeta("CNY", "")),
    ("币种：美元 报表日期：2026-12-31", AmountMeta("USD", "")),
    ("币种：人民币单位：元记账日期：2026-12-31", AmountMeta("CNY", "元")),
    ("币种：人民币单位：万元记账日期：2026-12-31", AmountMeta("CNY", "万元")),
    ("单位：元 结算币种：人民币", AmountMeta("", "元")),
    ("单位：万元 结算币种：人民币", AmountMeta("", "万元")),
    ("单位：元亨有限公司", AmountMeta("", "")),
    ("单位：元亨有限公司 币种：人民币", AmountMeta("CNY", "")),
    ("单位：元亨有限公司币种：人民币", AmountMeta("CNY", "")),
])
def test_nospace_meta_clause_parsing_and_org_exclusion(line, expected):
    ctx = PageContext(_doc(("项目", "金额"), ("设备A", "100")), (_tok(line, 40, 180),), Rect(40, 220, 440, 320), 1000)
    assert extract_amount_meta(ctx) == expected


def test_nospace_org_unit_does_not_block_auto_join():
    rows = (("项目", "金额"), ("设备A", "100"))
    p1 = PageContext(_doc(*rows), (_tok("币种：人民币单位：甲公司", 40, 180),), Rect(40, 220, 440, 320), 1000)
    p2 = PageContext(_doc(*rows), (_tok("币种：人民币单位：乙公司", 40, 180),), Rect(40, 220, 440, 320), 1000)
    assert should_auto_join(p1.document, p1, p2)


@pytest.mark.parametrize("meta1, meta2, kind, a, b", [
    ("币种：人民币单位：元", "币种：人民币单位：万元", "unit", "元", "万元"),
    ("币种：美元单位：元", "币种：人民币单位：元", "currency", "美元", "人民币"),
    ("币种：人民币 单位：元 预算单位：星辰制造有限公司",
     "币种：人民币 单位：万元 预算单位：星辰制造有限公司", "unit", "元", "万元"),
    ("币种：人民币 单位：元 对方单位：甲公司",
     "币种：人民币 单位：万元 对方单位：甲公司", "unit", "元", "万元"),
    ("币种：人民币 单位：元 往来单位：乙公司",
     "币种：人民币 单位：万元 往来单位：乙公司", "unit", "元", "万元"),
    ("单位：星辰制造有限公司币种：人民币", "单位：星辰制造有限公司币种：美元", "currency", "人民币", "美元"),
    ("币种：人民币编制单位：星辰制造有限公司金额单位：元",
     "币种：人民币编制单位：星辰制造有限公司金额单位：万元", "unit", "元", "万元"),
    ("币种：人民币单位：元记账日期：2026-12-31",
     "币种：人民币单位：万元记账日期：2026-12-31", "unit", "元", "万元"),
    ("单位：元 结算币种：人民币",
     "单位：万元 结算币种：人民币", "unit", "元", "万元"),
])
def test_nospace_conflict_splits_and_exports_two_sheets(qapp, tmp_path, meta1, meta2, kind, a, b):
    openpyxl = pytest.importorskip("openpyxl")
    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("设备A", "120"))
        rows2 = (("项目", "金额"), ("设备B", "8"))
        _apply(dialog, 0, rows1, meta_lines=(meta1,))
        _apply(dialog, 1, rows2, meta_lines=(meta2,))

        assert not dialog._states[1].table.joined
        assert len(dialog._sheets()) == 2
        dialog.show()
        dialog.show_page(1)
        assert not dialog._conflict_bar.isHidden()
        expected_label = "金额单位冲突" if kind == "unit" else "币种冲突"
        text = dialog._conflict_text.text()
        assert expected_label in text and a in text and b in text

        path = tmp_path / f"nospace_{kind}.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()

        book = openpyxl.load_workbook(path)
        assert len(book.sheetnames) == 2
        assert book.worksheets[0]["B2"].value == 120
        assert book.worksheets[1]["B2"].value == 8
    finally:
        dialog.close()


@pytest.mark.parametrize("org", ["预算单位：星辰制造有限公司", "对方单位：甲公司", "往来单位：乙公司", "编制单位：星辰制造有限公司"])
def test_three_same_line_meta_boxes_split_unit_conflict(qapp, org):
    p1 = PageContext(_doc(("项目", "金额"), ("设备A", "100")),
                     (_tok("币种：人民币", 40, 180, 160), _tok("单位：元", 170, 180, 290), _tok(org, 300, 180, 520)),
                     Rect(40, 220, 440, 320), 1000)
    assert extract_amount_meta(p1) == AmountMeta("CNY", "元")

    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("设备A", "120"))
        rows2 = (("项目", "金额"), ("设备B", "8"))
        _apply(dialog, 0, rows1, meta_boxes=("币种：人民币", "单位：元", org))
        _apply(dialog, 1, rows2, meta_boxes=("币种：人民币", "单位：万元", org))
        assert not dialog._states[1].table.joined
        assert len(dialog._sheets()) == 2
        dialog.show()
        dialog.show_page(1)
        text = dialog._conflict_text.text()
        assert "金额单位冲突" in text and "元" in text and "万元" in text
    finally:
        dialog.close()


@pytest.mark.parametrize("boxes1, boxes2, expected1, expected2, kind, a, b", [
    (("币种：人民币", "单位：元", "交易日期：2026-12-31"),
     ("币种：人民币", "单位：万元", "交易日期：2026-12-31"),
     AmountMeta("CNY", "元"), AmountMeta("CNY", "万元"), "unit", "元", "万元"),
    (("币种：人民币", "报表日期：2026-12-31"),
     ("币种：美元", "报表日期：2026-12-31"),
     AmountMeta("CNY", ""), AmountMeta("USD", ""), "currency", "人民币", "美元"),
])
def test_multi_box_arbitrary_keys_split_and_export_two_sheets(
    qapp, tmp_path, boxes1, boxes2, expected1, expected2, kind, a, b,
):
    openpyxl = pytest.importorskip("openpyxl")
    rows1 = (("项目", "金额"), ("设备A", "120"))
    rows2 = (("项目", "金额"), ("设备B", "8"))
    toks1 = tuple(_tok(t, 40 + 130 * i, 180, 40 + 130 * i + 120) for i, t in enumerate(boxes1))
    toks2 = tuple(_tok(t, 40 + 130 * i, 180, 40 + 130 * i + 120) for i, t in enumerate(boxes2))
    assert extract_amount_meta(PageContext(_doc(*rows1), toks1, Rect(40, 220, 440, 320), 1000)) == expected1
    assert extract_amount_meta(PageContext(_doc(*rows2), toks2, Rect(40, 220, 440, 320), 1000)) == expected2

    dialog = _dialog(2)
    try:
        _apply(dialog, 0, rows1, meta_boxes=boxes1)
        _apply(dialog, 1, rows2, meta_boxes=boxes2)
        assert not dialog._states[1].table.joined
        assert len(dialog._sheets()) == 2
        dialog.show()
        dialog.show_page(1)
        assert not dialog._conflict_bar.isHidden()
        expected_label = "金额单位冲突" if kind == "unit" else "币种冲突"
        text = dialog._conflict_text.text()
        assert expected_label in text and a in text and b in text

        path = tmp_path / f"multibox_{kind}.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()

        book = openpyxl.load_workbook(path)
        assert len(book.sheetnames) == 2
        assert book.worksheets[0]["B2"].value == 120
        assert book.worksheets[1]["B2"].value == 8
    finally:
        dialog.close()


def test_split_key_value_across_boxes_still_extracts_meta():
    rows = (("项目", "金额"), ("设备A", "100"))
    toks = (_tok("单位：", 40, 180, 100), _tok("万元", 105, 180, 160))
    assert extract_amount_meta(PageContext(_doc(*rows), toks, Rect(40, 220, 440, 320), 1000)) == AmountMeta("", "万元")


def test_real_ocr_nospace_meta_line_blocks_join(qapp, request):
    font = _cjk_font(request, 14)

    def render_page(meta_text, item_name, amount):
        img = QImage(560, 260, QImage.Format_RGB32)
        img.fill(QColor(255, 255, 255))
        p = QPainter(img)
        p.setFont(font)
        p.setPen(QColor(0, 0, 0))
        p.drawText(36, 48, meta_text)
        xs = [36, 260, 480]
        ys = [84, 128, 172]
        for y in ys:
            p.drawLine(xs[0], y, xs[-1], y)
        for x in xs:
            p.drawLine(x, ys[0], x, ys[-1])
        data = [("项目", "金额"), (item_name, amount)]
        for r, row in enumerate(data):
            for c, val in enumerate(row):
                p.drawText(xs[c] + 10, ys[r], xs[c + 1] - xs[c] - 20, 40, Qt.AlignLeft | Qt.AlignVCenter, val)
        p.end()
        return img

    img1 = render_page("币种：人民币  单位：元", "设备A", "120.00")
    img2 = render_page("币种：人民币  单位：万元", "设备B", "8.00")
    tokens1, (t1,) = analysis.analyze(img1)
    tokens2, (t2,) = analysis.analyze(img2)
    d1 = build_document(t1.tokens, t1.suggestion.selected.grid)
    d2 = build_document(t2.tokens, t2.suggestion.selected.grid)
    ctx1 = PageContext(d1, tokens1, Rect(t1.rect.left(), t1.rect.top(), t1.rect.right(), t1.rect.bottom()), 260)
    ctx2 = PageContext(d2, tokens2, Rect(t2.rect.left(), t2.rect.top(), t2.rect.right(), t2.rect.bottom()), 260)
    assert extract_amount_meta(ctx1) == AmountMeta("CNY", "元")
    assert extract_amount_meta(ctx2) == AmountMeta("CNY", "万元")
    assert assess(d1, d2, first_meta=extract_amount_meta(ctx1), page_meta=extract_amount_meta(ctx2)).meta_conflict.kind == "unit"
    assert not should_auto_join(d1, ctx1, ctx2)


# ---- 2. 三线表（Booktabs）完整保留表头与合计行，不退化独立无线表 ----

def _render_booktabs_bank(font, *, two_col_total=False):
    w, h = 920, 420
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.setFont(font)
    xs = [30, 145, 390, 500, 625, 750, 890]
    header = ["日期", "摘要", "凭证号", "借方金额", "贷方金额", "余额"]
    rows = [
        (["2026-12-01"], ["收到货款"], ["银-001"], ["12,500.00"], [""], ["112,500.00"]),
        (["2026-12-02"], ["支付供应商设备款", "(合同号HT-2026)"], ["银-002"], [""], ["4,090.50"], ["108,409.50"]),
        (["2026-12-05"], ["支付房租及物业费"], ["银-003"], [""], ["8,200.00"], ["100,209.50"]),
        (["2026-12-08"], ["客户回款"], ["银-004"], ["3,751.50"], [""], ["103,961.00"]),
        (["2026-12-10"], ["银行手续费"], ["银-005"], [""], ["35.00"], ["103,926.00"]),
    ]
    total = ("合计", "", "", "", "", "103,926.00") if two_col_total else (
        "合计", "", "", "16,251.50", "12,325.50", "103,926.00"
    )

    def draw_rule(y):
        p.setPen(QPen(QColor(0, 0, 0), 2))
        p.drawLine(xs[0] - 6, y, xs[-1] + 6, y)

    p.setPen(QColor(0, 0, 0))
    y = 38
    draw_rule(y)
    y += 8
    for c, text in enumerate(header):
        align = Qt.AlignRight | Qt.AlignVCenter if c >= 3 else Qt.AlignLeft | Qt.AlignVCenter
        p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 28, align, text)
    y += 32
    draw_rule(y)
    y += 8
    for row in rows:
        lines = max(len(col) for col in row)
        row_h = 26 * lines + 6
        for c, col_lines in enumerate(row):
            align = Qt.AlignRight | Qt.AlignVCenter if c >= 3 else Qt.AlignLeft | Qt.AlignVCenter
            for li, text in enumerate(col_lines):
                if text:
                    p.drawText(xs[c], y + li * 26, xs[c + 1] - xs[c] - 16, 24, align, text)
        y += row_h
    draw_rule(y + 2)
    y += 10
    for c, text in enumerate(total):
        if text:
            align = Qt.AlignRight | Qt.AlignVCenter if c >= 3 else Qt.AlignLeft | Qt.AlignVCenter
            p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 28, align, text)
    y += 32
    draw_rule(y)
    p.end()
    expected = [tuple(header), *(tuple("".join(col) for col in r) for r in rows), total]
    return img, expected


def _render_booktabs_expense(font, *, wrong_total=False):
    header = ("部门", "科目", "单据数", "预算金额", "实际金额")
    rows = [
        ("销售部", "差旅费", "12", "50,000.00", "48,200.00"),
        ("研发部", "办公费", "8", "20,000.00", "18,500.00"),
        ("财务部", "咨询费", "3", "30,000.00", "29,000.00"),
        ("行政部", "物业费", "6", "40,000.00", "40,000.00"),
    ]
    total = ("合计", "", "29", "140,000.00", "135,701.00" if wrong_total else "135,700.00")
    return _render_booktabs(font, [30, 150, 300, 440, 580, 720], header, rows, total, numeric_from=2)


def _render_booktabs(font, xs, header, rows, total, *, numeric_from):
    w, h = xs[-1] + 40, 320
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.setFont(font)

    def draw_rule(y):
        p.setPen(QPen(QColor(0, 0, 0), 2))
        p.drawLine(xs[0] - 6, y, xs[-1] + 6, y)

    p.setPen(QColor(0, 0, 0))
    y = 34
    draw_rule(y)
    y += 6
    for c, text in enumerate(header):
        align = Qt.AlignRight | Qt.AlignVCenter if c >= numeric_from else Qt.AlignLeft | Qt.AlignVCenter
        p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 26, align, text)
    y += 30
    draw_rule(y)
    y += 6
    for row in rows:
        for c, text in enumerate(row):
            align = Qt.AlignRight | Qt.AlignVCenter if c >= numeric_from else Qt.AlignLeft | Qt.AlignVCenter
            p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 26, align, text)
        y += 30
    draw_rule(y + 2)
    y += 8
    for c, text in enumerate(total):
        if text:
            align = Qt.AlignRight | Qt.AlignVCenter if c >= numeric_from else Qt.AlignLeft | Qt.AlignVCenter
            p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 26, align, text)
    y += 30
    draw_rule(y)
    p.end()
    return img, [tuple(header), *rows, total]


@pytest.mark.parametrize("two_col_total", [False, True])
def test_booktabs_bank_statement_e2e(qapp, request, two_col_total):
    font = _cjk_font(request, 13)
    img, expected = _render_booktabs_bank(font, two_col_total=two_col_total)
    _, (table,) = analysis.analyze(img)
    actual = build_document(table.tokens, table.suggestion.selected.grid)
    assert actual.rows == tuple(expected)
    assert actual.rows[0] == expected[0]
    assert actual.rows[-1] == expected[-1]


def test_whitespace_aging_table_stays_accurate_and_borderless(qapp, request):
    font = _cjk_font(request, 13)
    w, h = 820, 260
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.setFont(font)
    p.setPen(QColor(0, 0, 0))
    xs = [30, 190, 320, 445, 570, 695, 795]
    expected = [
        ("客户", "账期", "30天内", "31-60天", "60天以上", "余额"),
        ("甲公司", "月结30天", "12,000.00", "0.00", "0.00", "12,000.00"),
        ("乙公司", "月结60天", "5,000.00", "8,000.00", "(1,000.00)", "12,000.00"),
        ("丙公司", "预付", "0.00", "3,500.00", "1,500.00", "5,000.00"),
    ]
    for r, row in enumerate(expected):
        y = 32 + r * 42
        for c, text in enumerate(row):
            align = Qt.AlignRight | Qt.AlignVCenter if c >= 2 else Qt.AlignLeft | Qt.AlignVCenter
            p.drawText(xs[c], y, xs[c + 1] - xs[c] - 14, 28, align, text)
    p.end()
    _, (table,) = analysis.analyze(img)
    actual = build_document(table.tokens, table.suggestion.selected.grid)
    assert table.suggestion.selected.strategy == BORDERLESS
    assert actual.rows == tuple(expected)


def test_booktabs_expense_e2e_and_total_validation(qapp, request):
    font = _cjk_font(request, 13)
    img, expected = _render_booktabs_expense(font)
    _, (table,) = analysis.analyze(img)
    actual = build_document(table.tokens, table.suggestion.selected.grid)
    assert actual.rows == tuple(expected)
    assert not actual.findings

    # 故意将合计改错 1 元，验证表头+合计保留后合计验算真实生效。
    bad_img, bad_expected = _render_booktabs_expense(font, wrong_total=True)
    _, (bad_table,) = analysis.analyze(bad_img)
    bad_actual = build_document(bad_table.tokens, bad_table.suggestion.selected.grid)
    assert bad_actual.rows == tuple(bad_expected)
    mismatch = [f for items in bad_actual.findings.values() for f in items if f.kind == Kind.TOTAL_MISMATCH]
    assert len(mismatch) == 1 and "差额 +1.00" in mismatch[0].message


def test_booktabs_integer_total_in_year_range_is_kept(qapp, request, tmp_path):
    # 合计行的整数金额 2000/2011 落在 1900–2099，不得被当成年表表头整行丢弃。
    openpyxl = pytest.importorskip("openpyxl")
    font = _cjk_font(request, 13)
    header = ("项目", "数量", "预算金额", "实际金额")
    rows = [("甲", "18", "700", "634"), ("乙", "10", "500", "500"), ("丙", "12", "800", "876")]
    total = ("合计", "40", "2000", "2011")
    img, expected = _render_booktabs(font, [30, 170, 300, 440, 580], header, rows, total, numeric_from=1)
    _, (table,) = analysis.analyze(img)
    actual = build_document(table.tokens, table.suggestion.selected.grid)
    assert actual.rows == tuple(expected)
    mismatch = [f for items in actual.findings.values() for f in items if f.kind == Kind.TOTAL_MISMATCH]
    assert len(mismatch) == 1 and "+1" in mismatch[0].message

    path = tmp_path / "integer_total.xlsx"
    export.save(actual, str(path))
    sheet = openpyxl.load_workbook(path).active
    assert sheet.max_row == 5
    assert [c.value for c in sheet[5]] == ["合计", 40, 2000, 2011]
    assert sheet["D5"].comment is not None and "+1" in sheet["D5"].comment.text


def test_booktabs_rule_does_not_collapse_columns_or_break_split(monkeypatch):
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels, **_kw: None)

    def word(x, y, text, w=45):
        return OCRResult(QRect(x, y, w, 14), text, 0.99)

    # 两张列结构不对齐的独立无线表（4 列 vs 6 列），近间距（gap=38 < 3.5*14=49）实线分隔仍须拆成两表。
    pixels = np.full((320, 620, 3), 255, np.uint8)
    pixels[86, 25:560] = 0
    raw = [word(40 + 85 * c, 20 + 24 * r, f"A{r}{c}") for r in range(3) for c in range(4)]
    raw += [word(40 + 85 * c, 106 + 24 * r, f"B{r}{c}") for r in range(3) for c in range(6)]
    image = QImage(pixels.data, 620, 320, pixels.strides[0], QImage.Format_BGR888)
    _, tables = analysis.analyze(image, raw)
    assert [t.suggestion.selected.grid.column_count for t in tables] == [4, 6]

    # 两张同列数但无合计语义的独立表，近间距（gap=38 < 3.5*14=49）实线分隔仍须拆成两表。
    pixels2 = np.full((320, 460, 3), 255, np.uint8)
    pixels2[86, 25:380] = 0
    raw2 = [word(40 + 85 * c, 20 + 24 * r, f"A{r}{c}") for r in range(3) for c in range(4)]
    raw2 += [word(40 + 85 * c, 106 + 24 * r, f"B{r}{c}") for r in range(3) for c in range(4)]
    image2 = QImage(pixels2.data, 460, 320, pixels2.strides[0], QImage.Format_BGR888)
    _, tables2 = analysis.analyze(image2, raw2)
    assert [t.suggestion.selected.grid.row_count for t in tables2] == [3, 3]

    # 近间距（gap=36 < 3.5*14=49）4x4 部门表 + 横线 + 3x5 年表（表头含「合计」列），绝不得误拼或误报年份合计。
    pixels_year = np.full((320, 560, 3), 255, np.uint8)
    pixels_year[112, 25:500] = 0
    raw_year = [word(40 + 90 * c, 20 + 24 * r, f"D{r}{c}") for r in range(4) for c in range(4)]
    year_rows = (
        ("项目", "2024", "2025", "2026", "合计"),
        ("收入", "100", "200", "300", "600"),
        ("成本", "60", "110", "150", "320"),
    )
    raw_year += [word(40 + 90 * c, 128 + 24 * r, val)
                 for r, row in enumerate(year_rows) for c, val in enumerate(row)]
    image_year = QImage(pixels_year.data, 560, 320, pixels_year.strides[0], QImage.Format_BGR888)
    _, tables_year = analysis.analyze(image_year, raw_year)
    docs_year = [build_document(t.tokens, t.suggestion.selected.grid) for t in tables_year]
    assert [(d.grid.row_count, d.grid.column_count) for d in docs_year] == [(4, 4), (3, 5)]
    assert docs_year[1].rows[0] == ("项目", "2024", "2025", "2026", "合计")
    assert not docs_year[1].findings

    # 近间距 4x4 + 横线 + 3x4（行首「合计」后跟多个四位年份表头），也不得误判为表尾合计行。
    pixels_yh = np.full((320, 460, 3), 255, np.uint8)
    pixels_yh[112, 25:400] = 0
    raw_yh = [word(40 + 90 * c, 20 + 24 * r, f"D{r}{c}") for r in range(4) for c in range(4)]
    yh_rows = (
        ("合计", "2024", "2025", "2026"),
        ("收入", "100", "200", "300"),
        ("成本", "60", "110", "150"),
    )
    raw_yh += [word(40 + 90 * c, 128 + 24 * r, val)
               for r, row in enumerate(yh_rows) for c, val in enumerate(row)]
    image_yh = QImage(pixels_yh.data, 460, 320, pixels_yh.strides[0], QImage.Format_BGR888)
    _, tables_yh = analysis.analyze(image_yh, raw_yh)
    assert [(t.suggestion.selected.grid.row_count, t.suggestion.selected.grid.column_count)
            for t in tables_yh] == [(4, 4), (3, 4)]

    # 三线表末行明细金额为空时，2 列末行合计（合计｜1234.00）仍须完整保留。
    pixels_blank = np.full((260, 520, 3), 255, np.uint8)
    for y in (12, 42, 120, 156):
        pixels_blank[y, 35:400] = 0
    raw_blank = [word(40 + 95 * c, 20, h) for c, h in enumerate(("项目", "说明", "编号", "金额"))]
    raw_blank += [word(40, 54, "甲"), word(135, 54, "收入"), word(230, 54, "001"), word(325, 54, "1234.00")]
    raw_blank += [word(40, 82, "乙"), word(135, 82, "备注"), word(230, 82, "002")]  # 末行明细金额为空
    raw_blank += [word(40, 130, "合计"), word(325, 130, "1234.00")]
    image_blank = QImage(pixels_blank.data, 520, 260, pixels_blank.strides[0], QImage.Format_BGR888)
    _, (t_blank,) = analysis.analyze(image_blank, raw_blank)
    d_blank = build_document(t_blank.tokens, t_blank.suggestion.selected.grid)
    assert (d_blank.grid.row_count, d_blank.grid.column_count) == (4, 4)
    assert d_blank.rows[-1] == ("合计", "", "", "1234.00")

    # 合计行右侧全落在 1900–2099，但下方没有数据行（三线表底线收尾），仍是合计行而非年表表头。
    pixels_int = np.full((260, 520, 3), 255, np.uint8)
    for y in (12, 42, 120, 156):
        pixels_int[y, 35:400] = 0
    raw_int = [word(40 + 95 * c, 20, h) for c, h in enumerate(("项目", "数量", "预算", "实际"))]
    raw_int += [word(40, 54, "甲"), word(135, 54, "990"), word(230, 54, "1000"), word(325, 54, "1006")]
    raw_int += [word(40, 82, "乙"), word(135, 82, "1000"), word(230, 82, "1000"), word(325, 82, "1005")]
    raw_int += [word(40, 130, "合计"), word(135, 130, "1990"), word(230, 130, "2000"), word(325, 130, "2011")]
    image_int = QImage(pixels_int.data, 520, 260, pixels_int.strides[0], QImage.Format_BGR888)
    _, (t_int,) = analysis.analyze(image_int, raw_int)
    d_int = build_document(t_int.tokens, t_int.suggestion.selected.grid)
    assert (d_int.grid.row_count, d_int.grid.column_count) == (4, 4)
    assert d_int.rows[-1] == ("合计", "1990", "2000", "2011")

    # 三线表内部 70% 宽横线不得在列投影时把相邻列粘成 1 列。
    pixels3 = np.full((240, 520, 3), 255, np.uint8)
    for y in (12, 42, 120, 156):
        pixels3[y, 35:380] = 0
    raw3 = [word(40 + 95 * c, 20, f"H{c}") for c in range(4)]
    raw3 += [word(40 + 95 * c, 54 + 28 * r, f"R{r}{c}") for r in range(2) for c in range(4)]
    raw3 += [word(40, 130, "合计"), word(325, 130, "100.00")]
    image3 = QImage(pixels3.data, 520, 240, pixels3.strides[0], QImage.Format_BGR888)
    _, (t3,) = analysis.analyze(image3, raw3)
    d3 = build_document(t3.tokens, t3.suggestion.selected.grid)
    assert d3.grid.row_count == 4 and d3.grid.column_count == 4
    assert d3.rows[0] == ("H0", "H1", "H2", "H3")
    assert d3.rows[-1] == ("合计", "", "", "100.00")


def test_grid_suggest_does_not_let_truncated_borderless_override_structure():
    # 有强横线（三线表特征）时，漏掉表头/合计的 BORDERLESS 不得无条件压过完整的 STRUCTURE。
    image = np.full((180, 400, 3), 255, np.uint8)
    for y in (8, 46, 128, 172):
        image[y:y + 2, 10:390] = 0
    tokens = tuple(
        Token(f"C{r}{c}", 0.99, Rect(20 + 120 * c, 18 + 40 * r, 90 + 120 * c, 36 + 40 * r))
        for r in range(4) for c in range(3)
    )
    complete = GridSpec((0, 47, 88, 129, 180), (0, 130, 260, 400))
    truncated = GridSpec((0, 88, 180), (0, 130, 260, 400))
    suggestion = grid.suggest(image, tokens, structure=complete, projected=truncated)
    assert suggestion.selected.strategy == STRUCTURE
    assert suggestion.selected.grid.row_count == 4

    # 纯空白无线表无强横线，仍保留 BORDERLESS 优先。
    blank = np.full((180, 400, 3), 255, np.uint8)
    blank_suggestion = grid.suggest(blank, tokens, structure=truncated, projected=complete)
    assert blank_suggestion.selected.strategy == BORDERLESS
