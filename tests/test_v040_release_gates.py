"""v0.4.0 封版终审（#221）与 #214–#217 合成数据回归门禁。"""

from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from table import TableDialog, export
from table.analysis import TableResult
from table.continuation import (
    AmountMeta,
    PageContext,
    amount_meta_conflict,
    assess,
    extract_amount_meta,
    should_auto_join,
)
from table.export_plan import ExportPlan
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CONFIRMED, GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage
from table.review import TableReview
from table.validation import Kind, Severity, total_findings
from table.workbench import SEVERITY_ROLE
from tools.check_table_clipboard import merged_dialog


def _doc(*rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v, v) for v in row) for row in rows))


def _tok(text, left, top, right=None, bottom=None, score=1.0):
    return Token(text, score, Rect(left, top, left + 220 if right is None else right,
                                   top + 20 if bottom is None else bottom))


def _apply(dialog, page, rows, *, meta_lines=(), rect=None, page_height=1000, low_cells=()):
    rect = rect or QRect(40, 220, 400, 40 * len(rows))
    cols = len(rows[0])
    col_w = rect.width() // cols
    grid = GridSpec(
        tuple(range(0, 40 * len(rows) + 1, 40)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    table_tokens = tuple(
        Token(value, 0.5 if (r, c) in low_cells else 1.0,
              Rect(c * col_w + 5, r * 40 + 5, (c + 1) * col_w - 5, r * 40 + 25))
        for r, row in enumerate(rows) for c, value in enumerate(row) if value
    )
    page_tokens = tuple(
        Token(value, 0.5 if (r, c) in low_cells else 1.0,
              Rect(rect.x() + c * col_w + 5, rect.y() + r * 40 + 5,
                   rect.x() + (c + 1) * col_w - 5, rect.y() + r * 40 + 25))
        for r, row in enumerate(rows) for c, value in enumerate(row) if value
    )
    extra = tuple(_tok(line, rect.x(), rect.y() - 32 - 24 * i, rect.x() + 340, rect.y() - 12 - 24 * i)
                  for i, line in enumerate(meta_lines))
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(extra + page_tokens, [TableResult(rect, table_tokens, suggestion)],
                          page=page, page_height=page_height)


def _dialog(page_count=3):
    image = QImage(500, 1000, QImage.Format_RGB32)
    image.fill(0)
    return TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(page_count)],
                       initial_mode="table")


def _choose_export_type(table, pos, label):
    point = table.visualItemRect(table.item(*pos)).center()
    with patch.object(QMenu, "popup"):
        table.customContextMenuRequested.emit(point)
    menu = table.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1]
    submenu = next(action.menu() for action in menu.actions() if action.menu())
    next(action for action in submenu.actions() if action.text() == label).trigger()


# ---- P0 · Issue #214：币种 / 金额单位明确冲突时不自动续表 ----

