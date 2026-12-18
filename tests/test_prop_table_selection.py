"""#90 复制补齐合并格后，取消原行列不能带出已经取消的内容。"""

from itertools import product
from xml.etree import ElementTree

from hypothesis import example, given, settings, strategies as st
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QTableWidgetItem

from table.export import selection_document
from table.model import CellMerge, GridSpec, TableCell, TableDocument
from table.result_view import ResultTable


def selected_cells(table):
    # 禁选的覆盖格不在 selectedIndexes 中，必须逐块核对底层选区。
    return {(r, c) for area in table.selectionModel().selection()
            for r in range(area.top(), area.bottom() + 1)
            for c in range(area.left(), area.right() + 1)}


def click_header(table, column, section, modifiers=Qt.NoModifier):
    header = table.horizontalHeader() if column else table.verticalHeader()
    point = header.viewport().rect().center()
    offset = header.sectionViewportPosition(section) + header.sectionSize(section) // 2
    if column:
        point.setX(offset)
    else:
        point.setY(offset)
    QTest.mouseClick(header.viewport(), Qt.LeftButton, modifiers, point)


@settings(max_examples=25)
@given(column=st.booleans(), span=st.integers(2, 4), depth=st.integers(1, 3),
       count=st.integers(1, 3), cycles=st.lists(
           st.tuples(st.integers(0, 3), st.booleans(), st.integers(1, 3)), min_size=1, max_size=4))
@example(column=True, span=2, depth=1, count=1, cycles=[(0, True, 1), (1, False, 2)])
@example(column=False, span=2, depth=1, count=1, cycles=[(0, False, 1), (1, True, 2)])
@example(column=True, span=2, depth=2, count=2, cycles=[(1, True, 3), (0, False, 2)])
def test_cancel_copied_header(qapp, column, span, depth, count, cycles):
    def cell(across, along):
        return (across, along) if column else (along, across)

    table = ResultTable(lambda selected: selection_document(document, selected))
    try:
        rows, columns = cell(count * depth + 1, span + 1)
        table.setRowCount(rows)
        table.setColumnCount(columns)
        table.horizontalHeader().setDefaultSectionSize(48)
        table.resize(600, 400)
        keep = cell(count * depth, 0)
        merged = set()
        labels = {f"合并{i}" for i in range(count)}
        for i in range(count):
            anchor = cell(i * depth, 1)
            table.setSpan(*anchor, *cell(depth, span))
            for j, k in product(range(depth), range(1, span + 1)):
                pos = cell(i * depth + j, k)
                merged.add(pos)
                item = QTableWidgetItem(f"合并{i}" if pos == anchor else "")
                if pos != anchor:
                    item.setFlags(Qt.NoItemFlags)
                table.setItem(*pos, item)
        for pos in set(product(range(rows), range(columns))) - merged:
            table.setItem(*pos, QTableWidgetItem("保留" if pos == keep else "普通"))
        grid = GridSpec(tuple(range(rows + 1)), tuple(range(columns + 1)),
                        tuple(CellMerge(*cell(i * depth, 1), *cell((i + 1) * depth, span + 1)) for i in range(count)))
        document = TableDocument(grid, tuple(tuple(TableCell(table.item(r, c).text()) for c in range(columns))
                                             for r in range(rows)))
        table.show()
        qapp.processEvents()
        clipboard = qapp.clipboard()
        for offset, keep_one, copies in cycles:
            # 从全选换到覆盖格时 Qt 只发减选信号，不能沿用上一次复制的来源。
            table.selectAll()
            table.copy_selection()
            section = 1 + offset % span
            click_header(table, column, section)
            remaining = {keep} if keep_one else set()
            if keep_one:
                QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.ControlModifier,
                                 table.visualItemRect(table.item(*keep)).center())
            original = {cell(i, section) for i in range(count * depth + 1)} | remaining
            assert selected_cells(table) == original
            for _ in range(copies):
                clipboard.clear()
                table.copy_selection()
                assert selected_cells(table) == original | merged
                assert set(clipboard.text().split()) == labels | {"普通"} | ({"保留"} if keep_one else set())
                html = ElementTree.fromstring(clipboard.mimeData().html())
                spans = {td.text: (int(td.get("rowspan", 1)), int(td.get("colspan", 1)))
                         for td in html.iter("td") if td.text in labels}
                assert spans == dict.fromkeys(labels, cell(depth, span))

            click_header(table, column, section, Qt.ControlModifier)
            assert selected_cells(table) == remaining
            clipboard.setText("空选区不改写")
            table.copy_selection()
            assert selected_cells(table) == remaining
            assert clipboard.text().strip() == ("保留" if keep_one else "空选区不改写")
            assert clipboard.mimeData().html() == (
                "<table><tr><td>保留</td></tr></table>" if keep_one else "")
    finally:
        qapp.clipboard().clear()
        table.close()
        table.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()
