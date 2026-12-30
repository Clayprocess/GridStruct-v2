"""纯 Python 多页工作台会话状态与有界译文缓存，不依赖 QtWidgets。"""

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib

from .continuation import (
    AmountMeta, PageContext, PageFeatures, assess, extract_amount_meta, merge_amount_meta, page_features,
    should_auto_join, stack,
)
from .export_plan import previous_ready, sheet_groups
from .model import Rect
from .review import TableReview

SHEET_NAME = "识别结果"


class AnalysisYielded(Exception):
    """后台分析在阶段边界主动让路给前台请求，由控制器重新放回后台队列。"""

    def __init__(self, resume=None):
        super().__init__()
        self.resume = resume


STAGES = {
    "loading": "正在准备识别引擎（首次使用稍慢）…",
    "recognizing": "正在识别文字…",
    "structure": "正在分析表格结构…",
}


def text_source(items):
    """整页的文字来源，局部裁表、改框不能改变这一标识。"""
    if not any(item.pdf_text for item in items):
        return "ocr"
    return "pdf_text" if all(item.pdf_text for item in items) else "hybrid"


def is_table_ready(table):
    return table is not None and table.review is not None


def _table_label(index):
    return f"表{index + 1}"


@dataclass
class TableState:
    """页里一张表的分析结果与校对进度。rect 为原图物理像素 Rect；review 为 None 表示还在分析。"""
    rect: Rect | None = None
    review: TableReview | None = None
    suggestion: object = None
    message: str = ""
    scheme: int = 0
    cell: tuple = ()
    frozen: tuple = (0, 0)
    scope_suggestions: dict = field(default_factory=dict)
    resized_from: "TableState | None" = None  # 原框改大小时保留原表及其校对历史。
    exported: object = None
    exported_join_mode: str | None = None
    joined: bool = False  # 实际是否接上上一页（按钮选中态的唯一真值）
    join_mode: str = "auto"  # "auto" | "manual_on" | "manual_off"
    auto_joined: bool = False
    _context_cache: tuple | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.joined and self.join_mode == "auto":
            self.join_mode = "manual_on"


@dataclass
class PageState:
    """一页的分析结果；翻页时画布重建，这些留着。"""
    tokens: tuple | None = None  # 整页文字框；改框后重新分析只跑结构，不重跑 OCR
    tables: list[TableState] = field(default_factory=list)
    current: int = 0
    stage: str = STAGES["recognizing"]
    error: str = ""
    queued: bool = False
    regions: list[Rect] | None = None  # 等着按新框重新分析的区域
    restore: list[TableState] | None = None  # 与 regions 同时有值：改框前的表格，重新分析失败时原样恢复
    included: str | None = None  # 用户明确选择按表格展示的兜底区域。
    text_source: str = ""
    page_height: int = 0
    fallback_deferred: bool = False
    engine_id: str | None = None
    model_id: str | None = None
    _features_cache: tuple[object, int, PageFeatures] | None = field(default=None, init=False, repr=False, compare=False)

    def page_features(self, tokens: tuple) -> PageFeatures:
        cached = self._features_cache
        if cached is not None and cached[0] is tokens and cached[1] == self.page_height:
            return cached[2]
        features = page_features(tokens, self.page_height)
        self._features_cache = (tokens, self.page_height, features)
        return features

    @property
    def table(self) -> TableState | None:
        return self.tables[self.current] if self.tables else None

    @property
    def analyzed(self) -> bool:
        return self.tokens is not None

    @property
    def can_edit_regions(self) -> bool:
        # 每页只有一份重算队列和恢复快照，收到结果前不能再次改框。
        return self.analyzed and self.regions is None


def table_state_from_result(result, has_text: bool, resized_from: TableState | None = None) -> TableState:
    """由单表分析结果构造或原地更新 TableState，result.rect 须为纯 Rect 或 None。"""
    suggestion = result.suggestion
    message = suggestion.message if has_text else "未识别到文字，可手动划分表格线或调整框选范围"
    if result.tokens == () and has_text:
        message = "框内未识别到文字，可调整框选范围或手动划线"
    rect = result.rect
    origin = (rect.left, rect.top) if rect is not None else (0, 0)
    if resized_from is None:
        review = TableReview(result.tokens, suggestion.selected.grid, origin=origin)
        pending = review.pending_cells()
        table = TableState(rect, review, suggestion, message, cell=pending[0] if pending else (0, 0))
    else:
        table = resized_from
        table.review.replace_source(result.tokens, suggestion.selected.grid, origin)
        table.rect = rect
        table.suggestion = suggestion
        table.message = message
        table.scheme = 0
    x, y = origin
    grid = suggestion.selected.grid
    table.scope_suggestions[(x, y, grid.vertical_lines[-1], grid.horizontal_lines[-1])] = (suggestion, message)
    return table


