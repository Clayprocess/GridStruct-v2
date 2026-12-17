"""跨页续表按当前工作表的首段定列，后续页不得改变已有列的含义。"""

from dataclasses import dataclass

from .headers import has_header
from .model import CellMerge, GridSpec, TableCell, TableDocument


@dataclass(frozen=True)
class Alignment:
    columns: tuple[int, ...] = ()
    repeated: bool = False
    conflict: str = ""


def _labels(document):
    return tuple(cell.text.strip() for cell in document.cells[0])


def _tall_header(document):
    return any(m.top == 0 and m.bottom > 1 for m in document.grid.merges)


def _text_label(value):
    return any(ch.isalpha() for ch in value)


def _header_conflict(header, labels, page):
    if header == labels:
        return False
    # 续页可能直接从数据行开始，金额或编号碰巧相同不能作为表头冲突的证据。
    shared = set(header) & set(labels)
    return has_header(page) or (any(map(_text_label, shared)) and (
        sorted(header) == sorted(labels) or all(_text_label(value) for value in header if value)
    ))


def assess(first: TableDocument, page: TableDocument) -> Alignment:
    """columns 按本页列序记录输出列号。无法安全放置时只返回冲突原因。"""
    header, labels = _labels(first), _labels(page)
    width, count = len(header), len(labels)
    if count == width:
        if _header_conflict(header, labels, page):
            diff = "、".join(str(i) for i, (a, b) in enumerate(zip(header, labels), 1) if a != b)
            return Alignment(conflict=f"第 {diff} 列表头与首表不符")
        repeated = (labels == header and any(header) and page.grid.row_count > 1
                    and not _tall_header(first) and not _tall_header(page))
        return Alignment(tuple(range(width)), repeated)

    size = f"首表 {width} 列，本页 {count} 列"
    if count > width:
        extra = "、".join(str(i) for i, label in enumerate(labels, 1) if label not in header)
        detail = f"第 {extra} 列表头与首表不符" if extra else f"多出 {count - width} 列"
        return Alignment(conflict=f"{size}，{detail}")
    if any(m.top == 0 for doc in (first, page) for m in doc.grid.merges):
        return Alignment(conflict=f"{size}，合并表头无法逐列匹配")
    if not all(_text_label(value) for value in header if value):
        return Alignment(conflict=f"{size}，首表首行含数值，无法确认表头")
    columns = []
    for i, label in enumerate(labels, 1):
        # 仅凭两页首行恰巧出现同一个数值，不能判定它是列名。
        if not _text_label(label) or label not in header:
            return Alignment(conflict=f"{size}，第 {i} 列没有可匹配的表头")
        if labels.count(label) > 1 or header.count(label) > 1:
            return Alignment(conflict=f"{size}，第 {i} 列表头重复，无法唯一匹配")
        columns.append(header.index(label))
    for merge in page.grid.merges:
        # 横向合并必须仍占连续、同序的列，否则会吞掉补空列或错置锚点。
        span = columns[merge.left:merge.right]
        if span != list(range(span[0], span[0] + len(span))):
            return Alignment(conflict=f"{size}，第 {merge.left + 1} 列起的合并单元格无法对齐")
    return Alignment(tuple(columns), page.grid.row_count > 1)


def stack(documents, remove_repeated_headers=False):
    """只返回一张表。不能安全续接时抛出错误，工作台先用 assess 分表。"""
    first = documents[0]
    width = first.grid.column_count
    cells = list(first.cells)
    merges = list(first.grid.merges)
    for page in documents[1:]:
        alignment = assess(first, page)
        if alignment.conflict:
            raise ValueError(alignment.conflict)
        columns = alignment.columns
        skip = int(remove_repeated_headers and alignment.repeated)
        offset = len(cells) - skip
        if len(columns) == width:
            cells.extend(page.cells[skip:])
        else:
            for row in page.cells[skip:]:
                output = [TableCell()] * width
                for column, cell in zip(columns, row):
                    output[column] = cell
                cells.append(tuple(output))
        merges.extend(CellMerge(m.top + offset, columns[m.left], m.bottom + offset, columns[m.right - 1] + 1)
                      for m in page.grid.merges if m.top >= skip)
    # 合成表只用于输出，网格线取行列序号即可。
    grid = GridSpec(tuple(range(len(cells) + 1)), tuple(range(width + 1)), tuple(merges))
    return TableDocument(grid, tuple(cells))
