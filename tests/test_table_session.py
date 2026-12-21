"""纯 Python 工作台会话层、续表三态机、改框回滚与有界译文缓存单测。"""

from dataclasses import dataclass
import sys

import pytest

from ocr.engine import OCREngine
from table.continuation import Alignment, ColumnMismatch
from table.export_plan import ContinuationConflict, ExportPlan
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import GridSpec, Rect, SourceSpan, Token
from table.session import STAGES, TranslationCache, WorkbenchSession
from table.slanet import SlanetPlus


@dataclass(frozen=True)
class _Result:
    rect: Rect | None
    tokens: tuple
    suggestion: Suggestion
    note: str = ""
    text_source: str = "ocr"


def _token(text, left=0, top=0, right=60, bottom=20, *, pdf_text=False, item_id="t0"):
    return Token(text, 0.99, Rect(left, top, right, bottom),
                 source=SourceSpan(item_id, 0, len(text)), pdf_text=pdf_text)


def _table_result(rows, rect=None, *, text_source="ocr"):
    row_h, col_w = 40, 120
    width = col_w * len(rows[0])
    height = row_h * len(rows)
    grid = GridSpec(tuple(r * row_h for r in range(len(rows) + 1)),
                    tuple(c * col_w for c in range(len(rows[0]) + 1)))
    tokens = tuple(
        _token(value, c * col_w + 5, r * row_h + 5, c * col_w + 80, r * row_h + 25,
               pdf_text=text_source == "pdf_text", item_id=f"{r}-{c}")
        for r, row in enumerate(rows) for c, value in enumerate(row) if value
    )
    if rect is None:
        rect = Rect(40, 120, 40 + width, 120 + height)
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1.0), (), "")
    return _Result(rect, tokens, suggestion, text_source=text_source)


