"""10WH PR #3 回归：局部事件过滤、列语义缓存、carry_over、增量续表与流式导出等价性。"""

from math import ceil
from unicodedata import east_asian_width
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QWheelEvent
from PySide6.QtWidgets import QGraphicsScene, QGraphicsTextItem, QWidget

from styles import apply_theme, tokens as T
from table import TableDialog, docx_export, export
from table.analysis import TableResult
from table.excel import column_types as compute_column_types
from table.grid import Candidate, Suggestion
from table.layout import Column, ColumnGroup, PageLayout, TableBlock, TextBlock
from table.model import CORRECTED, PENDING, CellMerge, GridSpec, Rect, TableCell, TableDocument, Token
from table.review import RecordGrid, TableReview, _BoxIndex, build_document, carry_over
from table.session import WorkbenchSession
from table.summary import SelectionStats, selection_summary, summarize


def _doc(rows, merges=()):
    h_lines = tuple(range(0, (len(rows) + 1) * 28, 28))
    v_lines = tuple(range(0, (len(rows[0]) + 1) * 100, 100))
    grid = GridSpec(h_lines, v_lines, merges)
    cells = tuple(tuple(TableCell(v, v) for v in row) for row in rows)
    return TableDocument(grid, cells)


def _reference_dimensions(document):
    def display_width(value):
        return max(
            (sum(4 if c == "\t" else 2 if east_asian_width(c) in {"F", "W"} else 1 for c in line)
             for line in value.split("\n")),
            default=0,
        )

    grid = document.grid
    widths = [export.MINIMUM_COLUMN_WIDTH] * grid.column_count
    for r, values in enumerate(document.rows):
        for c, value in enumerate(values):
            if grid.is_covered(r, c):
                continue
            merge = grid.merge_at(r, c)
            col_span = 1 if merge is None else merge.right - merge.left
            preferred = min(export.MAXIMUM_COLUMN_WIDTH,
                            max(export.MINIMUM_COLUMN_WIDTH, (display_width(value) + 2) / col_span))
            for idx in range(c, c + col_span):
                widths[idx] = max(widths[idx], preferred)

    heights = [export.DEFAULT_ROW_HEIGHT] * grid.row_count
    for r, values in enumerate(document.rows):
        for c, value in enumerate(values):
            if grid.is_covered(r, c):
                continue
            merge = grid.merge_at(r, c)
            row_span, col_span = (1, 1) if merge is None else (merge.bottom - merge.top, merge.right - merge.left)
            available = sum(widths[c:c + col_span])
            lines = sum(max(1, ceil(display_width(line) / max(1, int(available) - 1))) for line in value.split("\n"))
            total = min(export.MAXIMUM_ROW_HEIGHT * row_span,
                        max(export.DEFAULT_ROW_HEIGHT * row_span, 17.0 * lines + 5.0))
            for idx in range(r, r + row_span):
                heights[idx] = max(heights[idx], total / row_span)
    return widths, heights