@pytest.mark.parametrize("line, expected", [
    ("币种：人民币／单位：元", AmountMeta("CNY", "元")),
    ("币种: CNY / 单位: 元", AmountMeta("CNY", "元")),
    ("Currency: RMB, Unit: 万元", AmountMeta("CNY", "万元")),
    ("单位：人民币元", AmountMeta("CNY", "元")),
    ("单位：人民币万元", AmountMeta("CNY", "万元")),
    ("币种：人民币元", AmountMeta("CNY", "元")),
    ("单位：元 日期：2026-12-31", AmountMeta("", "元")),
    ("单位：万元 日期：2026-12-31", AmountMeta("", "万元")),
    ("日期：2026-12-31 单位：元", AmountMeta("", "元")),
    ("单位：元、日期：2026-12-31", AmountMeta("", "元")),
    ("单位：元。日期：2026-12-31", AmountMeta("", "元")),
    ("单位：元 2026-12-31", AmountMeta("", "元")),
    ("单位：元 第 1 页", AmountMeta("", "元")),
    ("单位：人民币元 日期：2026-12-31", AmountMeta("CNY", "元")),
    ("单位：人民币万元 制表：示例", AmountMeta("CNY", "万元")),
    ("单位：元 器件厂", AmountMeta("", "")),
    ("币种：￥", AmountMeta("CNY", "")),
    ("币种：¥", AmountMeta("CNY", "")),
    ("币种：美元／单位：元", AmountMeta("USD", "元")),
    ("货币：USD", AmountMeta("USD", "")),
    ("币种：$", AmountMeta("USD", "")),
    ("币种：港币", AmountMeta("HKD", "")),
    ("币种：HKD", AmountMeta("HKD", "")),
    ("币种：欧元", AmountMeta("EUR", "")),
    ("币种：EUR", AmountMeta("EUR", "")),
    ("币种：日元", AmountMeta("JPY", "")),
    ("币种：JPY", AmountMeta("JPY", "")),
    ("币种：英镑", AmountMeta("GBP", "")),
    ("币种：GBP", AmountMeta("GBP", "")),
    ("金额单位：千元", AmountMeta("", "千元")),
    ("单位：百万元", AmountMeta("", "百万元")),
    ("单位：亿元", AmountMeta("", "亿元")),
    ("单位：某公司", AmountMeta("", "")),
    ("编制单位：示例集团有限公司", AmountMeta("", "")),
    ("收款单位：财务部", AmountMeta("", "")),
    ("单位：元器件厂", AmountMeta("", "")),
    ("单位：万元科技", AmountMeta("", "")),
])
def test_extract_amount_meta_normalization_and_org_exclusion(line, expected):
    ctx = PageContext(_doc(("项目", "金额"), ("设备A", "100")), (_tok(line, 40, 180),), Rect(40, 220, 440, 320), 1000)
    assert extract_amount_meta(ctx) == expected


def test_organization_unit_name_does_not_block_auto_join():
    rows = (("项目", "金额"), ("设备A", "100"))
    p1 = PageContext(_doc(*rows), (_tok("单位：甲公司", 40, 180),), Rect(40, 220, 440, 320), 1000)
    p2 = PageContext(_doc(*rows), (_tok("单位：乙公司", 40, 180),), Rect(40, 220, 440, 320), 1000)
    assert should_auto_join(p1.document, p1, p2)


def test_currency_and_unit_conflict_three_page_propagation(qapp, tmp_path):
    dialog = _dialog(3)
    try:
        rows1 = (("项目", "金额"), ("设备A", "120"))
        rows2 = (("项目", "金额"), ("设备B", "-20"))
        rows3 = (("项目", "金额"), ("设备C", "8"))
        _apply(dialog, 0, rows1, meta_lines=("币种：人民币／单位：元",))
        _apply(dialog, 1, rows2)
        _apply(dialog, 2, rows3, meta_lines=("币种：美元／单位：元",))

        assert dialog._states[1].table.joined and dialog._states[1].table.auto_joined
        assert not dialog._states[2].table.joined and dialog._states[2].table.join_mode == "auto"

        # 默认分表，第 3 页自动展示冲突警示条并可定位第 1、3 页。
        dialog.show()
        dialog.show_page(2)
        assert not dialog._join.isChecked()
        assert not dialog._conflict_bar.isHidden()
        assert "币种冲突" in dialog._conflict_text.text()
        assert "人民币" in dialog._conflict_text.text() and "美元" in dialog._conflict_text.text()
        assert "第 1 页" in dialog._locate_prev_btn.text()
        assert "第 3 页" in dialog._locate_current_btn.text()

        # 导出严格分成 2 张工作表，绝不混算（无 openpyxl 环境也校验 XML）。
        path = tmp_path / "currency_split.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
        with ZipFile(path) as book:
            assert book.read("xl/workbook.xml").decode().count("<sheet ") == 2

        # 即使用户手动勾选「接上一页」，仍保持分表与冲突警示。
        with patch("table.dialog.show_toast") as toast:
            dialog._join.click()
            assert "币种冲突" in toast.call_args.args[0]
        assert len(dialog._sheets()) == 2
        assert not dialog._conflict_bar.isHidden()

        # 定位第 1 页按钮同步翻回锚点页。
        dialog._locate_prev_btn.click()
        assert dialog._index == 0

        # 第 3 页改为等价 CNY/元 → 恢复自动续接成 1 张表。
        dialog._states[2].table.join_mode = "auto"
        _apply(dialog, 2, rows3, meta_lines=("币种：CNY／单位：元",))
        assert dialog._states[2].table.joined and dialog._states[2].table.auto_joined
        assert len(dialog._sheets()) == 1

        # 第 3 页改为人民币/万元 → 再次默认分表，且不自动换算数值。
        dialog._states[2].table.join_mode = "auto"
        _apply(dialog, 2, rows3, meta_lines=("币种：人民币／单位：万元",))
        dialog.show_page(2)
        assert not dialog._states[2].table.joined
        assert not dialog._conflict_bar.isHidden()
        assert "金额单位冲突" in dialog._conflict_text.text()
        assert "元" in dialog._conflict_text.text() and "万元" in dialog._conflict_text.text()
        sheets = dialog._sheets()
        assert len(sheets) == 2
        assert sheets[1][1].cell(1, 1).text == "8"
    finally:
        dialog.close()


