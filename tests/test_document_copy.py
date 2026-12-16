"""按快照复制，不从界面表格或识别全文重新猜值。"""

from dataclasses import replace

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from ocr import OCRDocument, OCRResult
from table import ColumnGroup, PageLayout, TableBlock, TextBlock, build_page_layout
from table.analysis import tokens_from_results
from table.document import carry_edits, import_draft, page_text, same_structure, with_blocks
from table.export import to_html
from table.layout import Column
from table.model import CellMerge, GridSpec, Rect, TableCell, TableDocument
from table.pages import ImagePage
from table.review import TableReview


def table_page(rows, merges=()):
    grid = GridSpec((0, 50, 100), (0, 100, 200), merges)
    cells = tuple(tuple(TableCell(text) for text in row) for row in rows)
    rect = Rect(0, 0, 200, 100)
    table = TableBlock(rect, "region", (), TableDocument(grid, cells))
    return PageLayout("page", (), (200, 100), (table,), (), ())


def test_column_order_escape_heading_and_address():
    page = table_page((("Product", "Quantity"), ("A|B", "0003")))
    rect = page.blocks[0].rect
    left = TextBlock("heading", rect, (), "A*B")
    right = TextBlock("address", rect, (), "Road\\West\n# 2")
    header = ColumnGroup(rect, (Column(120, (left,)), Column(80, (right,))))
    page = replace(page, blocks=(header, *page.blocks))
    assert page_text(page, markdown=True) == (
        "# A\\*B\n\nRoad\\\\West  \n\\# 2\n\n| Product | Quantity |\n| --- | --- |\n| A\\|B | 0003 |")
    assert page_text(page) == "A*B\n\nRoad\\West\n# 2\n\nProduct\tQuantity\r\nA|B\t0003"


@pytest.mark.parametrize("rows,merges", [
    ((("Apple", "Pear"), ("Orange", "Plum")), ()),
    ((("01", "02"), ("03", "04")), ()),
    ((("Name", "Price"), ("A\nB", "5")), ()),
    ((("Name", "Price"), ("A & B", "")), (CellMerge(1, 0, 2, 2),)),
])
def test_no_fabricated_headers_or_spans(rows, merges):
    page = table_page(rows, merges)
    assert page_text(page, markdown=True) == to_html(page.blocks[0].document)


def test_unique_draft_anchor_and_changed_regions():
    records = tuple(OCRResult(QRect(0, y, 160, 20), text, .99)
                    for y, text in [(0, "Item title"), (100, "Sample"), (200, "Sample")])
    page = ImagePage(QImage(200, 300, QImage.Format_RGB32), records)
    tokens = tokens_from_results(records, page.image)
    layout = build_page_layout(page, (200, 300), tokens)
    doc = OCRDocument(records)
    doc.set_draft(doc.text().replace("title", "heading"))
    edited = import_draft(layout, doc)
    assert edited.blocks[0].text == "Item heading" and edited.blocks[0].edited
    assert edited.blocks[0].with_text("Item title") == layout.blocks[0]
    doc.set_draft(doc.text().replace("Sample", "Changed", 1))
    assert import_draft(layout, doc) is None
    review = TableReview(tokens[:1], GridSpec((0, 50), (0, 180)))
    changed = build_page_layout(page, (200, 300), tokens, (review,))
    assert not same_structure(layout, changed)
    assert carry_edits(changed, edited) is None
    assert import_draft(changed, doc) is None
    review.edit(0, 0, "Revised")
    fresh = build_page_layout(page, (200, 300), tokens, (review,))
    assert same_structure(changed, fresh)
    assert "Revised" in page_text(carry_edits(fresh, changed))
    assert "Revised" not in page_text(changed)
    assert with_blocks(layout, layout.reading_order()) == layout