def test_session_module_is_pure_python():
    import ast
    from pathlib import Path
    import subprocess

    source = Path("table/session.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for forbidden in ("PySide6", "ui", "dialog"):
        assert not any(forbidden in mod for mod in imported), imported

    # 从真实包入口导入（不伪造 sys.modules['table']），确认不加载任何 PySide6、ui、dialog 或 controller 模块。
    probe = (
        "import sys; "
        "from table.session import WorkbenchSession; "
        "assert WorkbenchSession is not None; "
        "bad = [m for m in sys.modules if m == 'PySide6' "
        "or m.startswith(('PySide6.', 'ui.', 'table.dialog', 'table.controller')) or m == 'ui']; "
        "assert not bad, bad; "
        "import table; "
        "assert hasattr(table, 'SourceSpan') and hasattr(table, 'summarize_selection'); "
        "bad_after = [m for m in sys.modules if m == 'PySide6' "
        "or m.startswith(('PySide6.', 'ui.', 'table.dialog', 'table.controller')) or m == 'ui']; "
        "assert not bad_after, bad_after"
    )
    completed = subprocess.run([sys.executable, "-X", "utf8", "-c", probe], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr or completed.stdout

    # 校验 __all__ 公开名称完整，且 UI 符号仍可通过 PEP 562 惰性加载。
    import table
    expected_public = {
        "SelectionSummary", "summarize_selection", "selection_document", "spreadsheet_text",
        "capture_layout", "capture_tables", "copy_capture_table", "CaptureReference", "has_header",
        "to_html", "to_tsv", "open_document", "open_table", "open_text_workbench", "TableDialog",
        "ColumnGroup", "PageLayout", "SourceSpan", "TableBlock", "TextBlock", "build_page_layout",
    }
    assert expected_public <= set(table.__all__)
    lazy_ui = (
        "import table; "
        "assert callable(table.open_table) and table.TableDialog.__name__ == 'TableDialog'; "
        "assert 'table.dialog' in __import__('sys').modules"
    )
    ui_completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", lazy_ui], capture_output=True, text=True, check=False,
    )
    assert ui_completed.returncode == 0, ui_completed.stderr or ui_completed.stdout


def test_take_next_page_starts_at_current_index():
    session = WorkbenchSession(4)
    session.index = 2
    assert [session.take_next_page() for _ in range(5)] == [2, 3, 0, 1, None]
    assert all(state.queued for state in session.states)


def test_apply_analysis_and_page_request():
    session = WorkbenchSession(2, file_document=True)
    assert session.page_request(0) == (None, None)
    first = _table_result([("项目", "金额"), ("甲", "100")], text_source="pdf_text")
    index, keep_view = session.apply_analysis(first.tokens, [first], page=0, page_height=1000)
    assert index == 0 and not keep_view
    state = session.states[0]
    assert state.analyzed and state.text_source == "pdf_text" and state.page_height == 1000
    assert state.table.rect == first.rect
    assert state.table.review.document.rows == (("项目", "金额"), ("甲", "100"))
    assert session.completed_count() == 1


def test_apply_regions_and_rollback_preserves_edits():
    session = WorkbenchSession(1)
    first = _table_result([("甲", "10")], Rect(0, 0, 240, 80))
    second = _table_result([("乙", "20")], Rect(0, 120, 240, 200))
    session.apply_analysis(first.tokens + second.tokens, [first, second], page=0)
    untouched = session.states[0].tables[0]
    resized = session.states[0].tables[1]
    resized.review.edit(0, 1, "200")
    session.states[0].current = 1

    new_rect = Rect(0, 120, 260, 210)
    has_pending = session.apply_regions([(Rect(0, 0, 240, 80), 0), (new_rect, 1)])
    assert has_pending
    assert session.states[0].tables[0] is untouched
    assert session.states[0].tables[1].resized_from is resized
    assert session.states[0].regions == [new_rect]
    assert session.states[0].current == 1
    assert not session.states[0].can_edit_regions
    assert session.has_table_edits(0)

    index, rolled_back, keep_view = session.show_error("结构失败", page=0)
    assert index == 0 and rolled_back and not keep_view
    assert session.states[0].error == "结构失败"
    assert session.states[0].regions is None and session.states[0].restore is None
    assert session.states[0].tables[1] is resized
    assert resized.review.document.cell(0, 1).text == "200"
    assert session.states[0].current == 1
    assert session.failed_pages() == (0,)


def test_retry_page_for_unanalyzed_and_analyzed_pages():
    session = WorkbenchSession(2)
    session.show_error("OCR 失败", page=0)
    assert session.retry_page(0, has_results=True)
    assert session.states[0].error == "" and not session.states[0].queued
    assert session.states[0].stage == STAGES["structure"]

    assert not session.retry_page(1)
    assert not session.retry_page(99)

    first = _table_result([("项目", "金额"), ("甲", "10")])
    session.apply_analysis(first.tokens, [first], page=1)
    original = session.states[1].tables[0]
    session.show_error("局部重试失败", page=1)
    assert session.retry_page(1)
    assert session.states[1].regions == [first.rect]
    assert session.states[1].restore == [original]
    assert session.states[1].tables[0].resized_from is original
    assert session.states[1].stage == STAGES["structure"]


def test_auto_and_manual_continuation_three_states():
    session = WorkbenchSession(3, file_document=True)
    p1 = _table_result([("项目", "金额"), ("甲", "10.00")], Rect(40, 120, 280, 200))
    p2 = _table_result([("项目", "金额"), ("乙", "20.00")], Rect(40, 120, 280, 200))
    p3 = _table_result([("项目", "金额"), ("丙", "30.00")], Rect(40, 120, 280, 200))
    for i, res in enumerate((p1, p2, p3)):
        page_tokens = tuple(
            _token(t.text, t.box.left + res.rect.left, t.box.top + res.rect.top,
                   t.box.right + res.rect.left, t.box.bottom + res.rect.top, item_id=t.source.item_id)
            for t in res.tokens
        )
        session.apply_analysis(page_tokens, [res], page=i, page_height=1000)

    assert session.states[1].table.joined and session.states[1].table.auto_joined
    assert session.states[2].table.joined and session.states[2].table.auto_joined

    session.index = 1
    assert session.toggle_join(False)
    assert session.states[1].table.join_mode == "manual_off"
    assert not session.states[1].table.joined and not session.states[1].table.auto_joined

    assert session.toggle_join(True)
    assert session.states[1].table.join_mode == "manual_on"
    assert session.states[1].table.joined and not session.states[1].table.auto_joined

    sheets = session.sheets()
    assert len(sheets) == 1 and sheets[0][2] == [(0, 0), (1, 0), (2, 0)]
    assert session.selection_types(1, 0, p2_doc := session.states[1].table.review.document) is not None
    assert p2_doc is session.states[1].table.review.document


def test_dismiss_conflict_cleared_on_manual_join():
    session = WorkbenchSession(2)
    conflict = ContinuationConflict(
        page=1,
        anchor_page=0,
        anchor_table=0,
        alignment=Alignment(conflict="列不符", mismatches=(ColumnMismatch(1, 1, "金额", "备注"),)),
    )
    session.dismiss_conflict(conflict)
    assert session.conflict_key(conflict) in session.dismissed_conflicts

    p1 = _table_result([("项目", "金额"), ("甲", "10.00")])
    session.apply_analysis(p1.tokens, [p1], page=1)
    session.index = 1
    session.toggle_join(True)
    assert not session.dismissed_conflicts


def test_stamp_alternate_and_export_protection():
    session = WorkbenchSession(1)
    res = _table_result([("项目", "金额"), ("甲", "10.00")])
    session.apply_analysis(res.tokens, [res], page=0)
    state_before = session.current_state
    assert session.swap_stamp_alternate("r0", edited=False) is None
    assert session.swap_stamp_alternate("r1", edited=False) == "r0"
    assert session.current_state is state_before

    # 已编辑的页不保存为可恢复的彩章快照。
    session.current_table.review.edit(1, 1, "99.00")
    assert session.has_table_edits()
    session.swap_stamp_alternate("r0", edited=True)
    session.swap_stamp_alternate("r1", edited=False)
    assert not session.current_state.analyzed

    # mark_exported 清除未导出修改标记。
    session.apply_analysis(res.tokens, [res], page=0)
    table = session.current_table
    table.review.edit(1, 1, "12.00")
    assert session.has_table_edits()
    session.mark_exported([(table, table.review.document)])
    assert not session.has_table_edits()

    session.reset_page()
    assert not session.current_state.analyzed and 0 not in session.stamp_alternates
    assert ExportPlan.evaluate(session.states).waiting == (0,)


def test_translation_cache_bounded_lru_and_invalidation():
    with pytest.raises(ValueError):
        TranslationCache(maxsize=0)
    cache = TranslationCache(maxsize=2)
    cache.put("pkg-v1", ("en", "zh"), "alpha", "甲")
    cache.put("pkg-v1", ("en", "zh"), "beta", "乙")
    # 命中 alpha 将其移至最近使用，新增 gamma 时淘汰 beta。
    assert cache.get("pkg-v1", ("en", "zh"), "alpha") == "甲"
    cache.put("pkg-v1", ("en", "zh"), "gamma", "丙")
    assert len(cache) == 2
    assert cache.get("pkg-v1", ("en", "zh"), "beta") is None
    assert cache.get("pkg-v1", ("en", "zh"), "alpha") == "甲"
    assert cache.get("pkg-v1", ("en", "zh"), "gamma") == "丙"

    # 包版本、方向、原文任一变化即失效。
    assert cache.get("pkg-v2", ("en", "zh"), "alpha") is None
    assert cache.get("pkg-v1", ("zh", "en"), "alpha") is None
    assert cache.get("pkg-v1", ("en", "zh"), "alpha!") is None

    cache.clear()
    assert len(cache) == 0


def test_engine_ids_and_protocol_injection():
    assert OCREngine().engine_id.startswith("rapidocr-ppocrv6-small:")
    assert SlanetPlus().model_id.startswith("slanet-plus:")

    from PySide6.QtGui import QImage
    from table.analysis import analyze

    called = {"ocr": 0, "slanet": 0}

    class FakeOCR:
        engine_id = "fake-ocr"

        def recognize_image(self, image, on_stage=None, *, cancelled=None, foreground=True):
            called["ocr"] += 1
            return []

        def recognize_lines(self, crops, *, cancelled=None, foreground=False):
            return ()

    class FakeSlanet:
        model_id = "fake-slanet"

        def suggest_grid(self, image, *, cancelled=None, foreground=False):
            called["slanet"] += 1
            return GridSpec((0, image.shape[0]), (0, image.shape[1]))

    image = QImage(120, 80, QImage.Format_RGB32)
    image.fill(0xFFFFFF)
    tokens, tables = analyze(image, recognizer=FakeOCR(), structure_recognizer=FakeSlanet())
    assert tokens == () and len(tables) == 1
    assert called == {"ocr": 1, "slanet": 1}