def test_rmb_yuan_vs_wan_yuan_and_same_line_date_token(qapp, tmp_path):
    # 复现 1：单位：人民币元 vs 单位：人民币万元 不得误合。
    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("设备A", "120"))
        rows2 = (("项目", "金额"), ("设备C", "8"), ("合计", "128"))
        _apply(dialog, 0, rows1, meta_lines=("单位：人民币元",))
        _apply(dialog, 1, rows2, meta_lines=("单位：人民币万元",))
        assert not dialog._states[1].table.joined
        assert len(dialog._sheets()) == 2
        path = tmp_path / "rmb_yuan_vs_wan.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
        with ZipFile(path) as book:
            assert book.read("xl/workbook.xml").decode().count("<sheet ") == 2
        dialog.show()
        dialog.show_page(1)
        assert not dialog._conflict_bar.isHidden()
        assert "金额单位冲突" in dialog._conflict_text.text()
        assert "元" in dialog._conflict_text.text() and "万元" in dialog._conflict_text.text()
    finally:
        dialog.close()

    # 复现 2：同一水平 OCR 行含伴随日期 token（单位：元 + 日期：2026-12-31 vs 单位：万元 + 日期：2026-12-31）。
    dialog = _dialog(2)
    try:
        rect = QRect(40, 220, 400, 80)
        p1_extra = (_tok("单位：元", 40, 188, 130, 208), _tok("日期：2026-12-31", 220, 188, 420, 208))
        p2_extra = (_tok("单位：万元", 40, 188, 145, 208), _tok("日期：2026-12-31", 220, 188, 420, 208))
        for page, extra, rows in (
            (0, p1_extra, (("项目", "金额"), ("设备A", "120"))),
            (1, p2_extra, (("项目", "金额"), ("设备B", "80"))),
        ):
            grid = GridSpec((0, 40, 80), (0, 200, 400))
            table_tokens = tuple(
                Token(v, 1.0, Rect(c * 200 + 5, r * 40 + 5, c * 200 + 180, r * 40 + 25))
                for r, row in enumerate(rows) for c, v in enumerate(row)
            )
            page_tokens = extra + tuple(
                Token(v, 1.0, Rect(rect.x() + c * 200 + 5, rect.y() + r * 40 + 5,
                                   rect.x() + c * 200 + 180, rect.y() + r * 40 + 25))
                for r, row in enumerate(rows) for c, v in enumerate(row)
            )
            dialog.apply_analysis(page_tokens, [TableResult(rect, table_tokens, Suggestion(Candidate(grid, STRUCTURE, 1), (), ""))],
                                  page=page, page_height=1000)
        assert not dialog._states[1].table.joined
        assert len(dialog._sheets()) == 2
        dialog.show()
        dialog.show_page(1)
        assert not dialog._conflict_bar.isHidden()
        assert "金额单位冲突" in dialog._conflict_text.text()
    finally:
        dialog.close()


