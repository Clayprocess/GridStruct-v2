"""只用合成单元格核对跨页映射和导出。"""

import pytest

from table import export
from table.continuation import assess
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
