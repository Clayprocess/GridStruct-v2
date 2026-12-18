"""只用合成单元格核对跨页映射和导出。"""

import pytest

from table import export
from table.continuation import assess
from table.headers import has_numeric_column
from table.model import CORRECTED, CellMerge, GridSpec, TableCell, TableDocument


def document(*rows, merges=()):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)), merges)
    return TableDocument(grid, tuple(tuple(TableCell(value) for value in row) for row in rows))


def test_missing_middle_column():
    first = document(("项目", "期初", "期末"), ("A", "100", "200"))
    page = document(("项目", "期末"), ("B", "300"), ("C", ""), merges=(CellMerge(1, 1, 3, 2),))
    corrected = TableCell("300", original_text="3OO", status=CORRECTED)
    page = page.with_cell(1, 1, corrected)
    combined = export.stack([first, page], True)
    assert combined.rows == first.rows + (("B", "", "300"), ("C", "", ""))
    assert combined.grid.merges == (CellMerge(2, 2, 4, 3),)
    assert combined.cell(2, 2) is corrected
    assert page.cell(1, 1) is corrected
    assert export.stack([first, page]).rows[2] == ("项目", "", "期末")


@pytest.mark.parametrize("header, labels, reason", [
    (("甲", "100", "200"), ("甲",), "表头"),
    (("项目", "期初", "期末"), ("项目", "期末", "期末"), "第 2 列"),
    (("项目", "期初", "期末"), ("B", "300"), "表头"),
    (("项目", "期初", "期末"), ("项目", "余额"), "第 2 列"),
    (("项目", "金额", "金额"), ("项目", "金额"), "重复"),
    (("项目", "期初", "期末"), ("项目", "项目"), "重复"),
    (("项目", "期初", "期末"), ("项目", ""), "第 2 列"),
    (("A", "100", "200"), ("A", "200"), "表头"),
    (("项目", "金额"), ("金额", "项目"), "第 1、2 列"),
    (("项目", "金额"), ("项目", "数量"), "第 2 列"),
    (("项目", "金额"), ("项目", "数量", "金额"), "3 列"),
])
def test_conflict_is_explicit(header, labels, reason):
    first = document(header)
    page = document(labels, ("B",) * len(labels))
    result = assess(first, page)
    assert reason in result.conflict
    assert not result.columns
    for remove in (False, True):
        with pytest.raises(ValueError, match=reason):
            export.stack((first, page), remove)
    assert first.rows == (header,) and page.rows == (labels, ("B",) * len(labels))


def test_merge_cannot_cross_missing_column():
    first = document(("项目", "期初", "期末"), ("A", "100", "200"))
    page = document(("项目", "期末"), ("合计", ""), merges=(CellMerge(1, 0, 2, 2),))
    assert "合并" in assess(first, page).conflict


def test_group_heading_is_not_an_individual_column():
    first = document(("项目", "金额", ""), ("A", "100", "200"), merges=(CellMerge(0, 1, 1, 3),))
    page = document(("项目", "金额"), ("B", "300"))
    assert "合并" in assess(first, page).conflict


def test_multiple_pages_keep_first_schema():
    first = document(("项目", "期初", "期末"), ("A", "100", "200"))
    page = document(("期末", "项目"), ("300", "B"))
    next_page = document(("项目", "期初"), ("C", "400"))
    last = document(("D", "500", "600"))
    assert export.stack([first, page, next_page, last], True).rows == (
        *first.rows, ("B", "", "300"), ("C", "400", ""), ("D", "500", "600")
    )
    with pytest.raises(ValueError, match="表头"):
        export.stack([first, page, document(("E", "700"))], True)


def test_headerless_data_with_same_amount():
    first = document(("A", "100"), ("B", "200"))
    page = document(("C", "100"), ("D", "400"))
    assert export.stack([first, page], True).rows == first.rows + page.rows


@pytest.mark.parametrize("tail", [(), (("北京", "李四"),)])
def test_headerless_subset_is_not_a_header(tail):
    first = document(("上海", "华东", "张三"), ("北京", "华北", "王五"))
    corrected = TableCell("张三", original_text="张叁", status=CORRECTED)
    page = document(("上海", "张叁"), *tail).with_cell(0, 1, corrected)
    assert "表头" in assess(first, page).conflict
    with pytest.raises(ValueError, match="表头"):
        export.stack([first, page], True)
    assert page.cell(0, 1) is corrected


