"""按识别状态冻结本次导出范围。页索引从零开始，面向用户的页码从一开始。"""

from dataclasses import dataclass, replace

from . import continuation


@dataclass(frozen=True)
class ExportPlan:
    total: int
    completed: tuple[int, ...]
    table_pages: tuple[int, ...]
    waiting: tuple[int, ...]
    failed: tuple[int, ...]
    waiting_tables: int

    @classmethod
    def evaluate(cls, states, *, require_tables: bool = False):
        completed, tables, waiting, failed = [], [], [], []
        waiting_tables = 0
        for page, state in enumerate(states):
            if state.error:
                failed.append(page)
                continue
            pending = sum(table.review is None for table in state.tables)
            deferred = require_tables and state.fallback_deferred
            # 一个框重算时即使同页已有可用表，也不能把半页当成整页导出。
            if not state.analyzed or state.regions is not None or pending or deferred:
                waiting.append(page)
                waiting_tables += pending
            else:
                completed.append(page)
                if state.tables:
                    tables.append(page)
        return cls(len(states), tuple(completed), tuple(tables), tuple(waiting), tuple(failed), waiting_tables)

    @property
    def strategy(self):
        if self.waiting:
            return "choose"
        return "confirm" if self.failed else "export"

    def resolve(self, choice, latest):
        # 选择框内也在识别。等待取最新结果，部分导出保留按钮承诺的页数并补报新失败页。
        if choice == "wait":
            return ("wait" if latest.waiting else latest.strategy), latest
        selected = set(self.completed)
        partial = replace(
            latest,
            completed=tuple(i for i in latest.completed if i in selected),
            table_pages=tuple(i for i in latest.table_pages if i in selected),
            waiting=tuple(sorted((set(self.waiting) | set(latest.waiting)) - set(latest.failed))),
        )
        return ("confirm" if partial.failed else "export"), partial

    @property
    def count(self):
        return f"{len(self.completed)}/{self.total}"

    @property
    def partial_label(self):
        # 文件名不能用斜杠。
        return f"部分（已完成{len(self.completed)}页，共{self.total}页）" if self.waiting or self.failed else ""

    @property
    def failure_warning(self):
        if not self.failed:
            return ""
        numbers = "、".join(str(i + 1) for i in self.failed)
        return f"第 {numbers} 页识别失败，导出结果将不包含这些页面。"

    @property
    def note(self):
        text = ""
        if self.waiting:
            text += f"；{len(self.waiting)} 页还在分析，未包含"
        if self.waiting_tables:
            text += f"；{self.waiting_tables} 张表还在分析，未包含"
        if self.failed:
            text += f"；{len(self.failed)} 页识别失败，未包含"
        return text


def previous_ready(states, page):
    if page == 0:
        return False
    previous = states[page - 1]
    return (previous.analyzed and not previous.error and previous.regions is None
            and bool(previous.tables) and previous.tables[-1].review is not None)


@dataclass(frozen=True)
class ContinuationConflict:
    page: int
    anchor_page: int
    anchor_table: int
    alignment: continuation.Alignment


@dataclass(frozen=True)
class NextPending:
    page: int
    table: int
    cell: tuple[int, int]
    count: int
    wrapped: bool


def _sheet_layout(states, pages=None):
    groups, conflicts = [], {}
    for page in range(len(states)) if pages is None else pages:
        for index, table in enumerate(states[page].tables):
            if table.review is None:
                continue
            if (table.joined and index == 0 and previous_ready(states, page)
                    and groups and groups[-1][-1][0] == page - 1):
                # 连续多页始终按组首定列，不能让漏列的中间页改变后续页的列序。
                start, table_index = groups[-1][0]
                first = states[start].tables[table_index].review.document
                alignment = continuation.assess(first, table.review.document)
                if not alignment.conflict:
                    groups[-1].append((page, index))
                    continue
                conflicts[page] = ContinuationConflict(page, start, table_index, alignment)
            groups.append([(page, index)])
    return groups, conflicts


def sheet_groups(states, pages=None):
    """复制允许取当前可用表。导出仅取选定页，跨过缺页时不能接到更早的表。"""
    groups, conflicts = _sheet_layout(states, pages)
    return groups, {page: item.alignment.conflict for page, item in conflicts.items()}


def continuation_conflict(states, page):
    """返回指定页的续表冲突详情（含锚点页与结构化列冲突），无冲突返回 None。"""
    return _sheet_layout(states)[1].get(page)


def sync_table_continuation(states, groups, page, index):
    """查询跨页待核对前确保目标表的续表验算范围与当前分组一致。"""
    table = states[page].tables[index]
    if table.review is None:
        return
    previous = []
    if table.joined and previous_ready(states, page):
        group = next((g for g in groups if (page, index) in g), None)
        if group is not None:
            pos = group.index((page, index))
            previous = [states[p].tables[i].review.document for p, i in group[:pos]]
    table.review.check_continuation(previous)


def next_pending_target(states, page, table_index):
    """按表序向后扫描其他已识别表的首个待核对项，末页无待核对时折返到前面页。"""
    groups, _ = _sheet_layout(states)
    forward, backward = [], []
    for p, state in enumerate(states):
        if state.error or not state.analyzed or state.regions is not None:
            continue
        for i, table in enumerate(state.tables):
            if table.review is None or (p, i) == (page, table_index):
                continue
            (forward if p > page or (p == page and i > table_index) else backward).append((p, i))
    for wrapped, candidates in ((False, forward), (True, backward)):
        for p, i in candidates:
            sync_table_continuation(states, groups, p, i)
            cells = states[p].tables[i].review.pending_cells()
            if cells:
                return NextPending(p, i, cells[0], len(cells), wrapped)
    return None


def review_completion_note(states):
    """所有已识别表均无待核对项时，严格区分「仍有识别中/失败页」与「全部核对完成」。"""
    plan = ExportPlan.evaluate(states)
    parts = []
    if plan.waiting:
        parts.append(f"{len(plan.waiting)} 页识别中")
    if plan.failed:
        sample = "、".join(f"第 {p + 1} 页" for p in plan.failed[:3])
        suffix = f"（如 {sample}）" if len(plan.failed) > 3 else f"（{sample}）"
        parts.append(f"{len(plan.failed)} 页失败{suffix}")
    if parts:
        return f"当前已识别页无待核对项，尚有 {' / '.join(parts)}"
    return "全部核对完成"
