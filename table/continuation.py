"""跨页续表按当前工作表的首段定列，后续页不得改变已有列的含义。"""

from dataclasses import dataclass, replace

from .headers import COLUMN_FIELDS, PERIOD, has_numeric_column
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


def _column_label(value):
    return any(ch.isalpha() for ch in value) or bool(PERIOD.fullmatch(value))


def _same_unique_labels(header, labels):
    # 期间列中可能有缺报占位符。唯一列名整体换序足以阻止错列，但不足以删行。
    names = set(header)
    return len(names) == len(header) and names == set(labels) and all(map(_column_label, names))


def _header_evidence(document, labels):
    # 两张表要分别判断。相同的地名、人名甚至整行重复，都不能证明首行是表头。
    names = {label.casefold() for label in labels if label}
    if not all(map(_column_label, names)):
        return False
    known = names & COLUMN_FIELDS
    if "" in labels:
        # 横向合并的表头会留下空格，整列缺值本身不算表头证据。
        return bool(known and any(m.top == 0 and m.bottom == 1 for m in document.grid.merges))
    periods = {name for name in names if PERIOD.fullmatch(name)}
    if len(known) >= 2 or (known and periods):
        return True
    # 没有明确字段名时，多个四位数也可能都是金额，不能凭它们删除整行。
    if periods:
        return not any(period.isdigit() for period in periods) and has_numeric_column(document)
    return not any(ch.isdigit() for name in names for ch in name) and has_numeric_column(document)


def assess(first: TableDocument, page: TableDocument) -> Alignment:
    """columns 按本页列序记录输出列号。无法安全放置时只返回冲突原因。"""
    header, labels = _labels(first), _labels(page)
    width, count = len(header), len(labels)
    if count == width:
        both_headers = _header_evidence(first, header) and _header_evidence(page, labels)
        columns = tuple(range(width))
        if labels != header and (both_headers or _same_unique_labels(header, labels)):
            diff = "、".join(str(i) for i, (a, b) in enumerate(zip(header, labels), 1) if a != b)
            return Alignment(conflict=f"第 {diff} 列表头与首表不符")
        if not both_headers:
            return Alignment(columns)
        seen = set()
        for i, name in enumerate(labels, 1):
            if name and name in seen:
                return Alignment(conflict=f"第 {i} 列表头重复，无法唯一匹配")
            seen.add(name)
        repeated = (first.grid.row_count > 1 and page.grid.row_count > 1
                    and not _tall_header(first) and not _tall_header(page))
        return Alignment(columns, repeated)

    size = f"首表 {width} 列，本页 {count} 列"
    if count > width:
        extra = "、".join(str(i) for i, label in enumerate(labels, 1) if label not in header)
        detail = f"第 {extra} 列表头与首表不符" if extra else f"多出 {count - width} 列"
        return Alignment(conflict=f"{size}，{detail}")
    if any(m.top == 0 for doc in (first, page) for m in doc.grid.merges):
        return Alignment(conflict=f"{size}，合并表头无法逐列匹配")
    if not all(_column_label(value) for value in header if value):
        return Alignment(conflict=f"{size}，首表首行含数值，无法确认表头")
    columns = []
    for i, label in enumerate(labels, 1):
        # 仅凭两页首行恰巧出现同一个数值，不能判定它是列名。
        if not _column_label(label) or label not in header:
            return Alignment(conflict=f"{size}，第 {i} 列没有可匹配的表头")
        if labels.count(label) > 1 or header.count(label) > 1:
            return Alignment(conflict=f"{size}，第 {i} 列表头重复，无法唯一匹配")
        columns.append(header.index(label))
    if (first.grid.row_count == 1 or page.grid.row_count == 1
            or not _header_evidence(first, header) or not _header_evidence(page, labels)):
        return Alignment(conflict=f"{size}，无法确认双方首行都是表头")
    for merge in page.grid.merges:
        # 横向合并必须仍占连续、同序的列，否则会吞掉补空列或错置锚点。
        span = columns[merge.left:merge.right]
        if span != list(range(span[0], span[0] + len(span))):
            return Alignment(conflict=f"{size}，第 {merge.left + 1} 列起的合并单元格无法对齐")
    return Alignment(tuple(columns), repeated=True)


def stack(documents, remove_repeated_headers=False):
    """只返回一张表。不能安全续接时抛出错误，工作台先用 assess 分表。"""
    first = documents[0]
    width = first.grid.column_count
    cells = list(first.cells)
    merges = list(first.grid.merges)
    page_starts = []
    for page in documents[1:]:
        alignment = assess(first, page)
        if alignment.conflict:
            raise ValueError(alignment.conflict)
        columns = alignment.columns
        skip = int(remove_repeated_headers and alignment.repeated)
        page_starts.append((len(cells), bool(skip)))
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
    return TableDocument(grid, tuple(cells), page_starts=tuple(page_starts))


def last_page_findings(documents):
    """把输出工作表中的验算结果映回当前页，原页表头的识别待核仍保留。"""
    page = documents[-1]
    sheet = stack(documents, remove_repeated_headers=True)
    columns = {dest: src for src, dest in enumerate(assess(documents[0], page).columns)}
    start, skipped = sheet.page_starts[-1]
    local = {pos: items for pos, items in page.findings.items() if pos[0] == 0} if skipped else {}
    for (r, c), items in sheet.findings.items():
        if r >= start and c in columns:
            pos = (r - start + int(skipped), columns[c])
            local[pos] = tuple(replace(item, location=pos) for item in items)
    return dict(sorted(local.items()))
