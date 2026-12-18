"""实际拖线、删列及合并后，导出格式仍属于原来的文字。"""

from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from table import export
from table.amounts import clean_excel_amount, excel_value
from table.dialog import AUDIT_FILTER
from table.excel import column_types, excel_cell
from table.model import CellMerge, GridSpec, Rect, TableCell, TableDocument, Token
from table.review import TableReview
from tools.check_table_clipboard import merged_dialog


def review_for(*texts):
    grid = GridSpec((0, 40), tuple(range(0, 100 * len(texts) + 1, 100)))
    tokens = tuple(Token(text, 1, Rect(i * 100 + 5, 5, i * 100 + 40, 25))
                   for i, text in enumerate(texts))
    return TableReview(tokens, grid)


def modes(review):
    return [cell.export_type for cell in review.document.cells[0]]


def assert_clip(doc, row, expected):
    types = column_types(doc)
    row %= doc.grid.row_count
    assert [excel_cell(cell, types[c])[0] for c, cell in enumerate(doc.cells[row])
            if not doc.grid.is_covered(row, c)] == expected
    markup = ET.fromstring(export.to_html(doc, excel_clipboard=True))
    cells = markup.findall("tr")[row].findall("td")
    assert len(cells) == len(expected)
    for td, value in zip(cells, expected):
        if isinstance(value, str):
            assert td.get("style") == r"mso-number-format:'\@'"
            assert td.text == value and not any(k.endswith("num") for k in td.keys())
        else:
            assert r"\@" not in td.get("style", "")


def test_drag_uses_text_boxes_and_history():
    review = review_for("1001", "2")
    review.set_export_type([(0, 0)], "text")
    before = review.document
    review.set_grid(before.grid.with_moved_line("v", 1, 160), final=False)
    review.set_grid(before.grid.with_moved_line("v", 1, 45))
    assert modes(review) == ["text", "auto"]
    assert_clip(review.document, 0, ["1001", 2])
    review.undo()
    assert review.document == before
    review.redo()
    assert modes(review) == ["text", "auto"]


def test_delete_then_recognize():
    review = review_for("1001", "3", "2")
    review.set_export_type([(0, 0)], "text")
    review.delete_sections("v", {1})
    review.replace_source(review._tokens, GridSpec((0, 40), (0, 45, 300)), (0, 0))
    assert modes(review) == ["text", "auto"]
    assert_clip(review.document, 0, ["1001", 2])


@pytest.mark.parametrize("removed", [0, 1])
@pytest.mark.parametrize("drag", [False, True])
def test_merge_override_replaces_old_modes(removed, drag):
    review = review_for("1001", "1002", "2")
    review.set_export_type([(0, 0), (0, 1)], "number")
    review.set_grid(review.document.grid.with_merge(CellMerge(0, 0, 1, 2)))
    review.set_export_type([(0, 0)], "text")
    if drag:
        review.set_grid(review.document.grid.with_moved_line("v", 2, 190))
    review.delete_sections("v", {removed})
    assert modes(review) == ["text", "auto"]
    assert_clip(review.document, 0, ["1002" if removed == 0 else "1001", 2])


@pytest.mark.parametrize("types", [("number", "text"), ("text", "number"), ("text", "auto"), ("number", "auto")])
def test_conflicting_types_survive_round_trip(types):
    review = review_for("1", "234")
    grid = review.document.grid
    for col, mode in enumerate(types):
        review.set_export_type([(0, col)], mode)
    review.set_grid(grid.with_merge(CellMerge(0, 0, 1, 2)))
    assert_clip(review.document, 0, ["1 234"])
    review.set_grid(grid)
    assert modes(review) == list(types)
    review.set_grid(grid.without_line("v", 1))
    assert_clip(review.document, 0, ["1 234"])
    review.set_grid(grid)
    assert modes(review) == list(types)


@pytest.mark.parametrize("mode", ["number", "text"])
def test_manual_edit_moves_with_its_type(mode):
    review = review_for("1001", "2")
    review.set_export_type([(0, 0)], mode)
    review.edit(0, 0, "1002")
    review.set_grid(review.document.grid.with_moved_line("v", 1, 45))
    assert review.document.rows == (("", "1002 2"),)
    assert modes(review) == ["auto", "text"]
    review.set_grid(review.document.grid.with_moved_line("v", 1, 100))
    assert modes(review) == [mode, "auto"]
    assert_clip(review.document, 0, ["1002" if mode == "text" else 1002, 2])


@pytest.mark.parametrize("raw", ["1, 234", "(1, 234)", "1 ,234", "（1 , 234）", "-1,\u202f234", "1\xa0,　234"])
def test_ambiguous_spacing(raw):
    assert excel_value(raw) is None and clean_excel_amount(raw) == raw
    doc = review_for(raw).document
    assert_clip(doc, 0, [raw])
    assert export.to_tsv(doc) == raw + "\r\n"


def titled(double):
    rows = [("明细表", "", "", "", "")]
    if double:
        rows.append(("会计科目", "年度", "年度", "凭证", "银行"))
    rows.extend([("科目代码", "本年度金额", "2025年发生额", "凭证日期", "银行账号"),
                 ("1001", "123.45", "2025", "20261217", "12345")])
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(6)), (CellMerge(0, 0, 1, 5),))
    return TableDocument(grid, tuple(tuple(TableCell(t, t) for t in row) for row in rows))


