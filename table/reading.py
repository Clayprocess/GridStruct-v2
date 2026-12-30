"""先分离局部抬头、跨栏内容，再在带内找栏。表格是不可拆的排版单元。"""

from statistics import median

from .layout import Column, ColumnGroup, TableBlock, TextBlock
from .model import Rect, Token
from .review import visual_rows


def _rect(item):
    return item.box if isinstance(item, Token) else item.rect


def _bounds(items):
    boxes = [_rect(item) for item in items]
    return Rect(min(b.left for b in boxes), min(b.top for b in boxes),
                max(b.right for b in boxes), max(b.bottom for b in boxes))


def _text(rows, role):
    lines = tuple(tuple(t.source for t in row) for row in rows)
    values = [" ".join(t.text.strip() for t in row) for row in rows]
    text = values[0]
    for line in values[1:]:
        if role != "body":
            text += "\n"
        elif text[-1] != "-" and text[-1].isascii() and line[0].isascii():
            text += " "
        text += line
    return TextBlock(role, _bounds([t for row in rows for t in row]), lines, text)


def _paragraphs(tokens, role="body"):
    rows = visual_rows(tokens)
    if not rows:
        return
    if role != "body":
        yield _text(rows, role)
        return
    width = _bounds(tokens).width
    paragraph = []
    for row in rows:
        box = _bounds(row)
        if paragraph:
            prev = _bounds(paragraph[-1])
            h = min(box.height, prev.height)
            if (box.top - prev.bottom > .8 * h or abs(prev.left - box.left) > h
                    or prev.width < width * .72 or max(box.height, prev.height) > 1.6 * h):
                yield _text(paragraph, role)
                paragraph = []
        paragraph.append(row)
    yield _text(paragraph, role)


def _flow(items):
    tokens = []
    for item in sorted(items, key=lambda t: _rect(t).top):
        if isinstance(item, TableBlock):
            yield from _paragraphs(tokens)
            tokens = []
            yield item
        else:
            tokens.append(item)
    yield from _paragraphs(tokens)


def _group(columns):
    blocks = [b for column in columns for b in column]
    return ColumnGroup(_bounds(blocks), tuple(Column(_bounds(c).width, tuple(c)) for c in columns))


def _letterhead(items, h):
    # 只在页首大字右侧出现密集小字时识别抬头。旁注可与下方长地址横向重叠。
    first = _rect(items[0]).top
    top = [t for t in items if isinstance(t, Token) and t.box.top < first + 3 * h]
    center = _bounds(items).center_x
    large = [t for t in top if t.box.left < center and t.box.height >= 1.6 * h
             and t.box.width > t.box.height]
    if not large:
        return None, items
    title = _bounds(large)
    right = [t for t in top if t.box.left >= title.right and t.box.height < 1.6 * h
             and title.top <= t.box.center_y <= title.bottom]
    if not right:
        return None, items
    start = min(right, key=lambda t: t.box.left)
    address = []
    for t in items:
        if not isinstance(t, Token) or abs(t.box.left - start.box.left) > h:
            continue
        if address and t.box.top - address[-1].box.bottom > 1.35 * h:
            break
        address.append(t)
    if len(address) < 3:
        return None, items
    bottom = max(title.bottom, address[-1].box.bottom)
    names = [t for t in items if isinstance(t, Token) and t.box.left < start.box.left - h
             and t.box.bottom <= bottom and t.box.right <= start.box.left]
    notes = [t for t in top if t.box.left > start.box.left + h and t.box.top < start.box.top]
    columns = [list(_paragraphs(names, "heading")), list(_paragraphs(address, "address"))]
    if notes:
        columns.append(list(_paragraphs(notes, "aside")))
    consumed = {t.source for t in (*names, *address, *notes)}
    return _group(columns), [t for t in items if not isinstance(t, Token) or t.source not in consumed]


def _band(items, h):
    # 只在本带内投影，避免页首留白把下方收件人提前到地址前。
    columns = []
    edge = 0
    for item in sorted(items, key=lambda t: _rect(t).left):
        rect = _rect(item)
        if not columns or rect.left - edge > 1.25 * h:
            columns.append([item])
            edge = rect.right
        else:
            columns[-1].append(item)
            edge = max(edge, rect.right)
    if len(columns) == 1:
        yield from _flow(items)
    elif all(isinstance(t, Token) for t in items) and (
            median(t.box.width for t in items) < 6 * h and (len(columns) > 2 or min(map(len, columns)) == 1)
            or max(_bounds(c).top for c in columns) >= min(_bounds(c).bottom for c in columns)):
        # 无竖线的短字段按基线逐行留作原文，避免把多行标签提前读完才读数值。
        for row in visual_rows(items):
            yield _text([row], "body")
    else:
        yield _group([list(_flow(column)) for column in columns])


def _bands(items, h):
    if not items:
        return
    width = _bounds(items).width
    band = []
    bottom = 0
    for i, item in enumerate(items):
        rect = _rect(item)
        wide = rect.width >= .65 * width
        isolated = (rect.top >= bottom and
                    (i + 1 == len(items) or _rect(items[i + 1]).top >= rect.bottom))
        heading = isinstance(item, Token) and rect.height > 1.5 * h and isolated
        spanning = wide and isolated and isinstance(item, TableBlock)
        starts_columns = (i + 1 < len(items) and _rect(items[i + 1]).top < rect.bottom
                          and rect.top >= bottom and not wide)
        ends_columns = wide and isolated and band and _rect(band[-1]).width < .65 * width
        if band and (rect.top - bottom > 1.35 * h or heading or spanning or ends_columns
                     or starts_columns and _rect(band[-1]).width >= .65 * width):
            yield from _band(band, h)
            band = []
        if spanning:
            yield item
        elif heading:
            yield _text([[item]], "heading")
        else:
            band.append(item)
        bottom = max(bottom, rect.bottom)
    if band:
        yield from _band(band, h)


def is_vertical(token):
    # PDF 文字层按墨迹给框，单个窄字形的高宽比无法说明排版方向。
    return token.box.height > 3 * token.box.width and len(token.text.strip()) > 1


def arrange(tokens, tables):
    notes = [t for t in tokens if is_vertical(t)]
    horizontal = [t for t in tokens if not is_vertical(t)]
    items = sorted([*horizontal, *tables], key=lambda t: (_rect(t).top, _rect(t).left))
    blocks = []
    if items:
        h = median(t.box.height for t in horizontal) if horizontal else min(t.rect.height for t in tables)
        header, items = _letterhead(items, h)
        if header:
            blocks.append(header)
        blocks.extend(_bands(items, h))
    blocks.extend(_text([[t]], "aside") for t in sorted(notes, key=lambda t: t.box.top))
    if len(notes) > len(horizontal):
        blocks.sort(key=lambda b: (b.rect.top, b.rect.left))
    return tuple(blocks)