@pytest.mark.parametrize("rows", [
    (("上海", "李四"),),
    (("上海", "李四"), ("北京", "王五")),
    (("上海", "张三"), ("北京", "王五")),
])
def test_headerless_text_rows_are_all_retained(rows):
    first = document(("上海", "张三"), ("苏州", "王五"))
    page = document(*rows)
    assert export.stack([first, page], True).rows == first.rows + rows


def test_lone_matching_row_is_never_removed():
    first = document(("项目", "期初", "期末"), ("A", "100", "200"))
    page = document(first.rows[0])
    assert export.stack([first, page], True).rows == first.rows + page.rows
    assert "表头" in assess(first, document(("项目", "期末"))).conflict


@pytest.mark.parametrize("first, page", [
    ((("项目", "金额"), ("A", "100")), (("部门", "负责人"), ("销售部", "李四"))),
    ((("项目", "期初", "期末"), ("A", "100", "200")), (("品名", "金额", "金额"), ("钢材", "10", "20"))),
    ((("项目", "期初", "期末"), ("A", "100", "200")), (("货物", "余量", "余量"), ("钢材", "10", "20"))),
    ((("品名", "金额", "金额"), ("A", "100", "200")), (("品名", "金额", "金额"), ("B", "10", "20"))),
])
def test_incompatible_equal_width_headers(first, page):
    result = assess(document(*first), document(*page))
    assert "表头" in result.conflict and "列" in result.conflict
    with pytest.raises(ValueError, match="表头"):
        export.stack([document(*first), document(*page)], True)


@pytest.mark.parametrize("earlier, later", [
    ("2024年", "2025年"), ("2024", "2025"), ("Q1", "Q2"), ("2025-11", "2025-12"),
    ("FY24", "FY25"), ("2025.11", "2025.12"),
])
def test_period_headers(earlier, later):
    first = document(("项目", earlier, later), ("A", "100", "200"), ("C", "120", "220"))
    reversed_page = document(("项目", later, earlier), ("B", "300", "400"), ("D", "320", "420"))
    with pytest.raises(ValueError, match="第 2、3 列表头"):
        export.stack([first, reversed_page], True)
    same = document(("项目", earlier, later), ("B", "400", "300"))
    assert export.stack([first, same], True).rows == (*first.rows, ("B", "400", "300"))
    subset = document(("项目", later), ("B", "300"))
    assert export.stack([first, subset], True).rows == (*first.rows, ("B", "", "300"))


@pytest.mark.parametrize("field", ["项目", "经营指标"])
def test_reordered_periods_with_missing_values(field):
    first = document((field, "2024", "2025"), ("A", "100", "200"))
    page = document((field, "2025", "2024"), ("B", "300", "-"), ("C", "-", "500"))
    assert "表头" in assess(first, page).conflict


@pytest.mark.parametrize("mark", ["-", "--", "—", "–", "%", "/", ".", ""])
def test_placeholders_do_not_make_a_header(mark):
    first = document(("上海", "华东", "张三"), ("深圳", "华南", mark))
    page = document(("上海", "张三"), ("北京", mark))
    assert not has_numeric_column(page)
    assert "表头" in assess(first, page).conflict
    assert export.stack([page, page], True).rows == page.rows * 2


def test_four_digit_value_alone_is_not_a_header():
    first = document(("上海", "2024"), ("北京", "200"))
    page = document(("上海", "2024"), ("深圳", "100"))
    assert export.stack([first, page], True).rows == first.rows + page.rows


def test_signed_amounts_are_still_numeric_evidence():
    assert has_numeric_column(document(("货物", "差额"), ("甲", "-100"), ("乙", "+1,200.00")))


def test_incremental_numeric_evidence_and_missing_column():
    from table.continuation import last_page_findings
    from table.review import TableReview

    first = document(("货物", "地域", "金额"), ("甲", "东", "100"))
    page = document(("货物", "金额"), ("乙", "200"), ("合计", "301"))
    review = TableReview((), page.grid)
    review.document = page
    review.check_continuation([first])
    assert review.findings == last_page_findings([first, page])
    review.edit(1, 1, "201")
    assert not review.findings
    review.edit(1, 1, "待补")
    assert not has_numeric_column(review.document)
    assert assess(first, review.document).conflict
    review.check_continuation([])
    assert review.findings == review.document.findings
    review.undo()
    review.check_continuation([first])
    assert has_numeric_column(review.document) and not review.findings