class TranslationCache:
    """会话级有界 LRU 译文缓存，键包含包版本、翻译方向和原文 SHA-256。"""

    def __init__(self, maxsize: int = 2048):
        if maxsize <= 0:
            raise ValueError("缓存上限必须大于 0")
        self._maxsize = maxsize
        self._entries: OrderedDict[tuple[str, tuple[str, str], str, str], str] = OrderedDict()

    @staticmethod
    def _key(package_id: str, direction: tuple[str, str], text: str,
             glossary_fingerprint: str = "") -> tuple[str, tuple[str, str], str, str]:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return (package_id, direction, glossary_fingerprint, digest)

    def get(self, package_id: str, direction: tuple[str, str], text: str,
            glossary_fingerprint: str = "") -> str | None:
        key = self._key(package_id, direction, text, glossary_fingerprint)
        value = self._entries.get(key)
        if value is not None:
            self._entries.move_to_end(key)
        return value

    def put(self, package_id: str, direction: tuple[str, str], text: str, translated: str,
            glossary_fingerprint: str = "") -> None:
        key = self._key(package_id, direction, text, glossary_fingerprint)
        self._entries[key] = translated
        self._entries.move_to_end(key)
        while len(self._entries) > self._maxsize:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


class WorkbenchSession:
    """多页文档识别工作台的纯数据状态与状态机。"""

    def __init__(self, page_count: int = 0, *, file_document: bool = False, cache_size: int = 2048):
        self.states: list[PageState] = [PageState() for _ in range(page_count)]
        self.index: int = 0
        self.file_document: bool = file_document
        self.stamp_alternates: dict[int, tuple[object, PageState]] = {}
        self.dismissed_conflicts: set[tuple] = set()
        self.translation_cache = TranslationCache(maxsize=cache_size)
        self._join_tail: list[tuple[object, AmountMeta, int] | None] = [None] * page_count
        self._join_stamps: list[tuple | None] = [None] * page_count

    @property
    def current_state(self) -> PageState:
        return self.states[self.index]

    @property
    def current_table(self) -> TableState | None:
        return self.current_state.table

    def reset(self, page_count: int) -> None:
        self.states = [PageState() for _ in range(page_count)]
        self.index = 0
        self.stamp_alternates.clear()
        self.dismissed_conflicts.clear()
        self._join_tail = [None] * page_count
        self._join_stamps = [None] * page_count

    def page_request(self, index: int) -> tuple[tuple | None, list[Rect] | None]:
        """后台分析这一页要用的 (已有文字框, 框选区域)；首次分析两者都是 None。"""
        state = self.states[index]
        return state.tokens, state.regions

    def take_next_page(self) -> int | None:
        """后台逐页分析：从当前页往后排，翻到哪页哪页先出结果。"""
        order = [*range(self.index, len(self.states)), *range(self.index)]
        index = next((i for i in order if not self.states[i].queued), None)
        if index is not None:
            self.states[index].queued = True
        return index

    def set_stage(self, stage: str, page: int | None = None) -> PageState:
        state = self.states[self.index if page is None else page]
        state.stage = STAGES[stage]
        return state

    def apply_text_results(self, page: int, results) -> None:
        self.states[page].text_source = text_source(results)

    def apply_analysis(self, tokens, tables, page: int | None = None, *, page_height: int = 0,
                       fallback_deferred: bool = False, engine_id: str | None = None,
                       model_id: str | None = None) -> tuple[int, bool]:
        """写入分析结果并同步续表状态；返回 (页索引, 是否保留当前表格视图)。"""
        index = self.index if page is None else page
        state = self.states[index]
        keep_view = state.regions is not None and is_table_ready(state.table)
        if state.regions is None:
            state.tables = [table_state_from_result(result, bool(tokens)) for result in tables]
            state.current = 0
        else:
            # analyze 对每个请求框原序返回一个结果。来源已绑定在占位上，同坐标也互不覆盖。
            results = iter(tables)
            state.tables = [
                table if is_table_ready(table)
                else table_state_from_result(next(results), bool(tokens), table.resized_from)
                for table in state.tables
            ]
            state.regions = state.restore = None
        state.tokens = tokens
        state.fallback_deferred = fallback_deferred
        if engine_id is not None:
            state.engine_id = engine_id
        if model_id is not None:
            state.model_id = model_id
        if page_height:
            state.page_height = page_height
        state.text_source = tables[0].text_source if tables else text_source(tokens)
        state.error = ""
        self.sync_auto_joins(index)
        return index, keep_view

    def show_error(self, message: str, page: int | None = None) -> tuple[int, bool, bool]:
        """记录错误并在改框重算失败时整页回滚；返回 (页索引, 是否回滚, 是否保留视图)。"""
        index = self.index if page is None else page
        state = self.states[index]
        # 旧表只供继续校对，恢复它不能把本次失败变成可导出的成功页。
        state.error = message
        rolled_back = False
        keep_view = False
        if state.regions is not None:
            rolled_back = True
            current = state.table
            keep_view = is_table_ready(current)
            if current is not None and current.resized_from is not None:
                current = current.resized_from
            state.tables = state.restore
            # 当前表在恢复后的列表里位置可能变了，按对象找回。
            state.current = next((number for number, table in enumerate(state.tables) if table is current), 0)
            state.regions = state.restore = None
        self.sync_auto_joins(index)
        return index, rolled_back, keep_view

    def apply_regions(self, edits: list[tuple[Rect, int | None]]) -> bool:
        """edits 须已按阅读顺序排列；返回是否有需要后台重算的区域。"""
        state = self.current_state
        current = state.table
        tables, pending = [], []
        for rect, index in edits:
            table = state.tables[index] if index is not None else None
            if table is None or table.rect != rect:
                table = TableState(rect, resized_from=table)
                pending.append(rect)
            tables.append(table)
        previous = state.tables
        state.tables = tables
        state.current = next(
            (i for i, table in enumerate(tables) if table is current or table.resized_from is current), 0,
        )
        if pending:
            state.error = ""
            state.regions = pending
            state.restore = previous
            state.queued = False
            state.fallback_deferred = False
            state.stage = STAGES["structure"]
        self.sync_auto_joins(self.index)
        return bool(pending)

    def retry_page(self, index: int | None = None, *, has_results: bool = False) -> bool:
        """仅重试指定失败页，不动其他页结果与人工改字。"""
        target = self.index if index is None else index
        if not 0 <= target < len(self.states):
            return False
        state = self.states[target]
        if not state.error:
            return False
        if state.analyzed and state.tables:
            previous = state.tables
            state.tables = [TableState(table.rect, resized_from=table) for table in previous]
            state.regions = [table.rect for table in previous]
            state.restore = previous
            state.stage = STAGES["structure"]
        else:
            state.stage = STAGES["structure"] if has_results else STAGES["recognizing"]
        state.error = ""
        state.queued = False
        return True

    def swap_stamp_alternate(self, results, *, edited: bool) -> object:
        """每页只留同一旋转、纠偏角度的另一份结果。未完成的任务不能作为已排队状态恢复。"""
        alternate = self.stamp_alternates.pop(self.index, (None, PageState()))
        state = self.current_state
        complete = state.analyzed and state.regions is None and not edited
        self.stamp_alternates[self.index] = (results, state if complete else PageState())
        next_results, self.states[self.index] = alternate
        self.sync_auto_joins(self.index)
        return next_results

    def reset_page(self, index: int | None = None) -> None:
        target = self.index if index is None else index
        self.stamp_alternates.pop(target, None)
        self.states[target] = PageState()
        self.sync_auto_joins(target)

    def page_context(self, page_index: int, table: TableState) -> PageContext:
        state = self.states[page_index]
        tokens = state.tokens or ()
        doc = table.review.document
        cached = table._context_cache
        if (cached is not None and cached[0] is doc and cached[1] is tokens
                and cached[2] == table.rect and cached[3] == state.page_height):
            return cached[4]
        ctx = PageContext(doc, tokens, table.rect, state.page_height, features=state.page_features(tokens))
        table._context_cache = (doc, tokens, table.rect, state.page_height, ctx)
        return ctx

    @staticmethod
    def _page_stamp(state: PageState) -> tuple:
        ready = state.analyzed and not state.error and state.regions is None
        count = len(state.tables)
        if not count:
            return (ready, 0, state.page_height, state.tokens)
        first = state.tables[0]
        last = state.tables[-1]
        first_doc = first.review.document if first.review is not None else None
        last_doc = last.review.document if last.review is not None else None
        return (
            ready,
            count,
            state.page_height,
            state.tokens,
            first.rect,
            first.join_mode,
            first.joined,
            first.auto_joined,
            first_doc,
            last.rect,
            last_doc,
        )

    @staticmethod
    def _same_stamp(a: tuple | None, b: tuple) -> bool:
        if a is None or a[0] != b[0] or a[1] != b[1] or a[2] != b[2] or a[3] is not b[3]:
            return False
        if not a[1]:
            return True
        return (
            a[8] is b[8]
            and a[10] is b[10]
            and a[5] == b[5]
            and a[6] == b[6]
            and a[7] == b[7]
            and a[4] == b[4]
            and a[9] == b[9]
        )

    def sync_auto_joins(self, start_page: int | None = None) -> None:
        total = len(self.states)
        if not total:
            return
        if len(self._join_tail) != total or len(self._join_stamps) != total:
            self._join_tail = [None] * total
            self._join_stamps = [None] * total
        incremental = start_page is not None
        if incremental:
            stamps = [self._page_stamp(state) for state in self.states]
            dirty_first = total
            dirty_last = -1
            for p in range(total):
                if self._join_tail[p] is None or not self._same_stamp(self._join_stamps[p], stamps[p]):
                    if dirty_first == total:
                        dirty_first = p
                    dirty_last = p
            clamped = max(0, min(start_page, total - 1))
            begin = min(dirty_first, clamped)
            dirty_last = max(dirty_last, clamped)
        else:
            begin = 0
            dirty_last = total - 1
        if begin > 0 and self._join_tail[begin - 1] is not None:
            group_first, group_meta, group_end_page = self._join_tail[begin - 1]
        else:
            begin = 0
            group_first = None
            group_meta = AmountMeta()
            group_end_page = -1
        for page in range(begin, total):
            state = self.states[page]
            old_tail = self._join_tail[page]
            ready_page = state.analyzed and not state.error and state.regions is None and bool(state.tables)
            if not ready_page or state.tables[0].review is None:
                if state.tables and state.tables[0].join_mode == "auto":
                    state.tables[0].joined = False
                    state.tables[0].auto_joined = False
                group_first = None
                group_meta = AmountMeta()
                group_end_page = -1
            else:
                first_table = state.tables[0]
                first_ctx = self.page_context(page, first_table)
                first_meta = extract_amount_meta(first_ctx)
                if page > 0:
                    prev_ok = (previous_ready(self.states, page)
                               and group_end_page == page - 1 and group_first is not None)
                    if first_table.join_mode == "auto":
                        if prev_ok:
                            prev_table = self.states[page - 1].tables[-1]
                            joined = should_auto_join(
                                group_first,
                                self.page_context(page - 1, prev_table),
                                first_ctx,
                                group_meta=group_meta,
                                page_meta=first_meta,
                            )
                        else:
                            joined = False
                        first_table.joined = joined
                        first_table.auto_joined = joined
                    elif first_table.join_mode == "manual_off":
                        first_table.joined = False
                        first_table.auto_joined = False
                    else:
                        first_table.auto_joined = False
                else:
                    first_table.joined = False
                    first_table.auto_joined = False
                    prev_ok = False
                last_table = state.tables[-1]
                if last_table.review is None:
                    group_first = None
                    group_meta = AmountMeta()
                    group_end_page = -1
                elif (len(state.tables) == 1 and prev_ok and first_table.joined
                      and not assess(group_first, first_table.review.document,
                                     first_meta=group_meta, page_meta=first_meta).conflict):
                    group_meta = merge_amount_meta(group_meta, first_meta)
                    group_end_page = page
                else:
                    group_first = last_table.review.document
                    last_ctx = first_ctx if len(state.tables) == 1 else self.page_context(page, last_table)
                    group_meta = first_meta if len(state.tables) == 1 else extract_amount_meta(last_ctx)
                    group_end_page = page
            self._join_tail[page] = (group_first, group_meta, group_end_page)
            self._join_stamps[page] = self._page_stamp(state)
            # 增量同步时，所有脏页及最晚脏页的下一页都须重算；其后出口分组状态与上次一致即可提前停止。
            if (incremental and page > dirty_last and old_tail is not None
                    and old_tail[0] is group_first and old_tail[1] == group_meta and old_tail[2] == group_end_page):
                break

    def toggle_join(self, checked: bool) -> bool:
        table = self.current_table
        if table is None:
            return False
        if checked:
            self.dismissed_conflicts = {k for k in self.dismissed_conflicts if k[0] != self.index}
        table.join_mode = "manual_on" if checked else "manual_off"
        table.joined = checked
        table.auto_joined = False
        self.sync_auto_joins(self.index)
        return True

    @staticmethod
    def conflict_key(conflict) -> tuple:
        return (conflict.page, conflict.anchor_page, conflict.anchor_table, conflict.alignment.conflict)

    def dismiss_conflict(self, conflict) -> None:
        if conflict is not None:
            self.dismissed_conflicts.add(self.conflict_key(conflict))

    def has_table_edits(self, index: int | None = None) -> bool:
        """检查当前页表格是否有未导出的人工修改、确认、校正证据、导出类型覆盖或受影响的手动续表决定。"""
        target = self.index if index is None else index
        state = self.states[target]
        # 改框重算期间，有改字的原表暂存在恢复快照里。
        for table in state.restore or state.tables:
            if (table.join_mode in ("manual_on", "manual_off")
                    and table.exported_join_mode != table.join_mode):
                return True
            if not is_table_ready(table):
                continue
            doc = table.review.document
            if doc != table.exported and any(
                cell.text != cell.original_text or cell.human or cell.corrections
                or cell.confirmed_total or cell.export_type != "auto"
                for row in doc.cells for cell in row
            ):
                return True
        # 重识别当前页会影响以后续页以本页为锚点的手动续表决定。
        for next_index in range(target + 1, len(self.states)):
            next_state = self.states[next_index]
            next_tables = next_state.restore or next_state.tables
            if not next_tables:
                break
            first = next_tables[0]
            if (first.join_mode in ("manual_on", "manual_off")
                    and first.exported_join_mode != first.join_mode):
                return True
            if len(next_tables) != 1 or not first.joined:
                break
        return False

    def sheets(self, pages=None):
        """已分析的表按页序排成工作表，保留每张表对应的原始页和表号。"""
        groups, _ = sheet_groups(self.states, pages)
        result = []
        for members in groups:
            page, index = members[0]
            if self.file_document or len(self.states) > 1:
                name = f"第{page + 1}页-{_table_label(index)}"
            else:
                name = _table_label(index) if len(self.states[page].tables) > 1 else SHEET_NAME
            documents = [self.states[p].tables[i].review.document for p, i in members]
            document = documents[0] if len(documents) == 1 else stack(documents, True)
            result.append((name, document, members))
        return result

    def selection_types(self, page_index: int, table_index: int, document) -> tuple | None:
        """续表选区复制时对齐整表组表后的列语义。"""
        state = self.states[page_index]
        can_join_prev = table_index == 0 and page_index > 0 and state.tables[0].joined
        can_join_next = (
            table_index == len(state.tables) - 1
            and page_index + 1 < len(self.states)
            and bool(self.states[page_index + 1].tables)
            and self.states[page_index + 1].tables[0].joined
        )
        if not can_join_prev and not can_join_next:
            return document.column_types
        position = (page_index, table_index)
        group = next(m for m in sheet_groups(self.states)[0] if position in m)
        if len(group) <= 1:
            return document.column_types
        documents = [self.states[p].tables[i].review.document for p, i in group]
        combined = stack(documents, True).column_types
        return tuple(combined[c] for c in assess(documents[0], document).columns)

    @staticmethod
    def mark_exported(snapshots) -> None:
        for table, document in snapshots:
            table.exported = document
            table.exported_join_mode = table.join_mode

    def failed_pages(self) -> tuple[int, ...]:
        return tuple(i for i, state in enumerate(self.states) if state.error)

    def completed_count(self) -> int:
        return sum(state.analyzed or bool(state.error) for state in self.states)