def test_amount_meta_conflict_blocks_assess_and_stack():
    first = _doc(("项目", "金额"), ("设备A", "100"))
    page = _doc(("项目", "金额"), ("设备B", "80"))
    alignment = assess(first, page, first_meta=AmountMeta("CNY", "元"), page_meta=AmountMeta("CNY", "万元"))
    assert alignment.conflict and alignment.meta_conflict.kind == "unit"
    assert amount_meta_conflict(AmountMeta("CNY", "元"), AmountMeta("CNY", "元")) is None
    with pytest.raises(ValueError, match="金额单位冲突"):
        export.stack([first, page], True, metas=(AmountMeta("CNY", "元"), AmountMeta("CNY", "万元")))


# ---- P1 · Issue #217：旋转 / 自动纠偏 / 彩章过滤前保护未导出的人工决定 ----

@pytest.mark.parametrize("action", [90, 0, None])
def test_transform_protects_confirmed_cell_without_text_change(action):
    dialog = _dialog(1)
    try:
        _apply(dialog, 0, (("项目", "金额"), ("设备A", "12O")), low_cells={(1, 1)})
        review = dialog._review
        assert review.confirm(1, 1)
        assert review.document.cell(1, 1).status == CONFIRMED
        assert review.document.cell(1, 1).text == review.document.cell(1, 1).original_text
        before_page = dialog.pages[0]
        before_rot, before_corr, before_stamp = before_page.rotation, before_page.correction, before_page.stamp_removal
        before_doc = review.document

        with patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
                patch("table.dialog.detect_skew", return_value=2.5), \
                patch("table.dialog.show_toast"):
            dialog.transform_page(action)
            confirm.assert_called_once()

        assert (before_page.rotation, before_page.correction, before_page.stamp_removal) == (
            before_rot, before_corr, before_stamp,
        )
        assert dialog._review.document == before_doc
        assert dialog._review.document.cell(1, 1).status == CONFIRMED
        assert dialog._review.document.cell(1, 1).corrections

        # 导出同一状态后再旋转，不应再次弹窗。
        dialog.session.mark_exported([(dialog._current, dialog._review.document)])
        with patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
                patch("table.dialog.detect_skew", return_value=0.0), \
                patch("table.dialog.show_toast"):
            dialog.transform_page(action)
            confirm.assert_not_called()
    finally:
        dialog.close()


