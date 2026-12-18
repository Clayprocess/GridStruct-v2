"""原图坐标、校对历史和导出格式的可逆性。"""

import csv
from io import StringIO
from itertools import pairwise, product
from xml.etree import ElementTree

from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule
import pytest

from table.amounts import preview_amount
from table.export import stack, to_html, to_tsv
from table.model import (
    CONFIRMED,
    CORRECTED,
    MIN_CELL_SIZE,
    PENDING,
    CellMerge,
    GridSpec,
    Rect,
    TableCell,
    Token,
)
from table.review import TableReview, build_document, split_at_columns


def check_topology(grid, height, width):
    for lines, size in ((grid.horizontal_lines, height), (grid.vertical_lines, width)):
        assert lines[0] == 0 and lines[-1] == size
        assert all(a < b for a, b in pairwise(lines))
    occupied = set()
    for m in grid.merges:
        assert 0 <= m.top < m.bottom <= grid.row_count
        assert 0 <= m.left < m.right <= grid.column_count
        cells = set(product(range(m.top, m.bottom), range(m.left, m.right)))
        assert len(cells) > 1 and occupied.isdisjoint(cells)
        assert all(grid.anchor(*cell) == (m.top, m.left) for cell in cells)
        occupied.update(cells)


@st.composite
def grids(draw):
    def axis():
        end = draw(st.integers(40, 600))
        inner = draw(st.sets(st.integers(1, end // 5 - 1), min_size=1, max_size=5))
        return (0, *(5 * i for i in sorted(inner)), end)

    rows, cols = axis(), axis()
    grid = GridSpec(rows, cols)
    for r in range(grid.row_count):
        if draw(st.booleans()):
            grid = grid.with_merge(CellMerge(r, 0, r + 1, draw(st.integers(2, grid.column_count))))
    return grid


operation = st.tuples(
    st.sampled_from(["add", "move", "delete", "merge", "split", "compact"]),
    st.sampled_from(["h", "v"]),
    st.integers(0, 600),
    st.integers(0, 600),
)


@given(grids(), st.lists(operation, min_size=1, max_size=20))
@example(
    GridSpec((0, 40), (0, 20, 40), (CellMerge(0, 0, 1, 2),)),
    [("add", "h", 1, 0), ("compact", "v", 0, 0), ("delete", "v", 1, 0)],
)
def test_grid_operations(grid, operations):
    height, width = grid.horizontal_lines[-1], grid.vertical_lines[-1]
    for op, axis, a, b in operations:
        lines = grid.lines(axis)
        row, col = a % grid.row_count, b % grid.column_count
        if op == "add":
            pos = a % lines[-1]
            if pos not in lines:
                grid = grid.with_line(axis, pos)
        elif op in ("move", "delete") and len(lines) > 2:
            i = 1 + a % (len(lines) - 2)
            if op == "move":
                pos = lines[i - 1] + 1 + b % (lines[i + 1] - lines[i - 1] - 1)
                grid = grid.with_moved_line(axis, i, pos)
            else:
                grid = grid.without_line(axis, i)
        elif op == "merge" and (row or col):
            grid = grid.with_merge(CellMerge(0, 0, row + 1, col + 1))
        elif op == "split":
            grid = grid.without_merges({(row, col)})
        elif op == "compact":
            grid = grid.compact()
        check_topology(grid, height, width)
        compact = grid.compact()
        assert compact.compact() == compact
        check_topology(compact, height, width)
        for lines in (compact.horizontal_lines, compact.vertical_lines):
            assert all(b - a >= MIN_CELL_SIZE for a, b in pairwise(lines))


@st.composite
def words(draw):
    text = draw(st.text("甲乙AB09", min_size=1, max_size=12))
    centers = sorted(draw(st.lists(st.integers(1, 99), min_size=len(text), max_size=len(text))))
    chars = []
    for c, x in zip(text, centers):
        radius = draw(st.integers(1, min(x, 100 - x)))
        chars.append((c, x - radius, x + radius))
    if draw(st.booleans()):
        text = " ".join(text)
    return Token(
        text,
        draw(st.sampled_from([0.4, 0.99])),
        Rect(0, 0, 100, 20),
        tuple(chars) if draw(st.booleans()) else (),
    )


@given(words(), st.integers(5, 85), st.booleans())
@example(
    Token("ABC", 0.99, Rect(0, 0, 100, 20), (("A", 0, 10), ("B", 20, 88), ("C", 55, 57))), 55, False
)
@example(Token("AB", 0.5, Rect(0, 0, 100, 20), (("A", 70, 80), ("B", 80, 90))), 49, False)
@example(Token("甲乙", 0.5, Rect(0, 0, 100, 20), (("甲", 20, 40), ("乙", 45, 55))), 50, False)
@example(Token("0123456789", 0.5, Rect(0, 0, 100, 20)), 40, True)
def test_column_ownership(token, cut, merged):
    grid = GridSpec((0, 20), (0, cut, cut + 10, 100), (CellMerge(0, 0, 1, 2),) if merged else ())
    parts = split_at_columns(token, grid)
    assert "".join("".join(p.text.split()) for p in parts) == "".join(token.text.split())
    owners = [grid.anchor(*grid.cell_at(p.box.center_x, p.box.center_y)) for p in parts]
    assert owners == sorted(set(owners))

    def expected(x):
        if x >= cut + 10:
            return (0, 2)
        return (0, 0 if merged or x < cut else 1)

    actual = [(c, owner) for part, owner in zip(parts, owners) for c in part.text if c != " "]
    if token.chars:
        # 字中心由生成器给出，不从切分后的框反推。
        assert actual == [(c, expected((a + b) / 2)) for c, a, b in token.chars]
    else:
        for owner, part in zip(owners, parts):
            assert part.chars
            assert all(expected((a + b) / 2) == owner for _, a, b in part.chars)


@given(st.integers(1, 9), st.booleans())
@example(4, True)
def test_equal_width_without_character_boxes(count, merged):
    # 每个数字独占十像素，列线位于字间，预期直接由原文切片给出。
    text = "0123456789"
    grid = GridSpec((0, 20), (0, count * 10, 100), (CellMerge(0, 0, 1, 2),) if merged else ())
    token = Token(text, 0.5, Rect(0, 0, 100, 20))
    expected = (text, "") if merged else (text[:count], text[count:])
    assert build_document([token], grid).rows == (expected,)


@given(st.lists(grids(), min_size=1, max_size=3))
@example([GridSpec((0, 20, 40), (0, 20, 40), (CellMerge(0, 0, 2, 2),)), GridSpec((0, 40), (0, 40))])
def test_stacked_export(specs):
    docs = [
        build_document([Token(f"<第{i}页>\t文本", 0.9, Rect(0, 0, 4, 4))], grid)
        for i, grid in enumerate(specs)
    ]
    width = specs[0].column_count
    if any(g.column_count != width for g in specs):
        # 随机页没有可匹配的表头，不能再要求直接靠左补空。
        with pytest.raises(ValueError, match="列"):
            stack(docs)
    else:
        combined = stack(docs)
        check_topology(combined.grid, sum(g.row_count for g in specs), width)
        assert combined.rows == tuple(row for d in docs for row in d.rows)
        assert len(combined.grid.merges) == sum(len(g.merges) for g in specs)
        docs.append(combined)
    for doc in docs:
        table = ElementTree.fromstring(to_html(doc))
        cells = table.findall("./tr/td")
        assert (
            sum(int(td.get("rowspan", 1)) * int(td.get("colspan", 1)) for td in cells)
            == doc.grid.row_count * doc.grid.column_count
        )
        assert [td.text or "" for td in cells] == [
            text
            for r, row in enumerate(doc.rows)
            for c, text in enumerate(row)
            if not doc.grid.is_covered(r, c)
        ]
        assert tuple(map(tuple, csv.reader(StringIO(to_tsv(doc)), delimiter="\t"))) == doc.rows


@given(st.one_of(st.text("0123456789., ’'−-+()\u202f", max_size=24), st.text(max_size=24)))
@example("001234")
@example("1.234")
@example("(1.234,56)")
@example("1000")
def test_amount_lossless(raw):
    p = preview_amount(raw)
    assert p.before == raw
    if p.status == "changed":
        again = preview_amount(p.after)
        assert p.after != raw and again.after == p.after
        if again.status == "ambiguous":
            # 一个分隔符后恰有三位时，千分位和小数含义冲突。
            number = p.after.strip("()+-−")
            assert number[-4] in ",." and number[:-4].isdigit() and number[-3:].isdigit()
        else:
            assert again.status == "unchanged"
        assert list(filter(str.isdigit, p.after)) == list(filter(str.isdigit, raw))
    else:
        assert p.status in ("unchanged", "ambiguous", "skipped") and p.after == raw


@given(st.integers(1, 999), st.integers(0, 999))
@example(1, 234)
def test_amount_protection(prefix, tail):
    assert preview_amount(f"0{prefix}{tail}").status == "skipped"
    for sep in ".,":
        assert preview_amount(f"{prefix}{sep}{tail:03}").status == "ambiguous"
    raw = f"{prefix}.{tail:03},56"
    converted = preview_amount(raw)
    assert (converted.status, converted.after) == ("changed", f"{prefix},{tail:03}.56")
    assert preview_amount(converted.after).status == "unchanged"


@pytest.mark.parametrize("raw", ["1000", "10000", "100000", "-1000", "(1000)", "1 000", "1,000,000"])
def test_integer_preview_status_is_idempotent(raw):
    assert preview_amount(preview_amount(raw).after).status == "unchanged"


def page(offset):
    # 原图中五笔金额相距 20 像素，外框每次只看三笔。以原图序号追踪校对。
    return tuple(
        Token(f"{1000 + i},56", 0.5, Rect(x + 4, 5, x + 16, 15))
        for i, x in zip(range(offset, offset + 3), (0, 20, 40))
    )


def layout(line=20, merged=False):
    return GridSpec((0, 20), (0, line, 40, 60), (CellMerge(0, 0, 1, 2),) if merged else ())


line_positions = st.integers(17, 23)
columns = st.integers(0, 2)


class TableReviewMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.review = TableReview(page(0), layout())
        self.corrections = {}
        self.committed = self.snapshot(), {}
        self.past, self.future = [], []

    def snapshot(self):
        return self.review.document, self.review._tokens, self.review.origin

    def record(self):
        now = self.snapshot()
        if now != self.committed[0]:
            self.past.append(self.committed)
            self.future.clear()
            self.committed = now, self.corrections.copy()

    def restore(self, entry):
        self.committed = entry
        assert self.snapshot() == entry[0]
        self.corrections = entry[1].copy()

    @property
    def offset(self):
        return self.review.origin[0] // 20

    @rule(line=line_positions, merged=st.booleans())
    def preview(self, line, merged):
        grid = layout(line, merged)
        self.review.set_grid(grid, final=False)
        assert self.review.document.grid == grid

    @rule(line=line_positions, merged=st.booleans())
    def commit(self, line, merged):
        grid = layout(line, merged)
        self.review.set_grid(grid)
        assert self.review.document.grid == grid
        self.record()

    @rule()
    def cancel(self):
        self.review.cancel_grid_preview()
        assert self.snapshot() == self.committed[0]

    # Hypothesis 6.100 会在每次筛选规则时重新解析匿名函数源码。
    def separate_cells(self):
        return not self.review.document.grid.merges

    @precondition(separate_cells)
    @rule(column=columns, text=st.sampled_from(["人工", "复核", ""]))
    def edit(self, column, text):
        self.record()
        self.review.edit(0, column, text)
        self.corrections[self.offset + column] = text, CORRECTED
        self.record()

    @precondition(separate_cells)
    @rule()
    def amounts(self):
        self.record()
        changes = []
        for col, value in enumerate(self.review.document.rows[0]):
            preview = preview_amount(value)
            if preview.status == "changed":
                status = self.review.document.cell(0, col).status
                changes.append((0, col, preview.after))
                self.corrections[self.offset + col] = (
                    preview.after,
                    status if status == PENDING else CORRECTED,
                )
        self.review.edit_many(changes)
        self.record()

    @precondition(separate_cells)
    @rule(column=columns)
    def confirm(self, column):
        self.record()
        cell = self.review.document.cell(0, column)
        assert self.review.confirm(0, column) == (cell.status == PENDING)
        if cell.status == PENDING:
            self.corrections[self.offset + column] = cell.text, CONFIRMED
        self.record()

    @rule(offset=st.integers(0, 2))
    def shift(self, offset):
        self.record()
        self.review.replace_source(page(offset), layout(), (20 * offset, 0))
        assert self.review.origin == (20 * offset, 0)
        self.corrections = {k: v for k, v in self.corrections.items() if offset <= k < offset + 3}
        self.record()

    def undo_available(self):
        return bool(self.past) or self.snapshot() != self.committed[0]

    @precondition(undo_available)
    @rule()
    def undo(self):
        self.record()
        self.review.undo()
        self.future.append(self.committed)
        self.restore(self.past.pop())

    @rule()
    def redo(self):
        self.record()
        self.review.redo()
        if self.future:
            self.past.append(self.committed)
            self.restore(self.future.pop())
        assert self.snapshot() == self.committed[0]

    @invariant()
    def consistent(self):
        doc, tokens, _ = self.snapshot()
        check_topology(doc.grid, 20, 60)
        assert tokens == page(self.offset)
        assert [entry[:3] for entry in self.review._undo] == [snap for snap, _ in self.past]
        assert [entry[:3] for entry in self.review._redo] == [snap for snap, _ in self.future]
        expected = [
            self.corrections.get(self.offset + col, (token.text, PENDING))
            for col, token in enumerate(tokens)
        ]
        if doc.grid.merges:
            assert doc.cell(0, 1) == TableCell()
            assert doc.cell(0, 0).text.split() == [s for s, _ in expected[:2] if s]
            assert doc.cell(0, 2).text == expected[2][0]
        else:
            assert [(c.text, c.status) for c in doc.cells[0]] == expected

    def teardown(self):
        self.cancel()
        count = len(self.past)
        for _ in range(count):
            self.undo()
        for _ in range(count):
            self.redo()
        self.consistent()


TestTableReview = TableReviewMachine.TestCase


@given(line_positions, st.integers(0, 2), st.booleans())
@example(17, 1, True)
@example(23, 2, False)
def test_interrupted_drag_and_crop(line, offset, cancel):
    review = TableReview(page(0), layout())
    review.edit(0, 0, "已校")
    before = review.document
    review.set_grid(layout(line, True), final=False)
    if cancel:
        review.cancel_grid_preview()
        assert review.document == before
    review.set_grid(layout(line), final=False)
    preview = review.document
    review.edit_many([(0, 1, "1,001.56")])
    edited = review.document
    assert edited.cell(0, 1).status == PENDING
    review.replace_source(page(offset), layout(), (20 * offset, 0))
    cropped = review.document
    assert ("已校" in cropped.rows[0]) == (offset == 0)
    assert ("1,001.56" in cropped.rows[0]) == (offset <= 1)
    if cropped != edited:
        review.undo()
        assert (review.document, review._tokens, review.origin) == (edited, page(0), (0, 0))
    review.undo()
    assert review.document == preview
    review.redo()
    assert review.document == edited
    review.set_grid(layout(21))
    assert review.document.rows == (("已校", "1,001.56", "1002,56"),)


@given(st.lists(st.integers(5, 95), min_size=1, max_size=8), st.booleans(), st.booleans())
@example([69, 30, 49], True, True)
@example([30, 90, 49], False, False)
def test_regrid_does_not_resurrect_original(cuts, edit, positioned):
    chars = tuple((c, 10 * i + 10, 10 * i + 18) for i, c in enumerate("0001某单位"))
    token = Token("0001 某单位", 0.5, Rect(8, 5, 88, 25), chars if positioned else ())
    review = TableReview([token], GridSpec((0, 30), (0, 49, 100)))
    left, right = review.document.rows[0]
    if edit:
        left = "人工"
        review.edit(0, 0, left)
    else:
        assert review.confirm(0, 0)
    for cut in cuts:
        grid = GridSpec((0, 30), (0, cut, 100))
        for target in (grid.with_merge(CellMerge(0, 0, 1, 2)), grid):
            review.set_grid(target)
            assert "".join(review.document.rows[0]).replace(" ", "") == (left + right).replace(
                " ", ""
            )
