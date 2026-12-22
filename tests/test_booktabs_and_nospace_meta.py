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
from table import TableDialog, analysis, grid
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


def _apply(dialog, page, rows, *, meta_lines=()):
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
    w, h = 760, 320
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.setFont(font)
    xs = [30, 150, 300, 440, 580, 720]
    header = ["部门", "科目", "单据数", "预算金额", "实际金额"]
    rows = [
        ("销售部", "差旅费", "12", "50,000.00", "48,200.00"),
        ("研发部", "办公费", "8", "20,000.00", "18,500.00"),
        ("财务部", "咨询费", "3", "30,000.00", "29,000.00"),
        ("行政部", "物业费", "6", "40,000.00", "40,000.00"),
    ]
    total = ("合计", "", "29", "140,000.00", "135,701.00" if wrong_total else "135,700.00")

    def draw_rule(y):
        p.setPen(QPen(QColor(0, 0, 0), 2))
        p.drawLine(xs[0] - 6, y, xs[-1] + 6, y)

    p.setPen(QColor(0, 0, 0))
    y = 34
    draw_rule(y)
    y += 6
    for c, text in enumerate(header):
        align = Qt.AlignRight | Qt.AlignVCenter if c >= 2 else Qt.AlignLeft | Qt.AlignVCenter
        p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 26, align, text)
    y += 30
    draw_rule(y)
    y += 6
    for row in rows:
        for c, text in enumerate(row):
            align = Qt.AlignRight | Qt.AlignVCenter if c >= 2 else Qt.AlignLeft | Qt.AlignVCenter
            p.drawText(xs[c], y, xs[c + 1] - xs[c] - 16, 26, align, text)
        y += 30
    draw_rule(y + 2)
    y += 8
    for c, text in enumerate(total):
        if text:
            align = Qt.AlignRight | Qt.AlignVCenter if c >= 2 else Qt.AlignLeft | Qt.AlignVCenter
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


def test_booktabs_rule_does_not_collapse_columns_or_break_split(monkeypatch):
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels, **_kw: None)

    def word(x, y, text, w=45):
        return OCRResult(QRect(x, y, w, 14), text, 0.99)

    # 两张列结构不对齐的独立无线表（4 列 vs 6 列），即使使用实线分隔仍须拆成两表。
    pixels = np.full((320, 620, 3), 255, np.uint8)
    pixels[102, 25:560] = 0
    raw = [word(40 + 85 * c, 20 + 24 * r, f"A{r}{c}") for r in range(3) for c in range(4)]
    raw += [word(40 + 85 * c, 120 + 24 * r, f"B{r}{c}") for r in range(3) for c in range(6)]
    image = QImage(pixels.data, 620, 320, pixels.strides[0], QImage.Format_BGR888)
    _, tables = analysis.analyze(image, raw)
    assert [t.suggestion.selected.grid.column_count for t in tables] == [4, 6]

    # 两张同列数但无合计语义的独立表，实线分隔仍须拆成两表。
    pixels2 = np.full((320, 460, 3), 255, np.uint8)
    pixels2[102, 25:380] = 0
    raw2 = [word(40 + 85 * c, 20 + 24 * r, f"A{r}{c}") for r in range(3) for c in range(4)]
    raw2 += [word(40 + 85 * c, 120 + 24 * r, f"B{r}{c}") for r in range(3) for c in range(4)]
    image2 = QImage(pixels2.data, 460, 320, pixels2.strides[0], QImage.Format_BGR888)
    _, tables2 = analysis.analyze(image2, raw2)
    assert [t.suggestion.selected.grid.row_count for t in tables2] == [3, 3]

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