def test_transform_protects_unexported_manual_join_on_self_and_anchor():
    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("甲", "100"))
        rows2 = (("项目", "金额"), ("乙", "200"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)

        # 完全未编辑且未手动改续表：不弹窗。
        assert not dialog.session.has_table_edits(0)
        assert not dialog.session.has_table_edits(1)

        # 在第 2 页手动断开续表：第 2 页和作为锚点的第 1 页都必须受保护。
        dialog.show_page(1)
        dialog._join.click()
        assert dialog._current.join_mode == "manual_off"
        assert dialog.session.has_table_edits(1)
        assert dialog.session.has_table_edits(0)

        dialog.show_page(0)
        with patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
                patch("table.dialog.show_toast"):
            dialog.transform_page(90)
            confirm.assert_called_once()
        assert dialog.pages[0].rotation == 0
        assert dialog._states[1].table.join_mode == "manual_off"

        # 导出全部后不再弹窗；导出后再切换手动续表决定则重新受保护。
        dialog.session.mark_exported([
            (dialog._states[0].table, dialog._states[0].table.review.document),
            (dialog._states[1].table, dialog._states[1].table.review.document),
        ])
        assert not dialog.session.has_table_edits(0)
        assert not dialog.session.has_table_edits(1)
        dialog.show_page(1)
        dialog._join.click()
        assert dialog._current.join_mode == "manual_on"
        assert dialog.session.has_table_edits(1)
        assert dialog.session.has_table_edits(0)
    finally:
        dialog.close()


# ---- P1 · Issue #215：界面选区汇总与 Excel 导出统一口径 ----

def test_selection_summary_matches_excel_semantics_and_override_undo(qapp, tmp_path):
    rows = (("凭证编号", "金额"), ("1001", "120.00"), ("1002", "-20.00"))
    dialog = merged_dialog(qapp, rows, ())
    table, bar = dialog._table, dialog._summary
    try:
        dialog.resize(1600, 900)
        table.clearSelection()
        for r in (1, 2):
            for c in (0, 1):
                table.item(r, c).setSelected(True)
        qapp.processEvents()
        assert dialog._selected_count.text() == "已选 4 格"
        assert bar.isVisible()
        assert bar.count.text() == "计数 2 ·"
        assert bar.total.text() == "求和 100.00"
        assert "已排除 2 格" in (bar.excluded.text() + bar.total.toolTip())
        with patch("table.workbench.show_toast"):
            QTest.mouseClick(bar.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "100.00"

        path = tmp_path / "summary.xlsx"
        export.save(dialog._review.document, str(path))
        with ZipFile(path) as book:
            sheet_xml = book.read("xl/worksheets/sheet1.xml").decode()
            assert 'r="B2"' in sheet_xml and 'r="B3"' in sheet_xml

        # 单格改导出类型为文本后立即重算（剩 1 个金额 → 隐藏求和），撤销立即恢复。
        _choose_export_type(table, (1, 1), "强制按文本")
        assert not bar.isVisible()
        dialog._undo()
        assert bar.isVisible() and bar.total.text() == "求和 100.00"

        # 歧义值 1,234 排除出汇总，不擅自改值。
        table.item(1, 1).setText("1,234")
        table.item(2, 1).setText("20.00")
        qapp.processEvents()
        assert not bar.isVisible()
        assert "已排除" in dialog._selected_count.toolTip()
        assert table.item(1, 1).text() == "1,234"
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_selection_summary_refreshes_on_join_toggle(qapp):
    dialog = _dialog(2)
    try:
        _apply(dialog, 0, (("凭证编号", "金额"), ("1000", "8")))
        _apply(dialog, 1, (("1001", "120.00"), ("1002", "-20.00")))
        dialog.show()
        dialog.show_page(1)
        assert dialog._current.joined
        dialog._join.click()  # manual_off
        assert not dialog._current.joined
        dialog._table.selectAll()
        qapp.processEvents()
        assert dialog._summary.isVisible() and dialog._summary.total.text() == "求和 2,103.00"

        # 重新勾选「接上一页」后，第 2 页继承第 1 页「凭证编号｜金额」，汇总与复制必须立即变为 100.00。
        dialog._join.click()  # manual_on
        assert dialog._current.joined
        assert dialog._summary.isVisible()
        assert dialog._summary.count.text() == "计数 2 ·"
        assert dialog._summary.total.text() == "求和 100.00"
        with patch("table.workbench.show_toast"):
            QTest.mouseClick(dialog._summary.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "100.00"

        # 再次断开应立即切回独立口径 2,103.00。
        dialog._join.click()
        assert not dialog._current.joined
        assert dialog._summary.total.text() == "求和 2,103.00"
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_openpyxl_summary_and_unreadable_total_roundtrip(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    rows = (("凭证编号", "金额"), ("1001", "120.00"), ("1002", "-20.00"))
    summary_path = tmp_path / "summary_openpyxl.xlsx"
    export.save(_doc(*rows), str(summary_path))
    sheet = openpyxl.load_workbook(summary_path).active
    assert isinstance(sheet["A2"].value, str) and isinstance(sheet["A3"].value, str)
    assert sheet["B2"].value == 120 and sheet["B3"].value == -20
    assert sheet["B2"].value + sheet["B3"].value == 100

    total_rows = (("项目", "金额"), ("甲", "1234.00"), ("乙", "20.00"), ("合计", "1,25O"))
    grid = GridSpec(tuple(range(0, 161, 40)), (0, 120, 240))
    tokens = [Token(v, 1.0, Rect(c * 120 + 5, r * 40 + 5, c * 120 + 100, r * 40 + 25))
              for r, row in enumerate(total_rows) for c, v in enumerate(row)]
    total_path = tmp_path / "unreadable_total_openpyxl.xlsx"
    export.save(TableReview(tokens, grid).document, str(total_path))
    total_sheet = openpyxl.load_workbook(total_path).active
    assert total_sheet["B4"].value == "1,25O"
    assert total_sheet["B4"].comment is not None and "无法验算：合计值待核对" in total_sheet["B4"].comment.text


# ---- P1 · Issue #216：合计值读不清 / 有歧义时标记「无法验算」 ----

@pytest.mark.parametrize("raw_total", ["1,25O", "1,254"])
def test_unreadable_or_ambiguous_total_flagged_and_exported(tmp_path, raw_total):
    rows = (("项目", "金额"), ("甲", "1234.00"), ("乙", "20.00"), ("合计", raw_total))
    grid = GridSpec(tuple(range(0, 161, 40)), (0, 120, 240))
    tokens = [Token(v, 1.0, Rect(c * 120 + 5, r * 40 + 5, c * 120 + 100, r * 40 + 25))
              for r, row in enumerate(rows) for c, v in enumerate(row)]
    review = TableReview(tokens, grid)
    item, = review.document.findings[3, 1]
    assert item.kind == Kind.INCOMPLETE and item.severity == Severity.WARNING
    assert item.message.startswith("无法验算：合计值待核对")
    assert review.document.cell(3, 1).text == raw_total
    assert review.pending_cells() == [(3, 1)]

    path = tmp_path / "unreadable_total.xlsx"
    export.save(review.document, str(path))
    with ZipFile(path) as book:
        comments = ET.fromstring(book.read("xl/comments1.xml"))
        assert "无法验算：合计值待核对" in "".join(comments.itertext())

    # 改为 1254.00 提示消失；改为 1255.00 走既有差额提示。
    review.edit(3, 1, "1254.00")
    assert not review.document.findings
    review.edit(3, 1, "1255.00")
    mismatch, = review.document.findings[3, 1]
    assert mismatch.kind == Kind.TOTAL_MISMATCH and "差额 +1.00" in mismatch.message


def test_unreadable_total_no_false_positives():
    # 无合计行、备注含「合计」、编号列、无表头、空合计格均不误报。
    assert list(total_findings((("项目", "金额"), ("甲", "100.00"), ("备注", "本合计不含税")))) == []
    assert list(total_findings((("凭证编号", "备注"), ("1001", "甲"), ("1002", "乙"), ("合计", "2 笔")))) == []
    assert list(total_findings((("甲", "100.00"), ("乙", "200.00"), ("合计", "1,25O")))) == []
    assert list(total_findings((("项目", "金额"), ("甲", "100.00"), ("乙", "200.00"), ("合计", "")))) == []
    # 复现 B：备注列含「不计入合计」或「合计」绝不能把明细行误判为合计行。
    assert list(total_findings((
        ("项目", "金额", "备注"),
        ("甲", "100.00", ""),
        ("乙", "1,254", "不计入合计"),
    ))) == []
    assert list(total_findings((
        ("项目", "金额", "备注"),
        ("甲", "100.00", ""),
        ("乙", "1,254", "合计"),
    ))) == []
    # 直接否定汇总语义的短语也不触发合计校验。
    for label in ("不计入合计", "不纳入合计", "不含合计", "非合计"):
        assert list(total_findings((
            ("项目", "金额"),
            ("甲", "100.00"),
            (label, "1,254"),
        ))) == []


@pytest.mark.parametrize("label", ["不含税合计", "不含税金额合计", "未税合计"])
@pytest.mark.parametrize("total_text, expected_kind, snippet", [
    ("1255.00", Kind.TOTAL_MISMATCH, "差额 +1.00"),
    ("1,254", Kind.INCOMPLETE, "无法验算：合计值待核对"),
])
def test_tax_exclusive_total_rows_are_still_checked(tmp_path, label, total_text, expected_kind, snippet):
    rows = (("项目", "金额"), ("甲", "1234.00"), ("乙", "20.00"), (label, total_text))
    grid = GridSpec(tuple(range(0, 161, 40)), (0, 140, 260))
    tokens = [Token(v, 1.0, Rect(c * 130 + 5, r * 40 + 5, c * 130 + 115, r * 40 + 25))
              for r, row in enumerate(rows) for c, v in enumerate(row)]
    review = TableReview(tokens, grid)
    item, = review.document.findings[3, 1]
    assert item.kind == expected_kind and snippet in item.message
    assert review.pending_cells() == [(3, 1)]
    path = tmp_path / f"{label}_{total_text}.xlsx"
    export.save(review.document, str(path))
    with ZipFile(path) as book:
        comments = ET.fromstring(book.read("xl/comments1.xml"))
        assert snippet in "".join(comments.itertext())


def test_header_edit_syncs_incremental_total_validation(qapp, tmp_path):
    rows = (("项目", "凭证编号", "金额"), ("甲", "1234.00", "18.50"), ("合计", "1,254", "18.50"))
    dialog = merged_dialog(qapp, rows, ())
    try:
        assert not dialog._review.findings
        assert dialog._table.item(2, 1).data(SEVERITY_ROLE) is None

        # 表头仍为表头角色，将「凭证编号」改为「借方金额」后，工作台与 XLSX 必须同步报警。
        dialog._table.item(0, 1).setText("借方金额")
        assert dialog._table.item(2, 1).data(SEVERITY_ROLE) == Severity.WARNING
        assert "无法验算：合计值待核对" in dialog._table.item(2, 1).toolTip()
        path = tmp_path / "header_changed.xlsx"
        export.save(dialog._review.document, str(path))
        with ZipFile(path) as book:
            comments = ET.fromstring(book.read("xl/comments1.xml"))
            assert "无法验算：合计值待核对" in "".join(comments.itertext())

        # 反向改回「凭证编号」后，工作台与 XLSX 必须同步清除提示。
        dialog._table.item(0, 1).setText("凭证编号")
        assert not dialog._review.findings
        assert dialog._table.item(2, 1).data(SEVERITY_ROLE) is None
        export.save(dialog._review.document, str(path))
        with ZipFile(path) as book:
            assert "xl/comments1.xml" not in book.namelist()
    finally:
        dialog.close()


def test_unreadable_total_workbench_navigation(qapp):
    rows = (("项目", "金额"), ("甲", "1234.00"), ("乙", "20.00"), ("合计", "1,25O"))
    dialog = merged_dialog(qapp, rows, ())
    try:
        assert dialog._table.item(3, 1).data(SEVERITY_ROLE) == Severity.WARNING
        assert "无法验算：合计值待核对" in dialog._table.item(3, 1).toolTip()
        QTest.keyClick(dialog._table, Qt.Key_F8)
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (3, 1)
    finally:
        dialog.close()


# ---- P2 · Issue #221：XLSX 导出完成轻提示注明无表页 ----

def test_export_done_message_reports_empty_pages(tmp_path):
    dialog = _dialog(2)
    try:
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100.00")))
        # 第 2 页已完成 OCR 文字识别但无表格。
        dialog.apply_analysis((_tok("仅说明文字，无表格", 40, 120),), [], page=1, page_height=1000)
        plan = ExportPlan.evaluate(dialog._states, require_tables=True)
        assert plan.completed == (0, 1) and plan.table_pages == (0,) and plan.empty_pages == (1,)
        assert plan.export_done_message(1) == "已导出 1 页表格；第 2 页未检测到表"

        path = tmp_path / "one_table_one_empty.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast") as toast:
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
            assert toast.call_args.args[0] == "已导出 1 页表格；第 2 页未检测到表"
        with ZipFile(path) as book:
            assert book.read("xl/workbook.xml").decode().count("<sheet ") == 1

        # 全页有表时保持原简洁文案。
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200.00")))
        full_plan = ExportPlan.evaluate(dialog._states, require_tables=True)
        assert full_plan.export_done_message(1) == "已导出"
        assert full_plan.export_done_message(2) == "已导出 2 张表"
    finally:
        dialog.close()
