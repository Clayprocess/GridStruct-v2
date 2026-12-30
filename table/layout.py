"""按页冻结文档树。所有块坐标都是渲染后物理像素的半开区间。"""

from dataclasses import dataclass, replace

from .model import Rect, SourceSpan, TableDocument
from .review import partition_sources


@dataclass(frozen=True)
class TextBlock:
    role: str
    rect: Rect
    lines: tuple[tuple[SourceSpan, ...], ...]
    text: str
    original: str | None = None

    @property
    def edited(self):
        return self.original is not None

    def with_text(self, text):
        original = self.original if self.edited else self.text
        return replace(self, text=text, original=None if text == original else original)

    @property
    def sources(self):
        return tuple(source for line in self.lines for source in line)


@dataclass(frozen=True)
class TableBlock:
    rect: Rect
    region_id: str
    sources: tuple[SourceSpan, ...]
    document: TableDocument


@dataclass(frozen=True)
class Column:
    width: int
    blocks: tuple[TextBlock | TableBlock, ...]


@dataclass(frozen=True)
class ColumnGroup:
    rect: Rect
    columns: tuple[Column, ...]


def _revision(page, reviews, draft, engine_id=None, model_id=None):
    # 文件页未必有 OCRDocument.image，不能用空图的 image_key 判断是否过期。
    evidence = None if page.results is None else tuple(r.item_id for r in page.results)
    return (page.rotation, page.correction, page.stamp_removal, evidence,
            tuple((r.region_id, r.revision) for r in reviews), draft, engine_id, model_id)


@dataclass(frozen=True)
class PageLayout:
    page_id: str
    revision: tuple
    size_px: tuple[int, int]
    blocks: tuple[TextBlock | TableBlock | ColumnGroup, ...]
    pending_regions: tuple[str, ...]
    pending_sources: tuple[SourceSpan, ...]

    def is_current(self, page, reviews, *, draft=None, engine_id=None, model_id=None):
        return (self.page_id == page.page_id
                and self.revision == _revision(page, reviews, draft, engine_id, model_id))

    def reading_order(self):
        for block in self.blocks:
            if isinstance(block, ColumnGroup):
                for column in block.columns:
                    yield from column.blocks
            else:
                yield block


def _tables(reviews, known, included):
    tables, pending, used = [], [], set()
    # 不修改纯表格入口的独立校对结果。交叠的次选表留待核对，未占用部分仍作原文。
    for review in sorted(reviews, key=lambda r: r.document.source != "manual"):
        doc = review.document
        if doc.source == "fallback" and review.region_id != included:
            if review.can_undo:
                pending.append(review.region_id)
            continue
        x, y = review.origin
        rect = Rect(x, y, x + doc.grid.vertical_lines[-1], y + doc.grid.horizontal_lines[-1])
        sources = review.sources
        if any(s is None or s.item_id not in known or not 0 <= s.start < s.end <= known[s.item_id].end
               for s in sources):
            raise ValueError("表格证据不属于当前页")
        if used.intersection(sources) or any(
                max(rect.left, t.rect.left) < min(rect.right, t.rect.right)
                and max(rect.top, t.rect.top) < min(rect.bottom, t.rect.bottom) for t in tables):
            pending.append(review.region_id)
            continue
        used.update(sources)
        tables.append(TableBlock(rect, review.region_id, sources, doc))
    return tables, tuple(pending), used


def build_page_layout(page, size_px, tokens, reviews=(), *, draft=None, included=None,
                      engine_id=None, model_id=None):
    """调用方传本页分析得到的 tokens 和当前校对对象，不重新识别或填表。"""
    from .reading import arrange, is_vertical

    reviews = tuple(reviews)
    known = {t.source.item_id: t.source for t in tokens if t.source is not None}
    if len(known) != len(tokens):
        raise ValueError("原文来源缺失或重复")
    if page.results is not None and known != {
        r.item_id: SourceSpan(r.item_id, 0, len(r.text)) for r in page.results if r.text.strip()
    }:
        raise ValueError("文字证据不属于当前页")
    tables, pending, used = _tables(reviews, known, included)
    outside, shared = partition_sources(tokens, used)
    if shared:
        raise ValueError("表格证据重复")
    crossing = []
    for token in tokens:
        box = token.box
        if is_vertical(token) or any(
                t.rect.top <= box.center_y < t.rect.bottom
                and (box.left < t.rect.left < box.right or box.left < t.rect.right < box.right)
                for t in tables):
            crossing.append(token.source)
    blocks = arrange(outside, tables)
    return PageLayout(page.page_id, _revision(page, reviews, draft, engine_id, model_id),
                      size_px, blocks, pending, tuple(crossing))