def test_workbench_split_event_filter_is_scoped_to_host(qapp):
    apply_theme(qapp, "light")
    image = QImage(320, 240, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    dialog = TableDialog(image, initial_mode="table")
    dialog.show()
    qapp.processEvents()
    try:
        space = dialog.space
        external_calls = 0
        original = space.eventFilter

        def counted(obj, event):
            nonlocal external_calls
            if not isinstance(obj, QWidget) or obj.window() is not dialog:
                external_calls += 1
            return original(obj, event)

        with patch.object(space, "eventFilter", side_effect=counted):
            scene = QGraphicsScene()
            for _ in range(200):
                scene.addItem(QGraphicsTextItem("1234.56"))
            qapp.processEvents()
        # 外部 QGraphicsTextItem 构建不得穿透到工作台分栏事件过滤器。
        assert external_calls == 0

        # 工作台内部缩放滚轮仍正常响应。
        grid = GridSpec((0, 40, 80), (0, 120, 240))
        tokens = (Token("项目", 0.99, Rect(10, 10, 80, 30)), Token("100.00", 0.99, Rect(130, 50, 210, 70)))
        result = TableResult(QRect(0, 0, 240, 80), tokens, Suggestion(Candidate(grid, "structure", 1.0), (), "规则线"))
        dialog.apply_analysis(tokens, (result,))
        qapp.processEvents()
        viewport = space._view.viewport()
        before_scale = space.scale
        center = viewport.rect().center()
        wheel = QWheelEvent(center, viewport.mapToGlobal(center), QPoint(), QPoint(0, 120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        qapp.sendEvent(viewport, wheel)
        qapp.processEvents()
        assert space.scale == pytest.approx(before_scale * 1.08)
    finally:
        dialog.close()
        qapp.processEvents()


def test_column_types_cached_and_incremental_with_cells():
    rows = [
        ("科目代码", "自定义列", "借方金额", "税率"),
        ("001001", "62220210011234567890", "(1,234.50)", "13%"),
        ("001002", "12345", "2,000.00", "6.5%"),
        ("001003", "009876", "100.00", "0%"),
    ]
    doc = _doc(rows)
    with patch("table.excel.column_types", wraps=compute_column_types) as spy:
        first = doc.column_types
        second = doc.column_types
        assert first is second
        assert spy.call_count == 1
    assert first == ("text", "text", "number", "number")

    # 仅改导出类型不改文本：直接沿用缓存对象。
    same_text = doc.with_cell(2, 2, TableCell("2,000.00", "2,000.00", export_type="text"))
    assert same_text.__dict__["column_types"] is first

    # 改非表头数据格：精准更新变动列（第 2 列从 text 转为 auto），与全量重算一致。
    edited_auto = doc.with_cell(1, 1, TableCell("999", "999")).with_cell(3, 1, TableCell("888", "888"))
    assert edited_auto.column_types == compute_column_types(edited_auto) == ("text", "auto", "number", "number")

    # 改表头行：不复用旧表头结论，重新计算一致。
    edited_header = doc.with_cell(0, 2, TableCell("单号", "单号"))
    assert edited_header.column_types == compute_column_types(edited_header) == ("text", "text", "text", "number")


def test_merged_header_anchor_edit_invalidates_all_spanned_columns(tmp_path):
    # 首行仅 A1:B2 合并锚点，标题行虽被 _header_rows 跳过但仍是第 2 行 A/B 列表头锚点。
    h_lines = (0, 28, 56, 84, 112)
    v_lines = (0, 100, 200, 300)
    grid = GridSpec(h_lines, v_lines, (CellMerge(0, 0, 2, 2),))
    tokens = (
        Token("金额", 0.99, Rect(10, 10, 80, 30)),
        Token("项目", 0.99, Rect(210, 32, 280, 50)),
        Token("100", 0.99, Rect(10, 60, 80, 78)),
        Token("123456789012", 0.99, Rect(110, 60, 190, 78)),
        Token("甲", 0.99, Rect(210, 60, 260, 78)),
        Token("200", 0.99, Rect(10, 88, 80, 106)),
        Token("300", 0.99, Rect(110, 88, 180, 106)),
        Token("乙", 0.99, Rect(210, 88, 260, 106)),
    )
    review = TableReview(tokens, grid)
    # 预热列类型缓存
    assert review.document.column_types == compute_column_types(review.document) == ("number", "number", "auto")
    assert selection_summary(review.document, [(2, 1), (3, 1)]).excluded == 0

    # 修改跨行跨列合并锚点 A1：A、B 两列均须更新为 text
    review.edit(0, 0, "单号")
    edited = review.document
    assert edited.column_types == compute_column_types(edited) == ("text", "text", "auto")
    assert selection_summary(edited, [(2, 1), (3, 1)]) == SelectionStats(None, excluded=2)

    xlsx_path = tmp_path / "merged_header.xlsx"
    export.save(edited, str(xlsx_path))
    with ZipFile(xlsx_path) as zf:
        shared = ["".join(n.itertext()) for n in ET.fromstring(zf.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        cells = {c.get("r"): (c.get("t"), c.findtext("{*}v")) for c in sheet.findall(".//{*}c")}
        for ref, text in (("B3", "123456789012"), ("B4", "300")):
            assert cells[ref][0] == "s" and shared[int(cells[ref][1])] == text

    # 撤销与重做均须与全量重算一致
    review.undo()
    assert review.document.column_types == compute_column_types(review.document) == ("number", "number", "auto")
    review.redo()
    assert review.document.column_types == compute_column_types(review.document) == ("text", "text", "auto")

    # 拆分合并格后列类型缓存自动重建
    review.set_grid(grid.without_merges({(0, 0)}))
    assert review.document.column_types == compute_column_types(review.document)


def test_selection_summary_direct_decimal_matches_text_pipeline():
    rows = [
        ("账号", "金额", "比例", "备注"),
        ("62220210011234567890", "(1,234.50)", "12.5%", "=A1+B1"),
        ("001234", "¥2,500.00", "7.5%", "普通文本"),
        ("001235", "100000000000.01", "(2.0)%", "-0.00"),
    ]
    doc = _doc(rows)
    # 金额列含括号负数、货币符号、14 位大额小数
    amt_cells = [(1, 1), (2, 1), (3, 1)]
    stats = selection_summary(doc, amt_cells)
    assert stats.excluded == 0
    assert stats.summary == summarize(["-1234.50", "2500.00", "100000000000.01"])

    # 百分比列
    pct_cells = [(1, 2), (2, 2), (3, 2)]
    pct_stats = selection_summary(doc, pct_cells)
    assert pct_stats.excluded == 0
    assert pct_stats.summary == summarize(["12.5%", "7.5%", "-2.0%"])

    # 长账号与公式文本排除，混合金额+百分比仅返回计数
    mixed_cells = [(1, 0), (2, 0), (1, 1), (1, 2), (1, 3)]
    mixed_stats = selection_summary(doc, mixed_cells)
    assert mixed_stats.excluded == 3
    assert mixed_stats.summary.count == 2 and mixed_stats.summary.total == ""


def test_carry_over_preserves_500_edits_and_reuses_untouched_cells():
    rows, cols = 600, 10
    h_lines = tuple(range(0, (rows + 1) * 24, 24))
    v_lines = tuple(range(0, (cols + 1) * 90, 90))
    grid = GridSpec(h_lines, v_lines)
    tokens = tuple(
        Token(f"v{r}_{c}", 0.98, Rect(v_lines[c] + 4, h_lines[r] + 4, v_lines[c + 1] - 4, h_lines[r + 1] - 4))
        for r in range(rows) for c in range(cols)
    )
    review = TableReview(tokens, grid)
    edits = [(r, (r * 3) % cols, f"人工-{r}") for r in range(1, 501)]
    review.edit_many(edits, manual=True)
    moved = grid.with_moved_line("v", 2, v_lines[2] + 5)
    base = review.document
    recognized = build_document(tokens, moved)
    carried = carry_over(base, recognized)
    for r, c, expected in edits:
        assert carried.cell(r, c).text == expected
        assert carried.cell(r, c).status == CORRECTED
    # 完全未命中校正的行直接复用原行对象。
    assert carried.cells[550] is recognized.cells[550]

    # 与常规单行校正混合构造，确保中位行高保持 24px 且超长合并格真实落入 _BoxIndex._tall 桶。
    tall_merge = CellMerge(0, 0, 80, 1)
    tall_grid = GridSpec(h_lines, v_lines, (tall_merge,))
    tall_review = TableReview(tokens, tall_grid)
    tall_edits = [(0, 0, "超长合并人工值"), *((100 + i, 2, f"常规-{i}") for i in range(5))]
    tall_review.edit_many(tall_edits, manual=True)
    probe_boxes = (
        tall_grid.cell_rect(0, 0),
        *(tall_grid.cell_rect(100 + i, 2) for i in range(5)),
    )
    probe_index = _BoxIndex(probe_boxes)
    assert probe_index._tall == (tall_grid.cell_rect(0, 0),)
    tall_review.set_grid(grid)
    assert tall_review.document.cell(40, 0).text == "超长合并人工值"
    # 其余被 tall 校正覆盖的旧原文不得复活，常规校正同步保留。
    assert tall_review.document.cell(10, 0).text == ""
    for i in range(5):
        assert tall_review.document.cell(100 + i, 2).text == f"常规-{i}"


def test_carry_over_record_grid_untouched_attached_row_matches_baseline():
    # RecordGrid 附行在无校正时由 build_document 保留换行与 PENDING；存在其他格校正时与基线行为一致。
    note_box = Rect(120, 42, 220, 56)
    grid = RecordGrid((0, 70, 140), (0, 100, 240), notes=((note_box, 160.0),))
    tokens = (
        Token("首列", 0.99, Rect(10, 10, 80, 26)),
        Token("主项", 0.99, Rect(120, 10, 180, 26)),
        Token("附行说明", 0.99, note_box),
        Token("次行", 0.99, Rect(10, 80, 80, 96)),
    )
    review = TableReview(tokens, grid)
    assert review.document.cell(0, 1).text == "主项\n附行说明"
    assert review.document.cell(0, 1).status == PENDING
    review.edit(1, 0, "次行改")
    moved = RecordGrid((0, 72, 140), (0, 100, 240), notes=((note_box, 160.0),))
    recognized = build_document(tokens, moved)
    carried = carry_over(review.document, recognized)
    assert carried.cell(1, 0).text == "次行改"
    assert carried.cell(0, 1).text == "主项附行说明"
    assert carried.cell(0, 1).status == ""


def test_sync_auto_joins_incremental_matches_full_rescan():
    pages = 30
    session = WorkbenchSession(pages)

    def make_page(p, *, title="资产负债明细表", unit="单位：人民币万元", tail_total=False, header_col="金额"):
        rows = [
            ("项目", header_col, "余额"),
            (f"明细{p}-1", f"{(p + 1) * 100}.00", f"{(p + 1) * 100}.00"),
            ("合计" if tail_total else f"明细{p}-2", "200.00", "200.00"),
        ]
        doc = _doc(rows)
        rect = Rect(40, 140, 340, 140 + doc.grid.horizontal_lines[-1])
        table_tokens = tuple(
            Token(v, 0.99, Rect(c * 100 + 4, r * 28 + 4, (c + 1) * 100 - 4, (r + 1) * 28 - 4))
            for r, row in enumerate(rows) for c, v in enumerate(row)
        )
        page_tokens = (
            Token(f"第 {p + 1} 页 / 共 {pages} 页", 0.99, Rect(200, 30, 340, 50)),
            Token(title, 0.99, Rect(40, 80, 220, 102)),
            Token(unit, 0.99, Rect(40, 110, 220, 130)),
            *(Token(t.text, t.score, Rect(t.box.left + rect.left, t.box.top + rect.top,
                                          t.box.right + rect.left, t.box.bottom + rect.top))
              for t in table_tokens),
        )
        tr = TableResult(rect, table_tokens, Suggestion(Candidate(doc.grid, "ruled", 1.0), (), "规则线"))
        return page_tokens, [tr]

    # 故意乱序注入，并在第 10 页加合计否决、第 20 页改新标题。
    order = [0, 5, 1, 2, 3, 4, *range(6, pages)]
    for p in order:
        toks, trs = make_page(
            p,
            title="利润明细表" if p >= 20 else "资产负债明细表",
            tail_total=(p == 10),
        )
        session.apply_analysis(toks, trs, page=p, page_height=1200)

    incremental_state = [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]
    session.sync_auto_joins()
    full_state = [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]
    assert incremental_state == full_state
    assert not session.states[11].tables[0].joined
    assert not session.states[20].tables[0].joined
    assert session.states[12].tables[0].joined
    assert session.states[21].tables[0].joined

    # 页面未变化时命中特征与上下文缓存。
    ctx_a = session.page_context(12, session.states[12].tables[0])
    ctx_b = session.page_context(12, session.states[12].tables[0])
    assert ctx_a is ctx_b

    # 中途改第 15 页表头导致冲突，增量同步与全量同步仍完全一致。
    toks15, trs15 = make_page(15, header_col="单价")
    session.apply_analysis(toks15, trs15, page=15, page_height=1200)
    inc_after = [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]
    session.sync_auto_joins()
    full_after = [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]
    assert inc_after == full_after
    assert not session.states[15].tables[0].joined


def test_sync_auto_joins_detects_out_of_band_structure_edit_and_undo():
    session = WorkbenchSession(3)

    def make_result(rows):
        doc = _doc(rows)
        rect = Rect(40, 140, 40 + doc.grid.vertical_lines[-1], 140 + doc.grid.horizontal_lines[-1])
        table_tokens = tuple(
            Token(v, 0.99, Rect(c * 100 + 4, r * 28 + 4, (c + 1) * 100 - 4, (r + 1) * 28 - 4))
            for r, row in enumerate(rows) for c, v in enumerate(row)
        )
        page_tokens = tuple(
            Token(t.text, t.score, Rect(t.box.left + rect.left, t.box.top + rect.top,
                                        t.box.right + rect.left, t.box.bottom + rect.top))
            for t in table_tokens
        )
        tr = TableResult(rect, table_tokens, Suggestion(Candidate(doc.grid, "structure", 1.0), (), "规则线"))
        return page_tokens, [tr]

    p0_rows = [("项目", "金额"), ("甲", "100"), ("合计", "100"), ("备注", "50")]
    p1_rows = [("项目", "金额"), ("乙", "200")]
    p2_rows = [("项目", "金额"), ("丙", "300")]
    for idx, rows in ((0, p0_rows), (1, p1_rows)):
        toks, trs = make_result(rows)
        session.apply_analysis(toks, trs, page=idx, page_height=1000)
    assert session.states[1].tables[0].joined

    # 模拟结构删行（走 TableReview.delete_sections 未手动通知 session）：第 1 页末尾露出「合计」。
    session.states[0].tables[0].review.delete_sections("h", {3})
    toks2, trs2 = make_result(p2_rows)
    session.apply_analysis(toks2, trs2, page=2, page_height=1000)
    assert not session.states[1].tables[0].joined
    assert session.states[2].tables[0].joined
    assert [members for _, _, members in session.sheets()] == [[(0, 0)], [(1, 0), (2, 0)]]

    # 撤销第 1 页删行后，增量同步同样不能信任旧尾缓存，三页应重新续接为 1 张表。
    session.states[0].tables[0].review.undo()
    session.sync_auto_joins(2)
    assert session.states[1].tables[0].joined
    assert session.states[2].tables[0].joined
    assert [members for _, _, members in session.sheets()] == [[(0, 0), (1, 0), (2, 0)]]
    inc_state = [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]
    session.sync_auto_joins()
    assert inc_state == [(s.tables[0].joined, s.tables[0].auto_joined) for s in session.states]


def test_streaming_docx_and_single_pass_xlsx_equivalence(tmp_path):
    rows = [
        ("账号", "科目名称", "金额", "说明"),
        ("62220210011234567890", "应收账款 <A&B>", "(1,234.50)", "第一行\n第二行\t带制表符"),
        ("001234", "超长折行文本" * 10, "=SUM(C2:C2)", "合并跨行"),
        ("001235", "普通文本", "100.00", ""),
    ]
    merges = (CellMerge(2, 3, 4, 4), CellMerge(0, 0, 1, 2))
    doc = _doc(rows, merges=merges)

    # 1. XLSX 单遍宽高与两遍参考实现 100% 数值一致。
    actual_w, actual_h = export._sheet_dimensions(doc)
    ref_w, ref_h = _reference_dimensions(doc)
    assert actual_w == ref_w
    assert actual_h == ref_h

    xlsx_path = tmp_path / "equiv.xlsx"
    export.save(doc, str(xlsx_path))
    with ZipFile(xlsx_path) as zf:
        assert zf.testzip() is None
        shared = ["".join(n.itertext()) for n in ET.fromstring(zf.read("xl/sharedStrings.xml"))]
        assert "62220210011234567890" in shared
        assert "001234" in shared
        assert "=SUM(C2:C2)" in shared
        sheet_xml = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        # C2 括号负数存为真负数值 -1234.50。
        c2 = next(c for c in sheet_xml.findall(".//{*}c") if c.get("r") == "C2")
        assert c2.get("t") is None and c2.findtext("{*}v") == "-1234.50"

    # 2. 流式 DOCX 输出良构 XML，且完整保留数据、合并、特殊字符与多栏版式。
    rect = Rect(0, 0, 600, 120)
    header = ColumnGroup(rect, (
        Column(2, (TextBlock("heading", rect, (), "报告 <2026>"),)),
        Column(3, (TextBlock("address", rect, (), "A\r\nB\tC"),)),
    ))
    tbl = TableBlock(rect, "t1", (), doc)
    docx_path = tmp_path / "equiv.docx"
    docx_export.save([PageLayout("p1", (), (800, 1000), (header, tbl, tbl), (), ())], docx_path)
    with ZipFile(docx_path) as zf:
        assert zf.testzip() is None
        body = ET.fromstring(zf.read("word/document.xml")).find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}body")
        assert body is not None
        texts = [node.text for node in body.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")]
        assert "62220210011234567890" in texts
        assert "应收账款 <A&B>" in texts
        assert "(1,234.50)" in texts
        assert "=SUM(C2:C2)" in texts
        assert "001234" in texts
