"""截图复用文档的分栏与分格，为表格和并排栏组生成预览。"""

from dataclasses import dataclass, replace

from PySide6.QtCore import QMimeData
from PySide6.QtWidgets import QApplication

from .analysis import _auto_regions, analyze_region, image_to_bgr, tokens_from_results
from .document import has_header, page_text
from .export import to_html, to_tsv
from .layout import ColumnGroup, PageLayout, TableBlock, build_page_layout
from .pages import ImagePage
from .review import TableReview


@dataclass(frozen=True)
class CaptureLayout:
    ordered: tuple
    page: PageLayout | None
    text: str

    @property
    def tables(self):
        return _table_blocks(self.page) if self.page else ()


def copy_capture_table(document, *, trim=False):
    data = QMimeData()
    text = to_tsv(document)
    data.setText(text.removesuffix("\r\n") if trim else text)
    data.setHtml(to_html(document, excel_clipboard=True))
    QApplication.clipboard().setMimeData(data)


def _table_blocks(page):
    return tuple(block for block in page.reading_order() if isinstance(block, TableBlock))


def _rows(block):
    if isinstance(block, TableBlock):
        for row in block.document.cells:
            yield [token.source for cell in row for token in cell.tokens]
    else:
        yield from block.lines


def _ordered(page, results):
    # 一个 OCR 框可能横跨多格。纯文本与原图定位都要保留整框，不能重复或按字面去重。
    items = {item.item_id: item for item in results}
    paragraph = 0
    for block in page.reading_order():
        for line, sources in enumerate(_rows(block)):
            for source in sources:
                item = items.pop(source.item_id, None)
                if item is not None:
                    yield replace(item, paragraph=paragraph, line=line)
            if not isinstance(block, TableBlock) and block.role != "body":
                paragraph += 1
        paragraph += 1


def _prose_line(text):
    # 窄栏中文常在十个字左右折行，不能依赖空格分词。放宽到十字时保留带编号的字段。
    letters = [c for c in text if c.isalpha()]
    cjk = sum(ord(c) >= 0x2E80 for c in letters)
    return (len(letters) >= 16 and len(text.split()) >= 4
            or cjk >= 12
            or cjk >= 10 and not any(c.isdigit() for c in text))


def _prose_columns(document):
    # 并排正文也有贯通的列缝和对齐的基线。每栏都以长句为主才退回分栏，
    # 允许段尾有短行，同时保留带表头或独立短字段列的长备注表。
    if has_header(document):
        return False
    for column in zip(*document.rows):
        lines = [text for text in column if text.strip()]
        long_lines = sum(map(_prose_line, lines))
        if long_lines < 2 or long_lines * 2 <= len(lines):
            return False
    return True


def _reviews(image, tokens, cancelled):
    reviews = []
    if len(tokens) >= 2:
        pixels = image_to_bgr(image)
        areas, source, masks = _auto_regions(pixels, tokens, fallback=False)
        for rect, projected in areas:
            if cancelled.is_set():
                return None
            result = analyze_region(pixels, tokens, rect, masks=masks, region_source=source,
                                    projected=projected, quick=True)
            grid = result.suggestion.selected.grid
            if grid.row_count < 2 or grid.column_count < 2:
                continue
            review = TableReview(result.tokens, grid, rect.topLeft().toTuple())
            if source == "borderless" and _prose_columns(review.document):
                continue
            occupied = [(r, c) for r, row in enumerate(review.document.rows)
                        for c, text in enumerate(row) if text.strip()]
            if len({r for r, _ in occupied}) >= 2 and len({c for _, c in occupied}) >= 2:
                reviews.append(review)
    return reviews


def capture_tables(image, results, cancelled):
    """贴图仅需分格；无表时跳过正文排版，也无需再生成一份全文。"""
    tokens = tokens_from_results(results, image)
    reviews = _reviews(image, tokens, cancelled)
    if not reviews or cancelled.is_set():
        return ()
    page = build_page_layout(ImagePage(image, results), image.size().toTuple(), tokens, reviews)
    return _table_blocks(page)


def capture_layout(image, results, cancelled):
    tokens = tokens_from_results(results, image)
    reviews = _reviews(image, tokens, cancelled)
    if reviews is None:
        return None
    page = build_page_layout(ImagePage(image, results), image.size().toTuple(), tokens, reviews)
    ordered = tuple(_ordered(page, results))
    if any(isinstance(block, (ColumnGroup, TableBlock)) for block in page.blocks):
        return CaptureLayout(ordered, page, page_text(page))
    return CaptureLayout(ordered, None, "")