@pytest.mark.parametrize("double", [False, True])
def test_titled_header(double):
    doc = titled(double)
    assert column_types(doc) == ("text", "number", "number", "text", "text")
    assert_clip(doc, -1, ["1001", Decimal("123.45"), 2025, "20261217", "12345"])


def test_single_page_audit_filter(qapp, tmp_path):
    dialog = merged_dialog(qapp, (("项目", "金额"), ("甲", "100")), ())
    path = tmp_path / "single.xlsx"
    try:
        dialog._state.tokens = ()
        dialog._review.document = review_for("10", "100").document
        dialog._review.edit(0, 1, "125")
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), AUDIT_FILTER)), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
        with ZipFile(path) as book:
            comments = ET.fromstring(book.read("xl/comments1.xml"))
            assert "".join(comments.find(".//{*}comment[@ref='B1']").itertext()) == (
                "来源：第 1 页｜识别原值：100 → 修改为：125")
    finally:
        dialog.close()


def test_crop_translates_marks_and_drops_removed_content():
    review = review_for("1001", "1002", "2")
    review.set_export_type([(0, 0)], "number")
    review.set_export_type([(0, 1)], "text")
    translated = tuple(replace(token, box=Rect(token.box.left - 100, 5, token.box.right - 100, 25))
                       for token in review._tokens[1:])
    review.replace_source(translated, GridSpec((0, 40), (0, 45, 200)), (100, 0))
    assert modes(review) == ["text", "auto"]
    assert_clip(review.document, 0, ["1002", 2])
    review.undo()
    assert modes(review) == ["number", "text", "auto"]


def test_split_token_and_reset_merged_override():
    review = review_for("1001", "2")
    grid = review.document.grid
    review.set_export_type([(0, 0)], "text")
    review.set_grid(grid.with_line("v", 22))
    assert modes(review) == ["text", "text", "auto"]
    assert_clip(review.document, 0, ["10", "01", 2])
    review.set_grid(grid.with_merge(CellMerge(0, 0, 1, 2)))
    review.set_export_type([(0, 0)], "auto")
    review.set_grid(grid)
    assert modes(review) == ["auto", "auto"]
    assert_clip(review.document, 0, [1001, 2])


def test_numeric_year_header_beside_identifiers():
    doc = titled(False)
    headers = ("科目代码", "2025", "金额（元）", "金额发生日期", "借方银行账号")
    doc = replace(doc, cells=(tuple(TableCell(t, t) for t in headers), doc.cells[-1]),
                  grid=GridSpec((0, 1, 2), tuple(range(6))))
    assert_clip(doc, -1, ["1001", Decimal("123.45"), 2025, "20261217", "12345"])


def test_openpyxl_followup(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    drag = review_for("1001", "2")
    drag.set_export_type([(0, 0)], "text")
    drag.set_grid(drag.document.grid.with_moved_line("v", 1, 45))
    delete = review_for("1001", "3", "2")
    delete.set_export_type([(0, 0)], "text")
    delete.delete_sections("v", {1})
    delete.replace_source(delete._tokens, GridSpec((0, 40), (0, 45, 300)), (0, 0))
    merge = review_for("1001", "1002", "2")
    merge.set_export_type([(0, 0)], "number")
    merge.set_grid(merge.document.grid.with_merge(CellMerge(0, 0, 1, 2)))
    merge.set_export_type([(0, 0)], "text")
    merge.delete_sections("v", {1})
    amounts = review_for("1, 234", "(1, 234)", "1, 234.50", "1, 234, 567")
    changed = review_for("100")
    changed.edit(0, 0, "125")
    path = tmp_path / "check.xlsx"
    export.save([("拖线", drag.document), ("删列", delete.document), ("合并", merge.document),
                 ("空白", amounts.document), ("两行表头", titled(True)), ("校正", changed.document)],
                str(path), audit=True)
    book = openpyxl.load_workbook(path)
    for name in ("拖线", "删列", "合并"):
        code, amount = book[name][1]
        assert (code.value, code.data_type, code.number_format) == ("1001", "s", "@")
        assert (amount.value, amount.data_type) == (2, "n")
    assert [(c.value, c.data_type) for c in book["空白"][1]] == [
        ("1, 234", "s"), ("(1, 234)", "s"), (1234.5, "n"), (1234567, "n")]
    assert [c.value for c in book["两行表头"][4]] == ["1001", 123.45, 2025, "20261217", "12345"]
    assert book["校正"]["A1"].comment.text == "来源：第 1 页｜识别原值：100 → 修改为：125"


def test_two_level_header_with_year_and_group():
    rows = (("会计信息", "本年度金额", ""), ("科目代码", "2025", "2026"), ("1001", "20", "30"))
    grid = GridSpec((0, 1, 2, 3), (0, 1, 2, 3), (CellMerge(0, 1, 1, 3),))
    doc = TableDocument(grid, tuple(tuple(TableCell(text) for text in row) for row in rows))
    assert column_types(doc) == ("text", "number", "number")
    assert_clip(doc, 2, ["1001", 20, 30])


def test_merge_with_empty_does_not_change_number_override():
    review = review_for("2025")
    review.set_grid(GridSpec((0, 40), (0, 50, 100)))
    review.set_export_type([(0, 0)], "number")
    review.set_grid(review.document.grid.with_merge(CellMerge(0, 0, 1, 2)))
    assert_clip(review.document, 0, [2025])
