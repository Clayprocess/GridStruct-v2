"""表格识别窗口：左边对照原图改网格，右边实时看分格结果并改字。

网格任何改动都立即按 OCR 文字框重新分格（不重新识别），人工改过或确认过的格子不会被覆盖。
v1 分成“网格确认”和“结果校对”两个窗口，这里合成一个，改线和改字随时来回切换。
识别文档（图片/PDF 多页）也用这个窗口：每页自动框出有线表格，可在“框选表格”里调整、删除、补框；
每张表单独改网格，导出时一张表一个工作表，跨页续表由用户勾“接上一页”接到上一页最后一张表后面。
"""

import csv
from dataclasses import dataclass, field
from io import StringIO
import logging
from pathlib import Path

from PySide6.QtCore import QDateTime, QItemSelectionModel, QSize, QRect, QSignalBlocker, QStandardPaths, Qt, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPixmap, QKeySequence, QShortcut
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QScrollArea, QSizePolicy, QSpacerItem, QStyledItemDelegate,
    QToolButton, QVBoxLayout, QWidget, QWidgetAction, QMenu,
)

from styles import tokens as T
from ui import (
    AppButton, AppDropdown, AppSegmented, BaseDialog, MessageDialog, StatusLabel, FramelessChrome, ask_confirmation, topmost_button,
    menu_icon, save_error_hint, tinted_icon, show_message, show_toast, standard_window, subscribe_theme, workbench_icon,
)
from ui.motion import unfold_result
from . import docx_export, export
from .capture import copy_capture_table
from .continuation import PageContext, assess, format_conflict_summary, should_auto_join
from .excel import column_types, excel_cell
from .export_plan import (
    ExportPlan, continuation_conflict, next_pending_target, previous_ready, review_completion_note, sheet_groups,
)
from .deskew import detect_skew
from .editor import ADD_HORIZONTAL, ADD_VERTICAL, DELETE, SELECT, GridCanvas
from .grid import STRATEGY_LABELS
from .model import CellMerge, GridSpec, Rect
from .analysis import reading_order, text_source
from .pages import FILE_SUFFIXES, FilePage, ImagePage
from .regions import RegionCanvas, region_label
from .review import TableReview
from .amounts import clean_excel_amount, preview_amount
from .workbench import AMOUNT_ROLE, AmountDelegate, SelectionSummary, TablePicker, TableTabs
from .summary import summarize
from .result_view import ResultTable
from .reference import TableReference, TextReference
from .spatial import WorkbenchSplit, ToolRow
from .panes import RecentFiles, TextPane, UploadFrame
from .document import carry_edits, import_draft, page_text, same_structure
from .document_reference import DocumentReference
from .document_view import DocumentPane
from .layout import ColumnGroup, TableBlock, TextBlock, build_page_layout

TOOLS = (
    (SELECT, "选择与拖线", "mouse-pointer-2", "S"),
    (ADD_HORIZONTAL, "添加横线（也可 Shift+单击）", "table-rows-split", "H"),
    (ADD_VERTICAL, "添加竖线（也可 Ctrl+单击）", "table-columns-split", "V"),
    (DELETE, "删除网格线（也可 Alt+单击）", "eraser", "D"),
)
STAGES = {
    "loading": "正在准备识别引擎（首次使用稍慢）…",
    "recognizing": "正在识别文字…",
    "structure": "正在分析表格结构…",
}
TEXT_SOURCES = {"pdf_text": "PDF 文字层", "ocr": "图像识别", "hybrid": "PDF 文字层 + 局部识别"}
AUDIT_FILTER = "Excel 工作簿（附带溯源批注） (*.xlsx)"
EXCEL_FILTERS = f"Excel 工作簿 (*.xlsx);;{AUDIT_FILTER}"
EXPORT_FILTERS = f"{EXCEL_FILTERS};;CSV (*.csv);;网页 (*.html)"
MULTI_EXPORT_FILTERS = f"{EXCEL_FILTERS};;网页 (*.html)"
REGION_HINT = "可连续画框或调整边界，Delete 删除，再点「框选表格」或 Esc 完成。"


def _key(rect):
    return None if rect is None else (rect.x(), rect.y(), rect.width(), rect.height())


def _to_rect(rect):
    return None if rect is None else Rect(rect.x(), rect.y(), rect.x() + rect.width(), rect.y() + rect.height())


@dataclass
class _TableState:
    """页里一张表的分析结果与校对进度。rect 为它在整页里的位置；review 为 None 表示还在分析。"""
    rect: object = None
    review: TableReview | None = None
    suggestion: object = None
    message: str = ""
    scheme: int = 0
    cell: tuple = ()
    frozen: tuple = (0, 0)
    scope_suggestions: dict = field(default_factory=dict)
    resized_from: object = None  # 原框改大小时保留原表及其校对历史。
    exported: object = None
    joined: bool = False  # 实际是否接上上一页（按钮选中态的唯一真值）
    join_mode: str = "auto"  # "auto" | "manual_on" | "manual_off"
    auto_joined: bool = False

    def __post_init__(self):
        if self.joined and self.join_mode == "auto":
            self.join_mode = "manual_on"


@dataclass
class _PageState:
    """一页的分析结果；翻页时画布重建，这些留着。"""
    tokens: tuple | None = None  # 整页文字框；改框后重新分析只跑结构，不重跑 OCR
    tables: list = field(default_factory=list)
    current: int = 0
    stage: str = STAGES["recognizing"]
    error: str = ""
    queued: bool = False
    regions: list | None = None  # 等着按新框重新分析的区域
    restore: list | None = None  # 与 regions 同时有值：改框前的表格，重新分析失败时原样恢复
    included: str | None = None  # 用户明确选择按表格展示的兜底区域。
    text_source: str = ""
    page_height: int = 0

    @property
    def table(self):
        return self.tables[self.current] if self.tables else None

    @property
    def analyzed(self):
        return self.tokens is not None

    @property
    def can_edit_regions(self):
        # 每页只有一份重算队列和恢复快照，收到结果前不能再次改框。
        return self.analyzed and self.regions is None


def _ready(table):
    return table is not None and table.review is not None


def _is_multi_pdf(page):
    return isinstance(page, FilePage) and isinstance(page.source, QPdfDocument) and page.source.pageCount() > 1


class TableDialog(BaseDialog):
    # 用户改了表格框，有页面要重新分析；后台服务空闲时取走（table/controller.py）。
    analysisRequested = Signal()
    filesRequested = Signal(list)
    pasteRequested = Signal()

    def __init__(self, source, parent=None, *, text_document=None, initial_mode="text", topmost_key="window/table_topmost"):
        """source 为一张 QImage（截图/贴图），或识别文档的页面列表（table/pages.py）。"""
        super().__init__(parent)
        self.pages = [ImagePage(source)] if isinstance(source, QImage) else list(source)
        self._states = [_PageState() for _page in self.pages]
        self._pending_export = None
        self.finished.connect(self._cancel_export)
        self._stamp_alternates = {}
        self._index = 0
        # 识别文档的工作表按“第N页-表M”命名；截图、贴图只有一张图，按“表M”。
        self._file_document = (isinstance(self.pages[0], FilePage) if self.pages else text_document is None)
        self.has_source = self._file_document or bool(self.pages)
        self.entry_document = text_document
        if text_document is not None:
            text_document.changed.connect(self._entry_changed)
        self.mode = initial_mode
        self.setWindowTitle("GridStruct-V2")
        self._text_panes = {}
        self.text_pane = None
        self._table_pane = None
        self._table_dirty = True
        self._shown_once = False
        standard_window(self)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(*T.WORKBENCH_MAX_SIZE)
        self.setObjectName("TableWorkbench")
        self._amount_preview = {}
        self._active_conflict = None
        self._dismissed_conflicts = set()
        self._conflict_bar = None
        self._mode = QApplication.instance().property("theme_mode") or "light"
        self._canvas = None
        self._syncing = False
        self._syncing_tabs = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.space = WorkbenchSplit(self)
        self._zoom = self.space
        layout.addSpacing(T.WORKBENCH_PILL_HEIGHT + 2 * T.SPACE_2)
        layout.addWidget(self.space, 1)
        self._stack = self.space.result
        self._stack.setObjectName("CardPages")
        self._mode_bar = AppSegmented(
            [("文档", "text"), ("表格", "table")], self,
            shortcuts={"text": "Ctrl+Tab", "table": "Ctrl+Tab"} if self.has_source else None,
            icons={"text": "mode-text", "table": "table"})
        self._mode_bar.button(self.mode).setChecked(True)
        if not self.has_source:
            self._mode_bar.button("table").setEnabled(False)
            self._mode_bar.button("table").setToolTip("当前记录不含原图，无法切换至表格识别")
            self._mode_bar.button("text").setToolTip("文档识别")
        # 置顶菜单复用原来的 Win32 切换与设置持久化，不显示额外图钉。
        self._pin = topmost_button(self, topmost_key)
        self._pin.setParent(self)
        self._pin.hide()
        self._mode_bar.activated.connect(self.set_mode)
        result = self.space.panes["result"].header
        result.addWidget(self._mode_bar)
        self._header_tools = QHBoxLayout()
        result.addLayout(self._header_tools, 1)
        self._header_tools.addStretch()
        # 冲突处理与纳入表格互斥，放在模式旁，给底栏留出识别进度和提示的位置。
        self._resolve = AppButton("改用文档版式")
        self._resolve.clicked.connect(self._resolve_draft)
        self._include = AppButton("纳入校对表格")
        self._include.clicked.connect(self._include_fallback)
        result.addWidget(self._resolve)
        result.addWidget(self._include)
        self._source_name = StatusLabel()
        self._source_name.setObjectName("SourceName")
        self._source_name.setTextFormat(Qt.PlainText)
        source = self.space.panes["source"].header
        source.addWidget(self._source_name, 1)
        for key in ("source", "result", "reference"):
            card = self.space.panes[key]
            menu = self._tool_button("更多" if key == "result" else "调整分栏顺序", "more")
            menu.clicked.connect(lambda checked=False, k=key, b=menu: self.space._menu(k, b.geometry().bottomLeft()))
            card.menu_button = menu
            card.header.addWidget(menu)
        self._waiting = QWidget()
        self._wait_label = QLabel(self._waiting)
        self._wait_label.setWordWrap(True)
        self._wait_label.setAlignment(Qt.AlignCenter)
        waiting = QVBoxLayout(self._waiting)
        waiting.setContentsMargins(0, 0, 0, 0)
        waiting.addWidget(self._wait_label, 1)
        self._waiting.notice = QHBoxLayout()
        self._waiting.notice.addStrut(T.WORKBENCH_PILL_HEIGHT)
        self._waiting.notice.addStretch()
        waiting.addLayout(self._waiting.notice)
        self._stack.addWidget(self._waiting)
        for number, key in enumerate(self.space.panes, 1):
            QShortcut(f"Ctrl+{number}", self, self.space.switches.button(key).click).setAutoRepeat(False)
        QShortcut(QKeySequence("Ctrl+0"), self, self.space.reset)
        if self.has_source:
            QShortcut("Ctrl+Tab", self, lambda: self._mode_bar.button(
                "text" if self.mode == "table" else "table").click())
        self.setAcceptDrops(True)
        self._drop_hint = QLabel(self)
        self._drop_hint.setObjectName("DocumentDropHint")
        self._drop_hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._drop_hint.hide()
        QShortcut("Ctrl+O", self, self._choose_file).setAutoRepeat(False)
        self._progress = self.space.panes["result"].progress
        self._translation_progress = self.space.panes["reference"].progress
        self._page_count = StatusLabel()
        self._page_count.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._failed_pages = QLabel()
        self._failed_pages.setObjectName("FailedPagesLink")
        self._failed_pages.setTextFormat(Qt.RichText)
        self._failed_pages.setOpenExternalLinks(False)
        self._failed_pages.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
        self._failed_pages.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._failed_pages.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        self._failed_pages.linkActivated.connect(self._open_failed_page)
        self._failed_pages.hide()
        self._retry_page = AppButton("重试此页", kind="secondary", icon="rotate-cw")
        self._retry_page.clicked.connect(lambda: self.retry_page())
        self._retry_page.hide()
        self._text_source = StatusLabel()
        self._text_source.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._stack.currentChanged.connect(self._sync_result_actions)
        self._sync_result_actions()
        self.finished.connect(self._progress.hide)
        self.finished.connect(self._page_count.hide)
        self.finished.connect(self._failed_pages.hide)
        self.finished.connect(self._retry_page.hide)
        if self.pages:
            self._setup_pages()
        elif self._file_document:
            self._show_upload()
        else:
            self._show_text_page()

        subscribe_theme(self._refresh_theme, initial=False)
        # 顶栏都在拖窗层上，只有按钮截获点击；标题和空白交给 Chrome 拖动。
        self.chrome = FramelessChrome(self)
        title = QHBoxLayout(self.chrome)
        title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        title.setContentsMargins(T.SPACE_4, T.SPACE_2, 3 * T.WORKBENCH_PILL_HEIGHT + 2 * T.SPACE_2, T.SPACE_2)
        title.setSpacing(0)
        brand = QLabel("GridStruct-V2")
        brand.setObjectName("WorkbenchTitle")
        brand.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(brand)
        title.addSpacing(T.SPACE_4)
        # 原图栏可以收起或换位，打开文件始终留在窗口左上角。
        opener = AppButton("打开文件", kind="icon", icon="folder-open", shortcut="Ctrl+O")
        opener.clicked.connect(self._choose_file)
        title.addWidget(opener)
        title.addSpacing(T.SPACE_2)
        gear = self._tool_button("设置 · 右键置顶", "settings", self._settings)
        gear.setContextMenuPolicy(Qt.CustomContextMenu)
        gear.customContextMenuRequested.connect(self._title_menu)
        title.addWidget(gear)
        title.addSpacing(T.SPACE_2)
        title.addWidget(self.space.switches)
        # Chrome 覆盖在窗口上，主布局需要单独预留顶栏的最小宽度。
        layout.addItem(QSpacerItem(title.sizeHint().width(), 0))

    def _sync_result_actions(self):
        self.sync_translation()
        pane = self._stack.currentWidget()
        if self._header_tools.count() > 1:
            self._header_tools.takeAt(0).widget().hide()
        if isinstance(pane, TextPane):
            self._header_tools.insertWidget(0, pane._tools, 1)
            pane._tools.show()
        if self._table_pane:
            table = pane is self._table_pane
            self._grid_button.setVisible(table)
            self._regions_button.setVisible(table)
            if table:
                self._header_tools.insertWidget(0, self._review_tools, 1)
                self._review_tools.setVisible(self._review is not None)
        self._include.hide()
        self._resolve.hide()
        pane.notice.insertWidget(0, self._page_count)
        pane.notice.insertWidget(1, self._failed_pages)
        pane.notice.insertWidget(3 if pane is self._table_pane else 2, self._text_source)
        if pane is self._table_pane:
            retry_index = pane.notice.indexOf(self._export)
        elif isinstance(pane, (DocumentPane, TextPane)):
            retry_index = pane.notice.indexOf(pane._copy)
        else:
            retry_index = pane.notice.count()
        pane.notice.insertWidget(retry_index, self._retry_page)
        self._page_count.setVisible(not self._progress.isHidden())
        self._sync_failed_pages()
        self._sync_text_source()

    def _sync_text_source(self):
        source = self._state.text_source if self.pages else ""
        self._text_source.setText(TEXT_SOURCES.get(source, ""))
        summarizing = self._stack.currentWidget() is self._table_pane and not self._summary.isHidden()
        self._text_source.setVisible(bool(source) and not summarizing)

    @property
    def is_upload(self):
        # 纯文字记录也没有图片页，但已有可编辑的正文。
        return self._file_document and not self.pages

    def _show_upload(self):
        self._mode_bar.setEnabled(False)
        self._source_name.setText("原图")
        self._upload = UploadFrame()
        body = QVBoxLayout(self._upload)
        body.setSpacing(T.SPACE_3)
        body.setAlignment(Qt.AlignCenter)
        self._upload_icon = QLabel()
        self._refresh_upload_icon()
        body.addWidget(self._upload_icon, 0, Qt.AlignHCenter)
        hint = QLabel("拖入图片或 PDF，或按 Ctrl+V 粘贴")
        hint.setProperty("class", "muted")
        body.addWidget(hint, 0, Qt.AlignHCenter)
        self._select_file = AppButton("选择文件", kind="primary", shortcut="Ctrl+O")
        self._select_file.clicked.connect(self._choose_file)
        body.addWidget(self._select_file, 0, Qt.AlignHCenter)
        self.recent = RecentFiles()
        self._source_min_height = self.space.panes["source"].minimumHeight()
        self._empty_source = QWidget()
        self._empty_source.setMaximumWidth(T.WORKBENCH_SOURCE_MIN)
        column = QVBoxLayout(self._empty_source)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(T.SPACE_4)
        column.addWidget(self._upload, 1)
        column.addWidget(self.recent)
        layout = QHBoxLayout(self.space.waiting)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch()
        layout.addWidget(self._empty_source, 1, Qt.AlignVCenter)
        layout.addStretch()
        self._select_file.setFocus()

    def set_recent_paths(self, paths):
        self.recent.set_paths(paths)
        # 有记录时让 Qt 按内容计算高度，固定下限会覆盖 minimumSizeHint，挤掉最后一行。
        self.space.panes["source"].setMinimumHeight(0 if paths else self._source_min_height)

    def _refresh_upload_icon(self):
        side = T.WORKBENCH_PILL_HEIGHT
        icon = tinted_icon("upload", T.GEMINI[self._mode]["note"])
        self._upload_icon.setPixmap(icon.pixmap(QSize(side, side), self.devicePixelRatioF()))

    def _choose_file(self):
        self.filesRequested.emit([])

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not urls or not all(url.isLocalFile() for url in urls) or not event.possibleActions() & Qt.CopyAction:
            event.ignore()
            return
        if not any(Path(url.toLocalFile()).suffix.lower() in FILE_SUFFIXES for url in urls):
            hint = "仅支持图片或 PDF 文件"
        else:
            hint = "松开以打开文件" if self.is_upload else "松开以在新窗口打开"
        self._drop_hint.setText(hint)
        self._drop_hint.adjustSize()
        self._drop_hint.move((self.width() - self._drop_hint.width()) // 2, self.space.y() + T.SPACE_3)
        self._drop_hint.raise_()
        self._drop_hint.show()
        self.dragMoveEvent(event)

    def dragMoveEvent(self, event):
        # 仅打开文件，即使来源默认请求移动，也不能向资源管理器报告已移动。
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def dragLeaveEvent(self, event):
        self._drop_hint.hide()

    def dropEvent(self, event):
        self._drop_hint.hide()
        self.dragMoveEvent(event)
        self.filesRequested.emit([url.toLocalFile() for url in event.mimeData().urls()])

    def load_document(self, pages):
        """首次选文件才建立页面状态。已有文档的再打开由控制器交给独立窗口。"""
        self._empty_source.hide()
        self._empty_source.deleteLater()
        self.space.panes["source"].setMinimumHeight(self._source_min_height)
        self._mode_bar.setEnabled(True)
        self.pages = pages
        self._cancel_export()
        self._states = [_PageState() for _page in pages]
        self._setup_pages()
        self.analysisRequested.emit()

    def _setup_pages(self):
        self._multi_pdf = any(_is_multi_pdf(page) for page in self.pages)
        for page, state in zip(self.pages, self._states):
            if page.results is not None:
                state.text_source = text_source(page.results)
        source = self.space.panes["source"].header
        if len(self.pages) > 1:
            self._page_tools = ToolRow(self.space)
            self._previous_page = self._tool_button("上一页 (Alt+←)", "chevron-left", lambda: self.show_page(self._index - 1))
            self._next_page = self._tool_button("下一页 (Alt+→)", "chevron-right", lambda: self.show_page(self._index + 1))
            self._page_input = QLineEdit()
            self._page_input.setFixedWidth(44)
            source.insertWidget(source.indexOf(self._source_name) + 1, self._page_tools)
            self._page_input.setObjectName("TablePageInput")
            self._page_input.setAlignment(Qt.AlignCenter)
            self._page_input.setAccessibleName("页码")
            self._page_input.returnPressed.connect(self._jump_to_page)
            self._page_total = QLabel(f"/ {len(self.pages)}")
            self._page_total.setObjectName("TablePageTotal")
            self._page_tools.group(self._previous_page, self._page_input, self._page_total, self._next_page)
            QShortcut("Alt+Left", self, self._previous_page.click)
            QShortcut("Alt+Right", self, self._next_page.click)

        self.show_page(0)

    def hideEvent(self, event):
        self.space.dismiss()
        super().hideEvent(event)

    def _settings(self):
        from settings import SettingsDialog
        SettingsDialog.open_shared(getattr(QApplication.instance(), "apply_hotkeys", None))

    def _title_menu(self):
        menu = QMenu(self)
        menu.setObjectName("ActionChecks")
        pin = self._pin
        action = menu.addAction(menu_icon("pin"), "窗口置顶", pin.click)
        action.setCheckable(True)
        action.setChecked(pin.isChecked())
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.cursor().pos())

    @Slot(str)
    def _refresh_theme(self, mode):
        self._mode = mode
        self.update()
        for card in self.space.panes.values():
            card.update()
        if self.is_upload:
            self._refresh_upload_icon()
            self.recent.refresh_icons()
        # 从文字入口打开时，表格面板要到首次切换才创建。
        if self._table_pane is None:
            return
        icon = workbench_icon("table", mode)
        for index in range(self._tabs.count()):
            self._tabs.setTabIcon(index, icon)
        self._table.viewport().update()

    def _build_table_pane(self):
        self._table_pane = QWidget()
        self._table_pane.setObjectName("TableReviewPane")
        self._stack.addWidget(self._table_pane)
        self._source_pane = QWidget()
        self.space.source.addWidget(self._source_pane)
        self._area = QScrollArea(self._source_pane)
        self._area.setObjectName("TableCanvasArea")
        self._area.setAlignment(Qt.AlignCenter)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._table = ResultTable(self._selection_document, self._table_pane)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._cell_menu)
        self._table.batchEdit.connect(self._batch_edit)
        self._table.pasteCells.connect(self._paste_cells)
        self._table.freezeChanged.connect(self._remember_freeze)
        self._table.headerMenu.connect(self._header_menu)
        delegate = AmountDelegate(self._table)
        delegate.editing.connect(self._cell_editing)
        self._table.setItemDelegate(delegate)
        self._table.setWordWrap(True)
        self._table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                    | QAbstractItemView.AnyKeyPressed)
        self._table.itemChanged.connect(self._item_changed)
        self._table.currentCellChanged.connect(self._table_cell_changed)

        self._table.geometryChanged.connect(self.space.schedule)
        self._table.reveal.connect(self.space.reveal_cursor)
        self._build_toolbar()
        self._build_table_bar()
        self._build_review_tools()
        self._build_conflict_bar()
        self._table.itemSelectionChanged.connect(self._selection_changed)

        source = QVBoxLayout(self._source_pane)
        body = QVBoxLayout(self._table_pane)
        for layout in (source, body):
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(T.SPACE_2)
        source.addWidget(self._area, 1)
        body.addWidget(self._conflict_bar)
        body.addWidget(self._table, 1)
        body.addLayout(self._build_footer())

        for sequence, slot in ((QKeySequence.Undo, self._undo), ("Ctrl+Y", self._redo),
                               ("Ctrl+Return", self._confirm), ("Ctrl+Enter", self._confirm)):
            shortcut = QShortcut(sequence, self._table_pane, lambda action=slot: self._review_command(action))
            shortcut.setAutoRepeat(False)
        for sequence, button in (("Ctrl+S", self._export), ("Ctrl+Shift+C", self._copy_button)):
            QShortcut(sequence, self._table_pane, button.click).setAutoRepeat(False)
        self._cancel_amount_shortcut = QShortcut(QKeySequence("Escape"), self._table_pane, self._cancel_amounts)
        self._cancel_amount_shortcut.setEnabled(False)
        self._next_shortcut = QShortcut(QKeySequence("F8"), self._table_pane,
                                        lambda: self._review_command(self._next_pending))
        self._next_shortcut.setAutoRepeat(False)
        # 翻页会换画布，工具快捷键挂在外层滚动区，焦点在任何一页的画布上都生效。
        for tool, _label, _icon, key in TOOLS:
            QShortcut(QKeySequence(key), self._area, lambda value=tool: self._tool_buttons[value].click(),
                      context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("R"), self._area, self._regions_button.click, context=Qt.WidgetWithChildrenShortcut)

    def _settle_table(self):
        if self._regions_mode:
            self._regions_button.setChecked(False)
        elif isinstance(self._canvas, GridCanvas):
            self._canvas.set_tool(self._canvas.tool)
        self.space.stop()
        self._save_position()

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous() and not self._shown_once:
            self._shown_once = True
            # 所有入口只在首次显示时提交，已有草稿也只用原始文字框分析结构。
            if self.pages and not self._state.analyzed and not self._state.queued:
                self.analysisRequested.emit()
            # 此时原生窗口已创建，可从目标屏的工作区扣除真实标题栏和边框。
            if self.size() == QSize(*T.WORKBENCH_MAX_SIZE):
                # QWidget.screen() 会让 PySide6 在关窗时一并释放截图和录屏共用的屏幕包装对象。
                screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
                bounds = screen.availableGeometry()
                margins = self.windowHandle().frameMargins()
                self.resize((bounds.size() * .8).boundedTo(bounds.size().shrunkBy(margins)))
                frame = self.frameGeometry()
                frame.moveCenter(bounds.center())
                self.move(max(frame.left(), bounds.left()), max(frame.top(), bounds.top()))
            self.space.arrange()

    def keyPressEvent(self, event):
        # 弹出菜单和单元格委托先处理按键，剩下的 Esc 只取消本窗口内的操作。
        if self.space.composing:
            event.ignore()
            return
        if (self.is_upload
                and event.key() == Qt.Key_V and event.modifiers() == Qt.ControlModifier):
            self.pasteRequested.emit()
            return
        if event.key() != Qt.Key_Escape:
            super().keyPressEvent(event)
            return
        event.accept()
        if self.space.dismiss() or self.is_upload:
            return
        if self._pending_export:
            self._cancel_export()
        elif self.mode == "text":
            if self.text_pane is not None:
                self.text_pane.cancel_selection()
        elif self._amount_preview:
            self._cancel_amounts()
        elif self._regions_mode:
            # Esc 只撤销未松手的预览；已完成的多张框和主动切换一样一次结算。
            self._canvas.cancel_drag()
            self._regions_button.setChecked(False)
        else:
            self.space.stop()
            if not self._canvas.cancel_action():
                self._table.clearSelection()

    def _display_table_pane(self):
        if self._table_pane is None:
            self._build_table_pane()
        if self._table_dirty:
            self._show_table()
            self._table_dirty = False
        else:
            self.space.set_preview(self._source_pane, self._area)
        self._stack.setCurrentWidget(self._table_pane)
        self.space.schedule()

    def _show_text_page(self, image=None, *, chosen_layout=None):
        from ocr import OCRDocument
        page = self.pages[self._index] if self.pages else None
        document = self.entry_document if self._index == 0 else None
        pane = self._text_panes.get(self._index)
        first_display = pane is None
        waiting = page is not None and document is None and page.results is None
        if waiting and self._state.error:
            self._show_wait(self._failure_message())
            return
        pixmap = None
        if page is not None:
            try:
                if image is None:
                    image = page.render()
            except ValueError as exc:
                self._show_wait(f"无法打开本页原图：{exc}")
                return
            if waiting:
                self._show_wait(self._state.stage, image)
                return
            pixmap = QPixmap.fromImage(image)
        if pane is not None:
            document = pane._document
        elif document is None:
            document = OCRDocument(page.results)
        if page is not None and self._state.regions is not None:
            self._show_wait(STAGES["structure"])
            return
        layout, pending = (chosen_layout, None) if chosen_layout else self._page_layout(page, pixmap, document, pane)
        # 只更新仍对应本窗旧版式的共享草稿，不能覆盖其他窗口的全文修改。
        refresh_draft = (document is self.entry_document and isinstance(pane, DocumentPane)
                         and document.draft is not None and document.draft == page_text(pane.layout_page))
        if pane and (isinstance(pane, DocumentPane) != bool(layout)
                     or layout and not same_structure(pane.layout_page, layout)):
            self._remove_pane()
            pane = None
        if pane is None:
            prefix = f"第 {self._index + 1} 页 · " if len(self.pages) > 1 else ""
            if layout:
                pane = DocumentPane(document, pixmap, layout, compact=self._state.text_source == "hybrid")
                pane.openTable.connect(self._open_block)
                if document is self.entry_document:
                    pane.changed.connect(self._share_edits)
            else:
                pane = TextPane(document, pixmap, page_prefix=prefix)
            pane.word.clicked.connect(self._export_word)
            QShortcut("Ctrl+S", pane, self.export_text).setAutoRepeat(False)
            self._text_panes[self._index] = pane
            self._stack.addWidget(pane)
            if page is not None:
                self.space.source.addWidget(pane.preview)
        else:
            if isinstance(page, FilePage):
                pane.set_source_pixmap(pixmap)
            if layout:
                pane.refresh(layout)
        if layout:
            # set_draft 同步触发 _entry_changed，必须先让面板持有新树。
            if refresh_draft:
                document.set_draft(page_text(layout))
        else:
            pane.pending_layout = pending
            pane.word.setVisible(pending is not None and pane.has_history)
            if pending and not pane.has_history:
                pane._status.setText("草稿无法自动分块，当前保留全文，未套用校对表格")
        self.text_pane = pane
        self._stack.setCurrentWidget(pane)
        if first_display and document.draft is None and (document or layout):
            unfold_result(pane.body if layout else pane._text)
        self._resolve.setVisible(pending is not None)
        self._include.setVisible(bool(layout) and any(t.review.document.source == "fallback"
                                                      and t.review.region_id in layout.pending_regions for t in self._state.tables))
        self.space.set_preview(pane.preview if pixmap else self.space.waiting, pane.preview if pixmap else None)

    def _share_edits(self):
        # 截图卡和贴图只接收页面投影，返回表格校对时仍按来源合并。
        self.entry_document.set_draft(page_text(self.sender().layout_page))

    def _entry_changed(self):
        pane = self._text_panes.get(0)
        if (isinstance(pane, DocumentPane) and self.sender() is self.entry_document
                and self.entry_document.text() != page_text(pane.layout_page)):
            # 别的窗口改了同一份全文，不再沿用本窗旧树。
            self._remove_pane()
            if self.mode == "text":
                self._show_text_page()

    def _include_fallback(self):
        self._state.included = next(t.review.region_id for t in self._state.tables
                                    if t.review.document.source == "fallback")
        self._show_text_page()

    def _page_layout(self, page, pixmap, document, pane):
        """返回可直接展示的版式，或保留全文编辑器、等待用户选择的原始版式。"""
        if page is None or not self._state.analyzed:
            return None, None
        reviews = [t.review for t in self._state.tables]
        try:
            layout = build_page_layout(page, pixmap.size().toTuple(), self._state.tokens, reviews,
                                       included=self._state.included)
        except ValueError as exc:
            show_toast(f"无法核对版式来源，已保留全文：{exc}")
            return None, None
        if isinstance(pane, DocumentPane):
            updated = carry_edits(layout, pane.layout_page)
            if updated is None:
                document.set_draft(page_text(pane.layout_page))
                return None, layout
            return updated, None
        # 旧截图的普通全文仍与截图卡、贴图共享原生编辑器及撤销栈。
        if not layout.blocks or (document is self.entry_document and not layout.pending_regions and not any(
                isinstance(b, (ColumnGroup, TableBlock)) for b in layout.blocks)):
            return None, None
        # 分块会销毁全文编辑器。即使已撤销回原文，Qt 仍可能持有重做记录。
        if pane and pane.has_history:
            return None, layout
        if document.draft is not None:
            updated = import_draft(layout, document)
            return (updated, None) if updated else (None, layout)
        return layout, None

    def _resume_layout(self):
        # 输入法提交事件须先交给旧编辑器写回全文。
        if self.mode == "text" and self._state.analyzed and not self.space.composing:
            self._show_text_page()

    def _remove_pane(self):
        self._cancel_export()
        pane = self._text_panes.pop(self._index)
        self.space.dismiss()
        self._stack.removeWidget(pane)
        self.space.source.removeWidget(pane.preview)
        if isinstance(pane, TextPane):
            pane._tools.deleteLater()
        pane.preview.deleteLater()
        pane.deleteLater()

    def _resolve_draft(self):
        pane = self.text_pane
        document = pane._document
        # 分析完成后用户可能继续改字或撤销，按点击时的全文重新匹配。
        layout = pane.pending_layout if document.draft is None else import_draft(pane.pending_layout, document)
        if layout is None:
            message = (f"将清除全文草稿并使用校对表格。\n\n草稿\n{document.text()}\n\n文档\n"
                       f"{page_text(pane.pending_layout)}")
        else:
            message = "将保留正文修改并按文档版式显示。切换后无法撤销或重做之前的全文编辑。"
        if not ask_confirmation(self, "改用文档版式", message, confirm_text="改用文档", destructive=True):
            return
        if layout is None:
            document.set_layout(document.layout)
            layout = pane.pending_layout
        self._show_text_page(chosen_layout=layout)

    def _open_block(self, region_id):
        self.set_mode("table")
        self._select_table(next(i for i, t in enumerate(self._state.tables) if t.review.region_id == region_id))

    def _show_wait(self, message, image=None):
        self.text_pane = None
        self._wait_label.setText(self._page_prefix() + message)
        self._stack.setCurrentWidget(self._waiting)
        self.space.waiting.image = image
        self.space.waiting.update()
        self.space.set_preview(self.space.waiting, None)

    def apply_text_results(self, results, page, image):
        """只在正在等文字的那一页创建编辑器，迟到或重试的回调不能覆盖草稿。"""
        self.pages[page].results = results
        self._states[page].text_source = text_source(results)
        if page == self._index:
            self._sync_text_source()
        if self.mode == "text" and page == self._index and self.text_pane is None:
            self._show_text_page(image)

    def set_mode(self, mode):
        if self.space.composing or mode == self.mode or mode not in ("text", "table") or not self.pages:
            self._mode_bar.button(self.mode).setChecked(True)
            return
        self._cancel_export()
        self.space.remember_center()
        if self.mode == "table":
            self._settle_table()
        if self.text_pane is not None and self.pages and isinstance(self.pages[self._index], FilePage):
            self.text_pane.set_source_pixmap(None)
        self.space.dismiss()
        self.space.stop()
        self.mode = mode
        self._mode_bar.button(mode).setChecked(True)
        if mode == "text":
            self._show_text_page()
        else:
            self.text_pane = None
            self._display_table_pane()
            if not self._state.queued and not self._state.analyzed:
                self.analysisRequested.emit()

    @property
    def _state(self):
        return self._states[self._index]

    @property
    def _current(self):
        return self._state.table

    @property
    def _review(self):
        table = self._current
        return None if table is None or self._regions_mode else table.review

    # ---- 构造 ----

    def _tool_button(self, label, icon_name, slot=None, checkable=False):
        button = AppButton(label, kind="icon", icon=icon_name)
        button.setAccessibleName(label)
        button.setCheckable(checkable)
        if slot is not None:
            button.clicked.connect(slot)
        return button

    def _label_button(self, text, icon, slot=None, checkable=False, tip=None):
        kind = "primary" if icon == "copy" else "secondary"
        button = AppButton(text, kind=kind, icon=icon)
        button.setToolTip(tip or text)
        button.setCheckable(checkable)
        if slot is not None:
            button.clicked.connect(slot)
        return button

    def _build_toolbar(self):
        card = self.space.panes["source"]
        self._regions_button = self._tool_button("框选表格 (R)", "square-dashed", checkable=True)
        self._grid_button = self._tool_button("编辑网格与切换方案", "pencil")
        for button in (self._regions_button, self._grid_button):
            card.header.insertWidget(card.header.indexOf(card.menu_button), button)
        menu = QMenu(self._grid_button)
        self._grid_button.clicked.connect(lambda: menu.popup(self._grid_button.mapToGlobal(
            self._grid_button.rect().bottomLeft())))
        action = QWidgetAction(menu)
        self._source_tools = ToolRow(menu)
        action.setDefaultWidget(self._source_tools)
        menu.addAction(action)
        self._regions_button.toggled.connect(self._toggle_regions)
        self._schemes = AppDropdown()
        self._schemes.setAccessibleName("切换网格方案")
        self._schemes.setToolTip("切换网格方案")
        self._schemes.value_changed.connect(self._scheme_chosen)
        self._tools = QButtonGroup(self)
        self._tools.setExclusive(False)
        self._tool_buttons = {}
        for tool, label, icon_name, key in TOOLS:
            button = self._tool_button(f"{label} ({key})", icon_name, checkable=True)
            button.clicked.connect(lambda _checked=False, value=tool: self._choose_tool(value))
            self._tools.addButton(button)
            self._tool_buttons[tool] = button
        # 选择是默认状态；不再单独占用一个常驻按钮。
        self._tool_buttons[SELECT].setParent(self)
        self._tool_buttons[SELECT].hide()
        self._source_tools.group(*(self._tool_buttons[t] for t in (ADD_HORIZONTAL, ADD_VERTICAL, DELETE)))
        self._merge = self._tool_button("合并单元格 (M)", "table-cells-merge", lambda: self._canvas.merge_selected())
        self._split = self._tool_button("取消合并 (U)", "table-cells-split", lambda: self._canvas.split_selected())
        self._source_tools.group(self._merge, self._split)
        self._undo_button = self._review_button("撤销", "undo-2", self._undo, "撤销 (Ctrl+Z)")
        self._redo_button = self._review_button("重做", "redo-2", self._redo, "重做 (Ctrl+Y)")
        self._source_tools.group(self._undo_button, self._redo_button)
        self._source_tools.group(self._schemes)
        for button in self._source_tools.findChildren(AppButton):
            button.clicked.connect(menu.close)
        self._schemes.value_changed.connect(menu.close)
        self._grid_button.hide()
        self._regions_button.hide()

    def _choose_tool(self, tool):
        target = SELECT if self._canvas.tool == tool else tool
        if target != SELECT:
            self.space.dismiss()
        self._canvas.set_tool(target)
        self._sync_tool_buttons()

    def _sync_tool_buttons(self):
        for tool, button in self._tool_buttons.items():
            button.setChecked(isinstance(self._canvas, GridCanvas) and self._canvas.tool == tool)

    def _build_table_bar(self):
        self._tabs = TableTabs()
        self._table_picker = TablePicker(self._table_pane, self._tabs)
        self._picker_page = None
        self._tabs.currentChanged.connect(self._select_table)
        self._join = self._tool_button("接上一页", "combine", checkable=True)
        self._join.toggled.connect(self._join_toggled)

    def _review_button(self, label, icon, action, tip):
        def command():
            self._review_command(action, clicked=True)

        if icon in ("copy", "export"):
            button = self._label_button(label, icon, command, tip=tip)
        else:
            button = self._tool_button(tip, icon, command)
        # 鼠标按下时不能先让原生编辑框失焦提交；保留键盘遍历。
        button.setFocusPolicy(Qt.TabFocus)
        return button

    def _build_review_tools(self):
        self._review_tools = ToolRow(self.space.panes["result"])
        self._review_tools.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._review_tools.hide()
        self._pending = QLabel()
        self._pending.setObjectName("TablePending")
        self._pending.setToolTip("黄色表示识别需核对或金额有空白，红色表示合计不符")
        self._position = QLabel()
        self._next = self._review_button("下一处", "arrow-right", self._next_pending, "跳到下一处待核对 (F8)")
        self._confirm_button = self._review_button("确认并下一处", "circle-check", self._confirm, "保留当前值，标记为已确认并跳到下一处 (Ctrl+Enter)")
        self._review_group = self._review_tools.group(self._position, self._pending, self._next, self._confirm_button)
        self._selected_count = QLabel()
        self._amount_button = self._review_button("统一金额", "list-ordered", self._preview_amounts, "预览选中金额的统一格式")
        self._amount_group = self._review_tools.group(self._selected_count, self._amount_button)
        self._amount_summary = StatusLabel()
        self._amount_apply = self._label_button("应用", "check", self._apply_amounts)
        self._amount_cancel = self._label_button("取消", "x", self._cancel_amounts, tip="取消 (Esc)")
        self._amount_preview_group = self._review_tools.group(self._amount_summary, self._amount_apply, self._amount_cancel)
        self._amount_preview_group.layout().setStretch(0, 1)
        self._review_tools.layout().setStretchFactor(self._amount_preview_group, 1)
        self._amount_preview_group.hide()
        self._join_group = self._review_tools.group(self._join)
        self._review_tools.layout().setSpacing(2)
        self._review_tools.layout().addStretch()
        self._join_group.setVisible(self._index > 0)
        self._join.setVisible(len(self.pages) > 1)
        self.space.schedule()

    def _build_conflict_bar(self):
        bar = QFrame(self._table_pane)
        bar.setObjectName("ContinuationConflictBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(T.SPACE_2, 0, T.SPACE_1, 0)
        row.setSpacing(T.SPACE_1)
        self._conflict_text = StatusLabel()
        self._conflict_text.setObjectName("ContinuationConflictText")
        row.addWidget(self._conflict_text, 1)
        self._locate_current_btn = QToolButton(bar)
        self._locate_current_btn.setObjectName("ConflictAction")
        self._locate_current_btn.setCursor(Qt.PointingHandCursor)
        self._locate_current_btn.clicked.connect(self._locate_conflict_current)
        row.addWidget(self._locate_current_btn)
        self._locate_prev_btn = QToolButton(bar)
        self._locate_prev_btn.setObjectName("ConflictAction")
        self._locate_prev_btn.setCursor(Qt.PointingHandCursor)
        self._locate_prev_btn.clicked.connect(self._locate_conflict_previous)
        row.addWidget(self._locate_prev_btn)
        self._conflict_close = AppButton("关闭提示", bar, kind="icon", icon="x")
        self._conflict_close.clicked.connect(self._dismiss_conflict)
        row.addWidget(self._conflict_close)
        bar.hide()
        self._conflict_bar = bar

    def _conflict_key(self, conflict):
        return (conflict.page, conflict.anchor_page, conflict.anchor_table, conflict.alignment.conflict)

    def _sync_conflict_bar(self):
        bar = self._conflict_bar
        if bar is None:
            return
        if (self._regions_mode or self._review is None or self._index == 0 or self._state.current != 0
                or not self._current.joined or not previous_ready(self._states, self._index)):
            self._active_conflict = None
            bar.hide()
            return
        conflict = continuation_conflict(self._states, self._index)
        if conflict is None or self._conflict_key(conflict) in self._dismissed_conflicts:
            self._active_conflict = None
            bar.hide()
            return
        self._active_conflict = conflict
        prev_label = "上一页" if conflict.anchor_page == self._index - 1 else f"第 {conflict.anchor_page + 1} 页"
        summary, detail = format_conflict_summary(conflict.alignment, prev_label)
        self._conflict_text.setText(summary)
        self._conflict_text.setToolTip(detail)
        has_exact = bool(conflict.alignment.mismatches) and not conflict.alignment.ambiguous
        self._locate_current_btn.setVisible(has_exact)
        self._locate_prev_btn.setVisible(has_exact)
        if has_exact:
            mismatch = conflict.alignment.mismatches[0]
            self._locate_current_btn.setText(f"定位本页第 {mismatch.page_col + 1} 列")
            self._locate_current_btn.setToolTip(f"定位本页第 {mismatch.page_col + 1} 列表头「{mismatch.page_label}」")
            self._locate_prev_btn.setText(f"查看{prev_label}第 {mismatch.first_col + 1} 列")
            self._locate_prev_btn.setToolTip(
                f"左右同步切回{prev_label}，定位第 {mismatch.first_col + 1} 列表头「{mismatch.first_label}」"
            )
        bar.setEnabled(not self._amount_preview)
        bar.show()

    def _dismiss_conflict(self):
        if self._active_conflict is not None:
            self._dismissed_conflicts.add(self._conflict_key(self._active_conflict))
        self._active_conflict = None
        self._conflict_bar.hide()

    def _locate_conflict_current(self):
        conflict = self._active_conflict
        if conflict is None or not conflict.alignment.mismatches or conflict.alignment.ambiguous:
            return
        self._locate_cell(0, conflict.alignment.mismatches[0].page_col, reveal_source=True)

    def _locate_conflict_previous(self):
        conflict = self._active_conflict
        if conflict is None or not conflict.alignment.mismatches or conflict.alignment.ambiguous:
            return
        mismatch = conflict.alignment.mismatches[0]
        target_page, target_table, target_col = conflict.anchor_page, conflict.anchor_table, mismatch.first_col
        self.show_page(target_page)
        if self._state.current != target_table:
            self._select_table(target_table)
        self._locate_cell(0, target_col, reveal_source=True)

    def _fit_table_tools(self):
        # 留足选区求和与复制操作的宽度，多表时优先折叠标签。
        reserve = self._summary.fontMetrics().horizontalAdvance("求和 18,450.00") + 6 * T.SPACE_1
        for button in (self._copy_button, self._export, self._page_count, self._failed_pages,
                       self._retry_page, self._text_source):
            if not button.isHidden():
                reserve += button.sizeHint().width()
        self._table_picker.available = self._table.width() - reserve
        self._table_picker.refresh()
        width = self._review_tools.width()
        spacing = self._review_tools.layout().spacing()
        for button in (self._next, self._confirm_button, self._amount_button, self._join):
            if button.isVisibleTo(self._review_tools):
                width -= button.width() + spacing
        for label in (self._pending, self._position, self._selected_count):
            needed = label.sizeHint().width() + spacing
            visible = width >= needed and (label is not self._pending or not self._next.isHidden())
            label.setVisible(visible)
            if visible:
                width -= needed
        self._next.setToolTip(f"{self._pending.text()}，跳到下一处 (F8)")

    def _build_footer(self):
        self._table_pane.notice = row = QHBoxLayout()
        row.setSpacing(T.SPACE_1)
        self._status = StatusLabel()
        self._status.setObjectName("TableStatus")
        self._summary = SelectionSummary(self._table_pane)
        row.addWidget(self._table_picker)
        row.addWidget(self._status, 1)
        row.addWidget(self._summary, 1)
        self._export = self._review_button("导出", "export", self._export_file, "导出表格 (Ctrl+S)")
        self._copy_button = self._review_button("复制表格", "copy", self._copy, "复制整表及续表 (Ctrl+Shift+C)")
        row.addWidget(self._export)
        row.addWidget(self._copy_button)
        return row

    def _show_summary(self, summary):
        self._status.setVisible(summary is None)
        self._summary.display(summary)
        self._sync_text_source()

    def _selected_cells(self):
        grid = self._review.document.grid
        return sorted({grid.anchor(index.row(), index.column()) for index in self._table.selectedIndexes()})

    def _selection_changed(self):
        if self._review is None or self._amount_preview:
            self._selected_count.clear()
            self._show_summary(None)
            return
        cells = self._selected_cells()
        count = len(cells)
        document = self._review.document
        # 列选区可能只经过合并格的覆盖部分，selectedIndexes 会漏掉它。
        # 汇总按原始范围找锚点，不扩张实际选区或金额批改范围。
        grid = document.grid
        if grid.merges:
            cells = {grid.anchor(r, c) for area in self._table.selectedRanges()
                     for r in range(area.topRow(), area.bottomRow() + 1)
                     for c in range(area.leftColumn(), area.rightColumn() + 1)}
        self._show_summary(summarize(document.cell(*cell).text for cell in cells))
        self._selected_count.setText(f"已选 {count} 格" if count else "")
        self._amount_button.setEnabled(count > 0 and not self._amount_preview)
        self.space.schedule()

    @Slot(bool)
    def _cell_editing(self, editing):
        if editing:
            self.space.dismiss()
        self.space.schedule()
        self.sync_translation(editing)

    def sync_translation(self, editing=False):
        button = self.space.switches.button("reference")
        pane = self._stack.currentWidget()
        ready = pane is not self._waiting and (pane is not self._table_pane or self._table.isEnabled())
        button.setEnabled(ready and not editing)
        if not self.space.panel:
            button.setToolTip("请先完成或取消当前单元格编辑" if editing else "展开译文 · 离线翻译 (Ctrl+3)")

    def translate(self):
        if self.space.composing or not self.space.switches.button("reference").isEnabled():
            return
        if "reference" in self.space.folded:
            self.space.show_card("reference")
            return
        if self.space.dismiss():
            return
        if self.mode == "table":
            self._translate_table()
            return
        pane = self.text_pane
        if isinstance(pane, DocumentPane):
            panel = DocumentReference(pane)
            panel.word.clicked.connect(lambda: self._export_word(translated=True))
        else:
            panel = TextReference(pane)
            pane._document.changed.connect(panel.close)
        self._open_reference(panel)

    def _translate_table(self):
        document = self._review.document
        positions = (
            (r, c) for r, row in enumerate(document.cells) for c in range(len(row))
            if not document.grid.is_covered(r, c)
        )
        cells = tuple((r, c, f"{_column_name(c)}{r + 1}", document.cell(r, c).text) for r, c in positions)
        # 合并格只翻译锚点，复制时仍需保留右侧和下方被覆盖的空格。
        bottom = max(r + self._table.rowSpan(r, c) for r, c, *_ in cells)
        right = max(c + self._table.columnSpan(r, c) for r, c, *_ in cells)
        spans = [(self._table.rowSpan(r, c), self._table.columnSpan(r, c)) for r, c, *_ in cells]
        panel = TableReference(self._table_pane, cells=cells, extent=(bottom, right), spans=spans,
                               show_address=_is_multi_pdf(self.pages[self._index]))
        self._open_reference(panel)

    def _open_reference(self, panel):
        self.space.open_panel(panel)
        panel.progressChanged.connect(self._sync_translation_progress)
        self._sync_translation_progress()

    def _sync_translation_progress(self):
        panel = self.space.panel
        if panel.task is None:
            self._translation_progress.hide()
        else:
            self._translation_progress.sync(panel.status.text(), panel.completed, panel.total)

    def _cell_menu(self, point):
        table = self._table
        item = table.itemAt(point)
        if item is None:
            return
        if not item.isSelected():
            table.setCurrentItem(item, QItemSelectionModel.ClearAndSelect)
        menu = QMenu(table)
        action = menu.addAction("清洗选区为 Excel 可计算数值", self._clean_excel_selection)
        editable = self._can_edit_selection()
        action.setEnabled(editable)
        self._export_types(menu, "选区导出类型", self._selected_cells())
        menu.addSeparator()
        menu.addAction("合并单元格", self._merge_selection).setEnabled(editable and self._merge_range() is not None)
        menu.addAction("拆分单元格", self._split_selection).setEnabled(editable and self._selected_merge() is not None)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(table.viewport().mapToGlobal(point))

    def _export_types(self, menu, title, positions):
        submenu = menu.addMenu(title)
        submenu.setEnabled(self._can_edit_selection())
        modes = {self._review.document.cell(*pos).export_type for pos in positions}
        for mode, label in (("auto", "自动"), ("number", "强制按数值"), ("text", "强制按文本")):
            action = submenu.addAction(label)
            action.setCheckable(True)
            action.setChecked(modes == {mode})
            action.triggered.connect(lambda checked, value=mode: self._set_export_type(positions, value))

    def _set_export_type(self, positions, mode):
        if self._can_edit_selection():
            self._commit_editor()
            self._refresh_cells(self._review.set_export_type(positions, mode), text_changed=False)
            if mode == "number":
                cells = (self._review.document.cell(*pos) for pos in positions)
                kept = sum(any(c.isdigit() for c in cell.text) and excel_cell(cell, mode)[1] == "@" for cell in cells)
                if kept:
                    show_toast(f"{kept} 格无法安全转为数值，已保留原文")

    def _can_edit_selection(self):
        table = self._table
        return (not self._amount_preview and self.space.result_interactive and table.isEnabled()
                and table.editTriggers() != QAbstractItemView.NoEditTriggers
                and all(item.flags() & Qt.ItemIsEditable for item in table.selectedItems()))

    def _merge_range(self):
        cells = self._selected_cells()
        if len(cells) < 2:
            return None
        grid = self._review.document.grid
        # 行列选择可能只经过禁选的覆盖格，不能把这段选区当成不存在。
        if grid.merges:
            selected = set(cells)
            if any(grid.anchor(r, c) not in selected for area in self._table.selectedRanges()
                   for r in range(area.topRow(), area.bottomRow() + 1)
                   for c in range(area.leftColumn(), area.rightColumn() + 1)):
                return None
        top, left = min(r for r, c in cells), min(c for r, c in cells)
        bottom, right, count = 0, 0, 0
        # 按完整合并格计面积，不能吞掉凹形或离散选区中未选中的格子。
        for r, c in cells:
            span = grid.merge_at(r, c)
            end, edge = (span.bottom, span.right) if span else (r + 1, c + 1)
            bottom, right = max(bottom, end), max(right, edge)
            count += (end - r) * (edge - c)
        if count == (bottom - top) * (right - left):
            return CellMerge(top, left, bottom, right)

    def _selected_merge(self):
        cells = self._selected_cells()
        if len(cells) == 1:
            return self._review.document.grid.merge_at(*cells[0])

    def _merge_selection(self):
        if self._can_edit_selection() and (span := self._merge_range()):
            self._commit_editor()
            self._review.set_grid(self._review.document.grid.with_merge(span))
            self._show_structure(span.top, span.left)

    def _split_selection(self):
        if self._can_edit_selection() and (span := self._selected_merge()):
            self._commit_editor()
            self._review.set_grid(self._review.document.grid.without_merges({(span.top, span.left)}))
            self._show_structure(span.top, span.left)

    def _show_structure(self, row, column):
        grid = self._review.document.grid
        self._canvas.set_grid(grid)
        self._refresh()
        anchor = grid.anchor(row, column)
        self._table.setCurrentCell(*anchor, QItemSelectionModel.ClearAndSelect)
        self._canvas.select_cell(*anchor)

    def _remember_freeze(self, rows, columns):
        self._current.frozen = rows, columns

    def _header_menu(self, header, point):
        table = self._table
        section = header.logicalIndexAt(point)
        if section < 0:
            return
        rows = header.orientation() == Qt.Vertical
        selection = table.selectionModel()
        sections = ({i.row() for i in selection.selectedRows()} if rows else
                    {i.column() for i in selection.selectedColumns()})
        if section not in sections:
            (table.selectRow if rows else table.selectColumn)(section)
            sections = {section}
        menu = QMenu(header)
        if not rows:
            grid = self._review.document.grid
            positions = {grid.anchor(r, c) for c in sections for r in range(grid.row_count)}
            self._export_types(menu, "整列导出类型", positions)
            menu.addSeparator()
        label = ("删除选中" if len(sections) > 1 else "删除该") + ("行" if rows else "列")
        action = menu.addAction(label, lambda: self._delete_sections(rows, sections))
        action.setEnabled(self._can_edit_selection() and len(sections) < header.count())
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(header.viewport().mapToGlobal(point))

    def _delete_sections(self, rows, sections):
        if not self._can_edit_selection():
            return
        self._commit_editor()
        self._review.delete_sections("h" if rows else "v", sections)
        grid = self._review.document.grid
        self._show_structure(min(min(sections), grid.row_count - 1) if rows else 0,
                             0 if rows else min(min(sections), grid.column_count - 1))

    def _paste_cells(self):
        table = self._table
        if not self._can_edit_selection() or table.currentRow() < 0:
            return
        try:
            rows = list(csv.reader(StringIO(QApplication.clipboard().text()), delimiter="\t", strict=True))
        except csv.Error:
            show_toast("剪贴板内容无法按表格读取")
            return
        if not rows:
            return
        top, left = table.currentRow(), table.currentColumn()
        grid = self._review.document.grid
        if (not rows[0] or any(len(row) != len(rows[0]) for row in rows)
                or top + len(rows) > grid.row_count or left + len(rows[0]) > grid.column_count):
            show_toast("请粘贴行列完整且不超出表格的区域")
            return
        changes = [(r, c, value) for r, row in enumerate(rows, top) for c, value in enumerate(row, left)]
        # 点列头后，当前格可能是 selectedItems() 中没有的禁用覆盖格。
        if grid.is_covered(top, left) or (len(changes) > 1 and any(grid.merge_at(r, c) for r, c, _ in changes)):
            show_toast("粘贴区域包含合并单元格，请先拆分")
            return
        if self.space.prepare_write(table, cells=[(r, c) for r, c, _ in changes]):
            self._edit_cells(changes, manual=True)

    def _edit_cells(self, changes, *, manual=False):
        self._refresh_cells(self._review.edit_many(changes, manual=manual))

    def _batch_edit(self, fill):
        if not self._can_edit_selection():
            return
        cells = self._selected_cells()
        document = self._review.document
        first = {}
        changes = []
        for r, c in cells:
            text = first.setdefault(c, document.cell(r, c).text) if fill else ""
            if text != document.cell(r, c).text:
                changes.append((r, c, text))
        if not changes:
            return
        self._edit_cells(changes, manual=True)

    def _clean_excel_selection(self):
        if not self._can_edit_selection():
            return
        self._commit_editor()
        document = self._review.document
        changes = []
        for row, column in self._selected_cells():
            raw = document.cell(row, column).text
            cleaned = clean_excel_amount(raw)
            if cleaned != raw:
                changes.append((row, column, cleaned))
        if not changes:
            show_toast("选区无需清洗")
            return
        self._edit_cells(changes)
        show_toast(f"已清洗 {len(changes)} 处可计算数值")

    def _preview_amounts(self):
        self._cancel_export()
        self.space.dismiss()
        self._canvas.set_tool(SELECT)
        self._sync_tool_buttons()
        self._commit_editor()
        self._amount_preview = {(row, column): preview_amount(self._review.document.cell(row, column).text)
                                for row, column in self._selected_cells()}
        if not self._amount_preview:
            return
        changed = sum(p.status == "changed" for p in self._amount_preview.values())
        ambiguous = sum(p.status == "ambiguous" for p in self._amount_preview.values())
        self._amount_summary.setText(f"可统一 {changed} 格" + (f" · {ambiguous} 格保持原样" if ambiguous else ""))
        self._amount_apply.setEnabled(changed > 0)
        with QSignalBlocker(self._table):
            for (row, column), preview in self._amount_preview.items():
                item = self._table.item(row, column)
                item.setData(AMOUNT_ROLE, preview)
                item.setToolTip(preview.reason or f"{preview.before} → {preview.after}")
        self._lock_amount_preview(True)
        self.space.reveal_amounts(self._amount_preview)

    def _lock_amount_preview(self, locked):
        self._cancel_amount_shortcut.setEnabled(locked)
        self._review_group.setVisible(not locked)
        self._amount_group.setVisible(not locked)
        self._amount_preview_group.setVisible(locked)
        self.space.image_tools.setEnabled(not locked)
        self._grid_button.setEnabled(not locked)
        self._source_tools.setEnabled(not locked)
        self._mode_bar.setVisible(not locked)
        self._mode_bar.setEnabled(not locked)
        self._join_group.setVisible(not locked and self._index > 0 and self._state.current == 0)
        self._table_picker.setEnabled(not locked)
        self._join.setEnabled(not locked and self._index > 0 and self._state.current == 0)
        self._canvas.setEnabled(not locked)
        self._regions_button.setEnabled(not locked and self._state.can_edit_regions)
        self._schemes.setEnabled(not locked)
        self.space.switches.setEnabled(not locked)
        if len(self.pages) > 1:
            self._page_tools.setEnabled(not locked)
        self._summary.setEnabled(not locked)
        if self._conflict_bar is not None:
            self._conflict_bar.setEnabled(not locked)
        if locked:
            self._show_summary(None)
        self._copy_button.setEnabled(not locked)
        self._export.setEnabled(not locked)
        self.space.schedule()

    def _cancel_amounts(self, *, affected=()):
        if not self._amount_preview:
            return
        with QSignalBlocker(self._table):
            for row, column in self._amount_preview:
                self._table.item(row, column).setData(AMOUNT_ROLE, None)
        cells, self._amount_preview = self._amount_preview, {}
        self._lock_amount_preview(False)
        self._table.end_preview()
        self._refresh_cells(set(cells).union(affected))
        self._set_enabled(True)
        self.space.reveal_amounts(cells)

    def _apply_amounts(self):
        changes = [(r, c, p.after) for (r, c), p in self._amount_preview.items() if p.status == "changed"]
        self._cancel_amounts(affected=self._review.edit_many(changes))

    # ---- 分析结果 ----

    def set_stage(self, stage, page=None):
        state = self._states[self._index if page is None else page]
        state.stage = STAGES[stage]
        if self.mode == "text" and state is self._state and self.text_pane is None:
            self._wait_label.setText(self._page_prefix() + state.stage)
        if self._table_pane is not None and state is self._state and not _ready(self._current) and not self._regions_mode:
            self._show_table_status()

    def page_request(self, index):
        """后台分析这一页要用的 (已有文字框, 框选区域)；首次分析两者都是 None。"""
        state = self._states[index]
        return state.tokens, state.regions

    def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
        """tables 为 analysis.TableResult 序列：首次分析是自动框出的全部表，改框后是改过的那几张。"""
        index = self._index if page is None else page
        state = self._states[index]
        keep_view = state.regions is not None and _ready(state.table)
        if self.mode == "table" and index == self._index and not self._regions_mode and not keep_view:
            self._save_position()
        if state.regions is None:
            state.tables = [self._table_state(result, bool(tokens)) for result in tables]
            state.current = 0
        else:
            # analyze 对每个请求框原序返回一个结果。来源已绑定在占位上，同坐标也互不覆盖。
            results = iter(tables)
            state.tables = [
                table if _ready(table) else self._table_state(next(results), bool(tokens), table.resized_from)
                for table in state.tables
            ]
            state.regions = state.restore = None
        state.tokens = tokens
        if page_height:
            state.page_height = page_height
        state.text_source = tables[0].text_source if tables else text_source(tokens)
        if index == self._index:
            self._sync_text_source()
        state.error = ""
        self._sync_auto_joins()
        if index == self._index and self.mode == "text":
            self._table_dirty = True
            if self.space.composing:
                self.space.compositionEnded.connect(
                    self._resume_layout, Qt.ConnectionType(Qt.QueuedConnection.value | Qt.SingleShotConnection.value))
            else:
                self._show_text_page()
        elif index == self._index and not self._regions_mode:
            if keep_view:
                self._sync_tabs()
            else:
                self._show_table()
        self._update_progress()
        if index < self._index and self.mode == "table" and self._review is not None:
            self._refresh_findings()
            self._sync_join_button()
            self._update_table_status_line()
        self._resume_export()

    @staticmethod
    def _table_state(result, has_text, resized_from=None):
        suggestion = result.suggestion
        message = suggestion.message if has_text else "未识别到文字，可手动划分表格线或调整框选范围"
        if result.tokens == () and has_text:
            message = "框内未识别到文字，可调整框选范围或手动划线"
        rect = QRect(result.rect) if result.rect is not None else None
        origin = (rect.x(), rect.y()) if rect is not None else (0, 0)
        if resized_from is None:
            review = TableReview(result.tokens, suggestion.selected.grid, origin=origin)
            pending = review.pending_cells()
            table = _TableState(rect, review, suggestion, message, cell=pending[0] if pending else (0, 0))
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

    def _failure_message(self):
        if self.pages[self._index].results:
            action = "可切换到文档"
        else:
            action = "可查看其他页" if len(self.pages) > 1 else "请重新打开"
        return f"识别失败，{action} · {self._state.error}"

    def show_error(self, message, page=None):
        index = self._index if page is None else page
        state = self._states[index]
        # 旧表只供继续校对，恢复它不能把本次失败变成可导出的成功页。
        state.error = message
        if state.regions is not None:
            # 改框后的重新分析失败：整页回到改框前（被挪动的表连同改字一起回来），
            # 没动过的表是同一个对象，失败前正在改的字也在。
            current = state.table
            keep_view = _ready(current)
            if current is not None and current.resized_from is not None:
                current = current.resized_from
            state.tables = state.restore
            # 当前表在恢复后的列表里位置可能变了，按对象找回。
            state.current = next((number for number, table in enumerate(state.tables) if table is current), 0)
            state.regions = state.restore = None
            if index == self._index and self.mode == "text":
                self._table_dirty = True
                self._show_text_page()
                show_toast("重新分析失败，已恢复改框前的表格")
            elif index == self._index and not self._regions_mode:
                if keep_view:
                    # 用户可能正在当前表里改字：只更新标签，不重建界面销毁输入框。
                    self._sync_tabs()
                    self._set_enabled(True)
                else:
                    self._show_table()
                self._status.setText(f"{self._page_prefix()}重新分析失败，已恢复改框前的表格：{message}")
        elif self.mode == "table" and index == self._index and not _ready(self._current):
            self._show_table_status()
        self._sync_auto_joins()
        if index < self._index and self.mode == "table" and self._review is not None:
            self._refresh_findings()
            self._sync_join_button()
            self._update_table_status_line()
        self._update_progress()
        if self.mode == "text" and index == self._index and self.text_pane is None:
            self._wait_label.setText(self._page_prefix() + self._failure_message())
        self._resume_export()

    def take_next_page(self):
        """后台逐页分析：从当前页往后排，翻到哪页哪页先出结果。"""
        order = [*range(self._index, len(self.pages)), *range(self._index)]
        index = next((index for index in order if not self._states[index].queued), None)
        if index is not None:
            self._states[index].queued = True
            if self._multi_pdf and self._progress.isHidden() and not self._states[index].analyzed:
                self._sync_page_progress()
        return index

    def _set_enabled(self, enabled):
        if not enabled:
            self._show_summary(None)
        for widget in (*self._tool_buttons.values(), self._schemes, self._table):
            widget.setEnabled(enabled)
        # 多页文档尚未出第一张表时，也可以先选择等待全部完成。
        plan = ExportPlan.evaluate(self._states)
        ready = bool(plan.table_pages) or (plan.total > 1 and bool(plan.waiting))
        self._export.setEnabled(ready and not self._regions_mode)
        self._copy_button.setEnabled(enabled)
        self._review_tools.setVisible(enabled and self.mode == "table")
        self.sync_translation(self._table.state() == QAbstractItemView.EditingState)
        self._canvas.setEnabled(enabled or self._regions_mode)
        state = self._state
        self._regions_button.setEnabled(state.can_edit_regions)
        self._grid_button.setEnabled(enabled)
        if isinstance(self._canvas, GridCanvas):
            self._canvas.set_bounds_editable(enabled and state.can_edit_regions)
        # 框选时切表会重建画布、丢掉没应用的框，先锁住。
        self._table_picker.setEnabled(not self._regions_mode)
        # 只有本页第一张表能接上一页：它上面紧挨着的就是上一页最后一张表。
        self._sync_join_button()
        self._join.setEnabled(enabled and self._index > 0 and state.current == 0)
        self._join_group.setVisible(self._index > 0 and state.current == 0)
        self._sync_join_label()
        self._refresh_actions()
        self._amount_button.setEnabled(enabled and bool(self._table.selectedIndexes()) and not self._amount_preview)
        if self._amount_preview:
            self._lock_amount_preview(True)

    def _sync_join_button(self):
        current = self._current
        with QSignalBlocker(self._join):
            self._join.setChecked(current is not None and current.joined)

    def _auto_join_note(self):
        if (self._index > 0 and self._state.current == 0
                and self._current is not None and self._current.auto_joined and self._current.joined):
            return f"已自动接第 {self._index} 页"
        return ""

    def _sync_join_label(self, *, notify=False):
        table = self._state.tables[0] if self._state.tables else None
        joined = bool(table) and table.joined
        if joined and table.auto_joined and previous_ready(self._states, self._index):
            tip = f"已自动接第 {self._index} 页，导出为同一个工作表（点击可断开）"
        elif table is not None and table.join_mode == "manual_off":
            tip = "已手动断开，点击可接上一页"
        else:
            tip = "接到上一页最后一张表，导出为同一个工作表"
        if joined:
            if not previous_ready(self._states, self._index):
                tip = "上一页暂无可接的表，将单独导出"
            elif reason := sheet_groups(self._states)[1].get(self._index):
                tip = _conflict_note(self._index, reason)
                if notify:
                    show_toast(tip)
        self._join.setToolTip(tip)
        if self._state.tables:
            self._tabs.setTabToolTip(0, tip if joined else "")
        self._sync_conflict_bar()

    def _failure_links(self, failed):
        return tuple((f"第 {page + 1} 页", page) for page in failed)

    def _open_failed_page(self, href):
        if href == "more":
            menu = QMenu(self)
            for page, state in enumerate(self._states):
                if state.error:
                    menu.addAction(f"第 {page + 1} 页", lambda checked=False, p=page: self.show_page(p))
            menu.aboutToHide.connect(menu.deleteLater)
            menu.popup(self._failed_pages.mapToGlobal(self._failed_pages.rect().bottomLeft()))
            return
        self.show_page(int(href))

    def _sync_failed_pages(self):
        failed = tuple(i for i, state in enumerate(self._states) if state.error)
        show_links = len(self.pages) > 1 and bool(failed)
        self._failed_pages.setVisible(show_links)
        if show_links:
            shown = failed[:5]
            anchors = "、".join(f'<a href="{i}">第 {i + 1} 页</a>' for i in shown)
            if len(failed) > len(shown):
                anchors += f'、<a href="more">等 {len(failed)} 页</a>'
            self._failed_pages.setText(f"失败：{anchors}")
            all_numbers = "、".join(str(i + 1) for i in failed)
            self._failed_pages.setToolTip(f"第 {all_numbers} 页识别失败，点击页码定位")
        else:
            self._failed_pages.clear()
            self._failed_pages.setToolTip("")
        can_retry = bool(self._state.error) and self._state.regions is None if self.pages else False
        self._retry_page.setVisible(can_retry)
        self._retry_page.setEnabled(can_retry)

    def retry_page(self, index=None):
        """仅重试指定失败页，不动其他页结果、人工改字或导出流程。"""
        target = self._index if index is None else index
        if not 0 <= target < len(self.pages):
            return False
        state = self._states[target]
        if not state.error:
            return False
        self._cancel_export()
        page = self.pages[target]
        if state.analyzed and state.tables:
            previous = state.tables
            state.tables = [_TableState(table.rect, resized_from=table) for table in previous]
            state.regions = [table.rect for table in previous]
            state.restore = previous
            state.stage = STAGES["structure"]
        else:
            state.stage = STAGES["structure"] if page.results is not None else STAGES["recognizing"]
        state.error = ""
        state.queued = False
        if target == self._index:
            if self.mode == "text":
                self._show_text_page()
            elif self._table_pane is not None and not self._regions_mode:
                if _ready(self._current):
                    self._sync_tabs()
                    self._status.setText(f"{self._page_prefix()}{state.stage}")
                else:
                    self._show_table_status()
        self._update_progress()
        self.analysisRequested.emit()
        return True

    def _page_context(self, page_index, table):
        state = self._states[page_index]
        return PageContext(table.review.document, state.tokens or (), _to_rect(table.rect), state.page_height)

    def _sync_auto_joins(self):
        group_first = None
        group_end_page = -1
        for page, state in enumerate(self._states):
            ready_page = (state.analyzed and not state.error and state.regions is None and bool(state.tables))
            if not ready_page or state.tables[0].review is None:
                if state.tables and state.tables[0].join_mode == "auto":
                    state.tables[0].joined = False
                    state.tables[0].auto_joined = False
                group_first = None
                group_end_page = -1
                continue
            first_table = state.tables[0]
            if page > 0:
                prev_ok = previous_ready(self._states, page) and group_end_page == page - 1 and group_first is not None
                if first_table.join_mode == "auto":
                    if prev_ok:
                        prev_table = self._states[page - 1].tables[-1]
                        joined = should_auto_join(
                            group_first,
                            self._page_context(page - 1, prev_table),
                            self._page_context(page, first_table),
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
                group_end_page = -1
            elif (len(state.tables) == 1 and prev_ok and first_table.joined
                  and not assess(group_first, first_table.review.document).conflict):
                group_end_page = page
            else:
                group_first = last_table.review.document
                group_end_page = page

    # ---- 翻页与切换表格 ----

    def _page_prefix(self):
        if len(self.pages) == 1 and len(self._state.tables) < 2:
            return ""
        prefix = f"第 {self._index + 1} 页" if len(self.pages) > 1 else ""
        if len(self._state.tables) > 1:
            prefix += ("·" if prefix else "") + region_label(self._state.current)
        return f"{prefix} · "

    def _jump_to_page(self):
        text = self._page_input.text().strip()
        total = len(self.pages)
        self._page_input.setText(str(self._index + 1))
        try:
            number = int(text) if text.isdecimal() else None
        except ValueError:
            number = None
        if number is None or not 1 <= number <= total:
            show_toast(f"请输入 1 到 {total} 之间的页码")
            return
        self.show_page(number - 1)
        if self.mode == "table":
            self._canvas.setFocus()

    def _has_page_edits(self):
        pane = self._text_panes.get(self._index)
        document = self.entry_document if self._index == 0 else None
        if pane is not None:
            document = pane._document
            if isinstance(pane, DocumentPane) and any(
                    isinstance(b, TextBlock) and b.edited for b in pane.layout_page.reading_order()):
                return True
        if document is not None and document.draft is not None:
            return True
        # 改框重算期间，有改字的原表暂存在恢复快照里。
        for table in self._state.restore or self._state.tables:
            if not _ready(table):
                continue
            doc = table.review.document
            if doc != table.exported and any(
                    cell.text != cell.original_text or cell.confirmed_total or cell.export_type != "auto"
                    for row in doc.cells for cell in row):
                return True
        return False

    def transform_page(self, degrees):
        """正负角度旋转，0 切换纠偏，None 切换彩章过滤。"""
        if self.space.composing:
            return
        if self.mode == "table":
            self._commit_editor()
        edited = self._has_page_edits()
        if edited and not ask_confirmation(
                self, "重新识别当前页", "调整原图将按新图像重新识别当前页，未导出的手动修改会被清空，是否继续？",
                confirm_text="继续", destructive=True):
            return
        page = self.pages[self._index]
        try:
            image = page.render()
        except ValueError as exc:
            show_toast(str(exc))
            return
        if degrees is None:
            page.stamp_removal = not page.stamp_removal
        elif degrees:
            page.rotation = (page.rotation + degrees) % 360
        elif page.correction:
            page.correction = 0.
            show_toast("已还原纠偏")
        else:
            angle = detect_skew(image)
            if not angle:
                show_toast("当前页面已较端正或未检测到明显倾斜")
                return
            page.correction = angle
            show_toast(f"已自动纠偏 {abs(angle):.1f}°")

        # 每页只留同一旋转、纠偏角度的另一份结果。未完成的任务不能作为已排队状态恢复。
        alternate = self._stamp_alternates.pop(self._index, (None, _PageState()))
        if degrees is None:
            state = self._state
            complete = state.analyzed and state.regions is None and not edited
            self._stamp_alternates[self._index] = (page.results, state if complete else _PageState())
            page.results, self._states[self._index] = alternate
        else:
            page.results = None
            self._states[self._index] = _PageState()
        self._recognize_new_image()

    def _recognize_new_image(self):
        self._cancel_export()
        self.space.dismiss()
        self.space.stop()
        self._sync_text_source()
        self._sync_auto_joins()
        if self._index == 0:
            self.entry_document = None
        if self._index in self._text_panes:
            self._remove_pane()
        self._table_dirty = True
        if self.mode == "text":
            self._show_text_page()
        else:
            self._display_table_pane()
        self.space.reset()
        self._update_progress()
        self.analysisRequested.emit()

    def show_page(self, index):
        if self.space.composing or not 0 <= index < len(self.pages):
            return
        if index == self._index and (self._canvas is not None or self.text_pane is not None):
            return
        self._cancel_export()
        if self.mode == "table" and self._canvas is not None:
            self._settle_table()
        elif self.text_pane is not None:
            if isinstance(self.pages[self._index], FilePage):
                self.text_pane.set_source_pixmap(None)
            self.text_pane = None
        self.space.dismiss()
        self._index = index
        self._sync_text_source()
        page = self.pages[index]
        if isinstance(page, FilePage):
            name = page.label.removesuffix(f" 第 {page.index + 1} 页")
        else:
            name = page.label or "截图"
        self._source_name.setText(name)
        self._table_dirty = True
        if self.mode == "text":
            self._show_text_page()
        else:
            self._display_table_pane()
        if len(self.pages) > 1:
            self._page_input.setText(str(index + 1))
            self._page_input.setToolTip(f"{self.pages[index].label}；输入页码后回车跳转")
            self._previous_page.setEnabled(index > 0)
            self._next_page.setEnabled(index < len(self.pages) - 1)
        self._sync_failed_pages()

    def _save_position(self):
        self._table.cancel_freeze()
        self._cancel_amounts()
        if self._canvas is not None and self._review is not None:
            self._commit_editor()
            self._current.cell = (self._table.currentRow(), self._table.currentColumn())

    def _select_table(self, index):
        if self._syncing_tabs or index < 0 or index == self._state.current:
            return
        self._save_position()
        self._state.current = index
        self._show_table()

    def _sync_tabs(self):
        """只改标签文字，表数没变时不增删标签，不打断正在输入的单元格。"""
        state = self._state
        self._syncing_tabs = True
        while self._tabs.count() > len(state.tables):
            self._tabs.removeTab(self._tabs.count() - 1)
        while self._tabs.count() < len(state.tables):
            self._tabs.addTab(workbench_icon("table", self._mode), "")
        for index, table in enumerate(state.tables):
            self._tabs.setTabText(index, region_label(index) + ("" if table.review is not None else " …"))
        self._tabs.setCurrentIndex(state.current)
        self._syncing_tabs = False
        self._table_picker.refresh(reveal=self._picker_page != self._index)
        self._picker_page = self._index
        self.space.schedule()

    def _show_table(self):
        """按当前页、当前表重建画布和右侧表格。"""
        self.space.dismiss()
        self._sync_tabs()
        self._build_canvas()
        if _ready(self._current):
            self._table.set_placeholder("")
            self._activate()
            return
        self._schemes.set_items([])
        with QSignalBlocker(self._table):
            self._table.clearSpans()
            self._table.setRowCount(0)
            self._table.setColumnCount(0)
        self._selected_count.clear()
        self._set_enabled(False)
        self._show_table_status()

    def _show_table_status(self):
        state = self._state
        if state.error:
            message = "本页识别失败"
            status = self._failure_message()
        elif state.analyzed and not state.tables:
            message = "本页没有框选表格"
            status = "本页没有框选表格，点“框选表格”在原图上画框"
        else:
            message = state.stage
            status = "可先查看其他页" if len(self.pages) > 1 else "识别完成后可校对和复制表格"
        self._table.apply_freeze(None, (0, 0))
        self._table.set_placeholder(message)
        self._status.setText(self._page_prefix() + status)

    @property
    def _regions_mode(self):
        return isinstance(self._canvas, RegionCanvas)

    def _build_canvas(self, *, regions=False):
        state = self._state
        try:
            image = self.pages[self._index].render()
        except ValueError as exc:
            state.error = state.error or str(exc)
            image = QImage(64, 64, QImage.Format_RGB32)
            image.fill(QColor(T.THEMES[self._mode]["background"]))
        if regions:
            canvas = RegionCanvas(image, [table.rect for table in state.tables])
        else:
            # 始终显示整页（实测决定）：缩放后可以自由看表格以外的内容，当前表以外压暗。
            current = self._current
            canvas = GridCanvas(image, current.rect if current is not None else None)
            canvas.set_tool(self._canvas.tool if isinstance(self._canvas, GridCanvas) else SELECT)
            canvas.toolFinished.connect(self._sync_tool_buttons)
            canvas.boundsChanged.connect(self._resize_table_bounds)
            canvas.gridChanged.connect(self._grid_changed)
            canvas.gridPreviewCanceled.connect(self._cancel_grid_preview)
            canvas.selectionChanged.connect(self._refresh_actions)
            canvas.cellSelected.connect(self._select_in_table)
        self.space.stop()
        self._canvas = canvas
        self._sync_tool_buttons()
        self._area.setWidget(canvas)
        if self.mode == "table":
            self.space.set_preview(self._source_pane, self._area)

    def _fill_schemes(self, restored_grid=None):
        table = self._current
        candidates = (table.suggestion.selected, *table.suggestion.alternatives)
        items = [(STRATEGY_LABELS[c.strategy], c.grid) for c in candidates]
        if table.suggestion.selected.strategy != "manual":
            grid = table.review.document.grid
            manual = GridSpec((0, grid.horizontal_lines[-1]), (0, grid.vertical_lines[-1]))
            items.append((STRATEGY_LABELS["manual"], manual))
        if restored_grid is not None:
            table.scheme = next((i for i, (_, grid) in enumerate(items) if grid == restored_grid), 0)
        self._schemes.set_items(items, current=items[table.scheme][1])

    def _activate(self):
        table = self._current
        self._fill_schemes()
        self._set_enabled(True)
        self._canvas.set_grid(table.review.document.grid)
        first_result = self._table.rowCount() == 0
        self._refresh()
        row, column = table.cell
        grid = table.review.document.grid
        if row < 0 or row >= grid.row_count or column >= grid.column_count:
            row = column = 0
        if first_result and self.space.isVisible():
            # 异步结果到达时仍选中首个待复核格，首屏优先留出操作区。
            self._table.setCurrentCell(row, column, QItemSelectionModel.ClearAndSelect)
            self._table.setFocus(Qt.OtherFocusReason)
            self.space._cursor.stop()
        else:
            self._focus_cell(row, column)

    def _sync_page_progress(self):
        finished = sum(state.analyzed or bool(state.error) for state in self._states)
        running = self._multi_pdf and finished < len(self.pages)
        self._page_count.setVisible(running)
        if running:
            self._page_count.setText(f"识别中 {finished}/{len(self.pages)} 页")
            self._progress.sync(self._page_count.text(), finished, len(self.pages))
        else:
            self._progress.hide()

    def _update_progress(self):
        if len(self.pages) > 1:
            self._sync_page_progress()
        self._sync_failed_pages()
        if self._table_pane is None:
            return
        if not self._regions_mode:
            self._set_enabled(self._review is not None)

    # ---- 框选表格 ----

    def _toggle_regions(self, checked):
        self._cancel_export()
        if checked:
            self.space.dismiss()
            self._save_position()
            # 只有按钮（含 R、Esc、切模式和翻页）切换画布。松手只结算本次拖动。
            self._build_canvas(regions=True)
            self._canvas.regionsChanged.connect(self._regions_edited)
            self._canvas.setFocus()
            self._set_enabled(False)
            self._status.setText(self._page_prefix() + REGION_HINT)
            return
        self._canvas.finish_drag()
        self._apply_regions(self._canvas.edits())

    def _resize_table_bounds(self, bounds):
        if not self._state.can_edit_regions:
            return
        self._save_position()
        self._apply_regions([(bounds if table is self._current else table.rect, index)
                             for index, table in enumerate(self._state.tables)])

    def _regions_edited(self):
        self._status.setText(f"{self._page_prefix()}已框 {len(self._canvas.regions)} 张表 · {REGION_HINT}")

    def _apply_regions(self, edits):
        """没动过的框保留原表，改大小的框带着来源重算，新画或移动的框从头分析。"""
        state = self._state
        current = state.table
        sources = {id(rect): state.tables[index] for rect, index in edits if index is not None}
        tables, pending = [], []
        for rect in reading_order([rect for rect, _ in edits]):
            table = sources.get(id(rect))
            if table is None or table.rect != rect:
                table = _TableState(rect, resized_from=table)
                pending.append(rect)
            tables.append(table)
        previous = state.tables
        state.tables = tables
        state.current = next((index for index, table in enumerate(tables) if table is current or table.resized_from is current), 0)
        if pending:
            state.error = ""
            state.regions = pending
            state.restore = previous
            state.queued = False
            state.stage = STAGES["structure"]
            self.analysisRequested.emit()
        self._sync_auto_joins()
        self._sync_failed_pages()
        self._show_table()

    def _join_toggled(self, checked):
        if self._current is not None:
            if checked:
                self._dismissed_conflicts = {k for k in self._dismissed_conflicts if k[0] != self._index}
            self._current.join_mode = "manual_on" if checked else "manual_off"
            self._current.joined = checked
            self._current.auto_joined = False
            self._sync_auto_joins()
            self._refresh_findings()
            self._sync_join_label(notify=checked)
            self._update_table_status_line()

    def _check_continuation(self):
        previous = []
        if self._current.joined and previous_ready(self._states, self._index):
            position = (self._index, self._state.current)
            group = next(group for group in sheet_groups(self._states)[0] if position in group)
            previous = [self._states[p].tables[i].review.document for p, i in group[:group.index(position)]]
        self._review.check_continuation(previous)

    def _refresh_findings(self):
        # 后台刚识别完上页时，不能重建表格或提交正在编辑的文字。
        review = self._review
        before = review.findings
        self._check_continuation()
        self._table.refresh_findings(review.document, before, review.findings)
        self._refresh_actions()

    # ---- 状态同步 ----

    def _cancel_grid_preview(self):
        self._review.cancel_grid_preview()
        self._refresh()

    def _grid_changed(self, grid, final):
        self._review.set_grid(grid, final=final)
        self._refresh()

    def _refresh_cells(self, positions, *, text_changed=True):
        if not positions:
            return
        self.space.dismiss()
        review = self._review
        if text_changed:
            was_joined = self._current.joined
            before = review.findings
            self._sync_auto_joins()
            if self._current.joined or was_joined:
                self._check_continuation()
                after = review.findings
                if before is not after:
                    positions.update(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
            self._sync_join_button()
            self._sync_join_label()
            self._update_table_status_line()
        self._table.refresh_cells(review.document, positions, review.findings, text_changed)
        self._refresh_actions()
        if text_changed:
            self._selection_changed()

    def _refresh(self):
        self.space.dismiss()
        self._check_continuation()
        findings = self._review.findings
        document = self._review.document
        grid = document.grid
        table = self._table
        self._syncing = True
        with QSignalBlocker(table):
            current = (table.currentRow(), table.currentColumn())
            table.clearSpans()
            reshaped = (table.rowCount(), table.columnCount()) != (grid.row_count, grid.column_count)
            table.setRowCount(grid.row_count)
            table.setColumnCount(grid.column_count)
            table.setHorizontalHeaderLabels([_column_name(index) for index in range(grid.column_count)])
            for row, values in enumerate(document.cells):
                for column, cell in enumerate(values):
                    table.set_review_cell(row, column, cell, grid.is_covered(row, column),
                                          findings.get((row, column), ()))
            for merge in grid.merges:
                table.setSpan(merge.top, merge.left, merge.bottom - merge.top, merge.right - merge.left)
            if 0 <= current[0] < grid.row_count and 0 <= current[1] < grid.column_count:
                # 即使坐标没变，setCurrentCell 也会清掉多选，改字和撤销后应保留选区。
                if grid.is_covered(*current):
                    table.setCurrentCell(*grid.anchor(*current))
        table.measure(grid, reshaped)
        table.apply_freeze(grid, self._current.frozen)
        self._syncing = False
        self._sync_join_label()
        self._update_table_status_line()
        self._refresh_actions()
        self._selection_changed()

    def _update_table_status_line(self):
        if self._review is None or self._regions_mode:
            return
        grid = self._review.document.grid
        prefix = self._page_prefix() + (self._current.message + " · " if self._current.message else "")
        note = self._auto_join_note()
        self._status.setText(
            f"{prefix}{grid.row_count} 行 × {grid.column_count} 列"
            + (f" · {len(grid.merges)} 处合并" if grid.merges else "")
            + (f" · {note}" if note else "")
        )

    def _refresh_actions(self):
        review = self._review
        self._merge.setEnabled(review is not None and self._canvas.can_merge)
        self._split.setEnabled(review is not None and self._canvas.can_split)
        self._undo_button.setEnabled(review is not None and review.can_undo)
        self._redo_button.setEnabled(review is not None and review.can_redo)
        count = review.pending_count if review is not None else 0
        self._pending.setText(f"待核对 {count} 处")
        self._next_shortcut.setEnabled(count > 0 and not self._amount_preview)
        row, column = self._table.currentRow(), self._table.currentColumn()
        self._position.setText(f"当前 {_column_name(column)}{row + 1}" if row >= 0 else "")
        for widget in (self._pending, self._next, self._confirm_button):
            widget.setVisible(count > 0)
        self.space.schedule()

    def _item_changed(self, item):
        if self._syncing:
            return
        self._refresh_cells(self._review.edit(item.row(), item.column(), item.text()))

    def _table_cell_changed(self, row, column, _previous_row, _previous_column):
        if not self._syncing and row >= 0 and self._review is not None:
            self._canvas.select_cell(row, column)
            self.space.queue_cursor()
            self._refresh_actions()

    def _select_in_table(self, row, column):
        self._syncing = True
        self._table.setCurrentCell(row, column)
        self._syncing = False
        self._refresh_actions()

        self.space.queue_cursor()

    # ---- 操作 ----

    def _scheme_chosen(self, grid):
        self._cancel_amounts()
        self._current.scheme = self._schemes.values.index(grid)
        self._canvas.set_grid(grid)
        self._review.set_grid(self._canvas.grid)
        self._refresh()

    def cell_editor(self):
        editor = self._table.focusWidget()
        if isinstance(editor, QPlainTextEdit) and self._table.isAncestorOf(editor):
            return editor

    def _review_command(self, action, *, clicked=False):
        review, table = self._review, self._table
        editor = self.cell_editor()
        output = action in (self._copy, self._export_file)
        # 无草稿时整表输出只读。原图工具条主动撤销画线仍走原来的入口。
        if (output and not editor) or self._amount_preview:
            action()
            return
        panel = self.space.panel
        if review is None or (not clicked and panel and panel.isAncestorOf(self.focusWidget())):
            return
        if editor and not self.space.prepare_write(editor, whole=True):
            if output:
                show_toast("请先核对正在编辑的单元格，再复制或导出")
            return
        if action not in (self._undo, self._redo):
            # 没有草稿时「下一处」只导航到待核格，不能先把视口带回旧格。
            if editor or action in (self._preview_amounts, self._next_pending) or self.space.prepare_write(table):
                action()
            return
        history = review._undo if action == self._undo else review._redo
        if not history:
            return
        positions = history[-1][3]
        # 原图菜单在结果折叠时仍允许撤销画线和单格编辑，批量写入必须能核对目标。
        if clicked and (not positions or (len(positions) == 1 and not self.space.result_interactive)):
            action()
        elif self.space.prepare_write(table, cells=positions, history_action=action, from_menu=clicked):
            action()

    def confirm_history(self, action, count):
        review = self._review
        revision = review.revision
        label = "撤销" if action == self._undo else "重做"

        def apply():
            # 异步确认只授权打开提示时的那一步，换表或历史变化后不再执行。
            if self._review is review and review.revision == revision:
                action()

        dialog = MessageDialog(self, "核对跨屏修改", f"本次{label}涉及 {count} 格，无法同时显示。是否继续？",
                               confirm_text=label, cancel_text="取消")
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.accepted.connect(apply)
        dialog.open()

    def _undo(self):
        if self._amount_preview:
            self._cancel_amounts()
            return
        if self._review is not None and self._review.can_undo:
            self._restore_review(self._review.undo())

    def _redo(self):
        if self._amount_preview:
            self._cancel_amounts()
            return
        if self._review is not None and self._review.can_redo:
            self._restore_review(self._review.redo())

    def _restore_review(self, positions):
        if positions is not None:
            self._refresh_cells(positions)
        else:
            self._restore_review_geometry()
            self._refresh()

    def _restore_review_geometry(self):
        grid = self._review.document.grid
        x, y = self._review.origin
        bounds = QRect(x, y, grid.vertical_lines[-1], grid.horizontal_lines[-1])
        self._current.rect = bounds
        scope = self._current.scope_suggestions.get(_key(bounds))
        if scope is not None:
            self._current.suggestion, self._current.message = scope
            self._fill_schemes(grid)
        self._canvas.bounds = bounds
        self._canvas.set_grid(grid)

    def _next_pending(self):
        if self._amount_preview or self._review is None or not self.space.result_interactive:
            return
        self._commit_editor()
        cells = self._review.pending_cells()
        if not cells:
            return
        current = (self._table.currentRow(), self._table.currentColumn())
        target = next((cell for cell in cells if cell > current), cells[0])
        self._focus_cell(*target)

    def _focus_cell(self, row, column):
        # Ctrl+Enter 跳转时 Ctrl 还按着，不能把上一格保留在待复制选区。
        self._table.setCurrentCell(row, column, QItemSelectionModel.ClearAndSelect)
        self._table.scrollToItem(self._table.currentItem())
        self._table.focus_table()

    def _locate_cell(self, row, column, *, reveal_source=False):
        grid = self._review.document.grid
        row, column = grid.anchor(row, column)
        self._focus_cell(row, column)
        self._locate_source_cell(row, column, reveal_source=reveal_source)

    def _locate_source_cell(self, row, column, *, reveal_source=False):
        if self.mode != "table" or self._canvas is None or self._review is None:
            return
        if reveal_source and self.space.hidden:
            self.space.show_card("source")
        if not isinstance(self._canvas, GridCanvas):
            return
        row, column = self._canvas.grid.anchor(row, column)
        self._canvas.select_cell(row, column)
        rect = self._canvas.grid.cell_rect(row, column)
        scale = self._canvas.scale
        x = (self._canvas.bounds.x() + rect.center_x) * scale
        y = (self._canvas.bounds.y() + rect.center_y) * scale
        view = self._area.viewport().size()
        xmargin = max(24, min(round(rect.width * scale / 2), view.width() // 4))
        ymargin = max(24, min(round(rect.height * scale / 2), view.height() // 4))
        self._area.ensureVisible(round(x), round(y), xmargin, ymargin)

    def _commit_editor(self):
        # 快捷键会先于编辑器收键，输出和确认前先保存仍在输入框里的改字。
        if editor := self.cell_editor():
            delegate = self._table.itemDelegate()
            delegate.commitData.emit(editor)
            delegate.closeEditor.emit(editor, QStyledItemDelegate.NoHint)
            self._table.focus_table()

    def _confirm(self):
        if self._amount_preview:
            return
        row, column = self._table.currentRow(), self._table.currentColumn()
        if self._review is not None and row >= 0:
            before = self._review.document.cell(row, column).text
            had_pending = bool(self._review.pending_cells())
            self._commit_editor()
            # 提交改字时若仍不平，必须让用户看过新差额后再单独确认。
            confirmed = before == self._review.document.cell(row, column).text and self._review.confirm(row, column)
            if confirmed:
                self._refresh_cells({(row, column)}, text_changed=False)
            if self._review.pending_cells():
                self._next_pending()
            else:
                self._advance_after_confirm(just_finished=confirmed or had_pending)

    def _advance_after_confirm(self, *, just_finished):
        target = next_pending_target(self._states, self._index, self._state.current)
        if target is not None:
            same_page = target.page == self._index
            if not same_page:
                self.show_page(target.page)
            if target.table != self._state.current:
                self._select_table(target.table)
            self._locate_cell(*target.cell)
            if target.wrapped:
                note = f"已回到第 {target.page + 1} 页继续复核，共 {target.count} 处待核对"
            elif not same_page:
                note = f"已跳至第 {target.page + 1} 页，共 {target.count} 处待核对"
            else:
                note = f"已跳至{region_label(target.table)}，共 {target.count} 处待核对"
            self._status.setText(self._page_prefix() + note)
            show_toast(note)
            return
        self._table.focus_table()
        note = review_completion_note(self._states)
        if just_finished or note != "全部核对完成":
            self._status.setText(self._page_prefix() + note)
            show_toast(note)

    def _sheets(self, pages=None):
        """已分析的表按页序排成工作表，保留每张表对应的原始页和表号。"""
        groups, _ = sheet_groups(self._states, pages)
        sheets = []
        for members in groups:
            page, index = members[0]
            if self._file_document or len(self.pages) > 1:
                name = f"第{page + 1}页-{region_label(index)}"
            else:
                name = region_label(index) if len(self._states[page].tables) > 1 else export.SHEET_NAME
            documents = [self._states[p].tables[i].review.document for p, i in members]
            document = documents[0] if len(documents) == 1 else export.stack(documents, True)
            sheets.append((name, document, members))
        return sheets

    def _pending_note(self, sheets, whole=True, plan=None):
        # 不拦输出：xlsx 会按异常级别着色并加批注，复制和其他格式只在提示里带上剩余数量。
        count = sum(document.pending_count for _name, document, _members in sheets)
        note = f"（尚有 {count} 处待核对）" if count else ""
        _, conflicts = sheet_groups(self._states, plan.table_pages if plan else None)
        copied = {member for _, _, members in sheets for member in members}
        for page, reason in conflicts.items():
            previous = (page - 1, len(self._states[page - 1].tables) - 1)
            if whole or (page, 0) in copied or previous in copied:
                note += "；" + _conflict_note(page, reason)
        if not whole:
            return note
        note += (plan or ExportPlan.evaluate(self._states)).note
        unjoined = [page + 1 for page, index in copied
                    if index == 0 and self._states[page].tables[0].joined
                    and not previous_ready(self._states, page)]
        if unjoined:
            note += f"；第 {'、'.join(map(str, sorted(unjoined)))} 页未找到可衔接的上一页表格，已单独导出"
        return note

    def _selection_document(self, selected):
        document = self._review.document
        position = (self._index, self._state.current)
        group = next(m for m in sheet_groups(self._states)[0] if position in m)
        types = None
        if len(group) > 1:
            # 无表头的续页、缺列的续页也要沿用整表复制时的列含义。
            documents = [self._states[p].tables[i].review.document for p, i in group]
            combined = column_types(export.stack(documents, True))
            types = tuple(combined[c] for c in assess(documents[0], document).columns)
        return export.selection_document(document, selected, flatten=False, types=types)

    def _copy(self):
        """复制当前这张表；跨页接起来的续表一起复制。"""
        if self._review is None or self._amount_preview:
            return
        self._commit_editor()
        sheets = self._sheets()
        position = (self._index, self._state.current)
        sheet = next(sheet for sheet in sheets if position in sheet[2])
        name, document, members = sheet
        copy_capture_table(document)
        scope = f"「{name}」（含续表，共 {len(members)} 张）" if len(members) > 1 else f"当前表「{name}」"
        show_toast(f"已复制{scope}，可粘贴到 Excel / WPS" + self._pending_note([sheet], whole=False))

    def _choose_export(self, plan, can_export):
        dialog = MessageDialog(
            self, "选择导出范围",
            f"已完成 {plan.count} 页。切页或按 Esc 可取消等待。"
            + plan.failure_warning,
            confirm_text="导出全部（等待识别完成）", cancel_text="取消",
            alternate_text=f"导出已完成部分（{plan.count} 页）" if can_export else None,
            links=self._failure_links(plan.failed), on_link=self.show_page)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        result = dialog.exec()
        if result == MessageDialog.Accepted:
            return "wait"
        return "partial" if result == MessageDialog.Alternate else "cancel"

    def _cancel_export(self):
        if self._pending_export:
            _, toast = self._pending_export
            self._pending_export = None
            toast.close()

    def _resume_export(self):
        if not self._pending_export or ExportPlan.evaluate(self._states).waiting:
            return
        if self.space.composing:
            # 组字结束信号在编辑器写回前发出，等本次输入事件处理完再取导出快照。
            self.space.compositionEnded.connect(
                self._resume_export, Qt.ConnectionType(Qt.QueuedConnection.value | Qt.SingleShotConnection.value))
            return
        action, _ = self._pending_export
        self._cancel_export()
        if action == self._export_file:
            self._review_command(action)
        else:
            action()

    def _export_plan(self, action):
        self._cancel_export()
        plan = ExportPlan.evaluate(self._states)
        strategy = plan.strategy
        if strategy == "choose":
            tables = action == self._export_file
            choice = self._choose_export(plan, bool(plan.table_pages if tables else plan.completed))
            if choice == "cancel":
                return None
            strategy, plan = plan.resolve(choice, ExportPlan.evaluate(self._states))
            if strategy == "wait":
                anchor = self._export if tables else self.text_pane.word
                toast = show_toast("识别完成后自动导出", ("取消", self._cancel_export),
                                   anchor=anchor, duration=0)
                self._pending_export = action, toast
                return None
        if not plan.completed:
            show_message(self, "没有可导出的页面", plan.failure_warning,
                         links=self._failure_links(plan.failed), on_link=self.show_page)
            return None
        if strategy == "confirm" and not ask_confirmation(
                self, "部分页面识别失败", plan.failure_warning, confirm_text=f"仍导出 {plan.count} 页",
                links=self._failure_links(plan.failed), on_link=self.show_page):
            return None
        return plan

    def _recheck_export(self, plan):
        # 保存框也会处理后台回调。不能写入已失效的快照，也不能把新完成的页追加进来。
        latest = ExportPlan.evaluate(self._states)
        if not set(plan.completed).issubset(latest.completed):
            show_message(self, "导出范围已变化", latest.failure_warning + "请重新选择导出范围。",
                         links=self._failure_links(latest.failed), on_link=self.show_page)
            return False
        return latest.failed == plan.failed or ask_confirmation(
            self, "部分页面识别失败", latest.failure_warning, confirm_text=f"仍导出 {plan.count} 页",
            links=self._failure_links(latest.failed), on_link=self.show_page)

    def _word_page(self, index):
        state, page = self._states[index], self.pages[index]
        pane = self._text_panes.get(index)
        number = index + 1
        reviews = [table.review for table in state.tables]
        previous = pane.layout_page if isinstance(pane, DocumentPane) else None
        if previous and previous.is_current(page, reviews):
            return previous
        # 未打开的页不创建编辑器。曾经看过的页可能在表格模式下改过，按来源迁移段落。
        size = previous.size_px if previous else page.render().size().toTuple()
        layout = build_page_layout(page, size, state.tokens, reviews, included=state.included)
        if previous:
            layout = carry_edits(layout, previous)
        elif pane and pane._document.draft is not None:
            layout = import_draft(layout, pane._document)
        if layout is None:
            raise ValueError(f"第 {number} 页的草稿与版式冲突，请返回该页核对。")
        return layout

    def _word_path(self, scope):
        directory = self.space.settings.value("table/export_dir", "") or QStandardPaths.writableLocation(
            QStandardPaths.DocumentsLocation)
        dialog = QFileDialog(self, f"导出 Word · {scope}", directory, "Word 文档 (*.docx)")
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        # 让系统按补齐后缀的最终路径确认覆盖。
        dialog.setDefaultSuffix("docx")
        dialog.selectFile(f"{scope}_{QDateTime.currentDateTime().toString('yyyy-MM-dd_HH-mm-ss')}.docx")
        path = dialog.selectedFiles()[0] if dialog.exec() else None
        dialog.deleteLater()
        return path

    def export_text(self):
        self._cancel_export()
        if self.space.composing:
            show_toast("请先完成输入法组字")
            return
        pane = self.text_pane
        text = page_text(pane.layout_page) if isinstance(pane, DocumentPane) else pane._document.text()
        path, _ = QFileDialog.getSaveFileName(self, "导出文字", "识别文字.txt", "文本文件 (*.txt)")
        if path:
            try:
                Path(path).write_text(text, encoding="utf-8")
            except OSError as exc:
                logging.exception("导出识别文字失败")
                show_message(self, "无法导出文字", save_error_hint(exc))
            else:
                show_toast("已导出文字")

    def _export_word(self, *, translated=False):
        if self.space.composing:
            show_toast("请先完成输入法组字")
            return
        # 两个入口都在文字模式，离开表格时 set_mode 已通过 _settle_table 结束拖线和编辑。
        try:
            if translated:
                self._cancel_export()
                panel = self.space.panel
                if self._index not in ExportPlan.evaluate(self._states).completed:
                    raise ValueError("请等当前页识别完成后再导出。")
                source = self._word_page(self._index)
                if panel.task is not None or not panel.copy.isEnabled() or panel.page != source:
                    raise ValueError("请等当前页译文更新完成后再导出。")
                pages = [panel.snapshot()]
                scope = f"第 {self._index + 1} 页译文"
            else:
                plan = self._export_plan(self._export_word)
                if not plan:
                    return
                pages = [self._word_page(i) for i in plan.completed]
                scope = "原文" + plan.partial_label if plan.partial_label else f"整份原文（共 {len(pages)} 页）"
        except ValueError as exc:
            show_message(self, "暂时无法导出 Word", str(exc))
            return
        if any(page.pending_regions for page in pages) and not ask_confirmation(
                self, "核对导出内容", "有重叠或待确认的表格未纳入文档，是否按当前版式导出？",
                confirm_text="按版式导出"):
            return
        path = self._word_path(scope)
        if not path or (not translated and not self._recheck_export(plan)):
            return
        try:
            if Path(path).suffix.lower() != ".docx":
                raise ValueError("请选择 .docx 文件。")
            docx_export.save(pages, path)
        except ValueError as exc:
            show_message(self, "导出失败", str(exc))
            return
        except OSError as exc:
            show_message(self, "导出失败", f"{save_error_hint(exc)}\n{path}")
            return
        self.space.settings.setValue("table/export_dir", str(Path(path).parent))
        show_toast(f"已导出{scope}", ("复制路径", lambda: QApplication.clipboard().setText(path)))

    def _export_file(self):
        if self._amount_preview:
            return
        self._commit_editor()
        plan = self._export_plan(self._export_file)
        if not plan:
            return
        sheets = self._sheets(plan.table_pages)
        if not sheets:
            show_toast("没有可导出的表格")
            return
        from settings import get_settings
        settings = get_settings()
        directory = settings.value("table/export_dir", "") or QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        filename = f"表格{plan.partial_label}_{QDateTime.currentDateTime().toString('yyyy-MM-dd_HH-mm-ss')}.xlsx"
        # 多张表时不给 CSV：一个 CSV 只装得下一张表。
        filters = EXPORT_FILTERS if len(sheets) == 1 else MULTI_EXPORT_FILTERS
        # 选保存位置时后台可能又分析完几页；提示必须和上面定下的导出内容同一时刻算。
        note = self._pending_note(sheets, plan=plan)
        tables = (self._states[page].tables[index] for _, _, members in sheets for page, index in members)
        snapshots = [(table, table.review.document) for table in tables]
        # 接续表共用一个工作表，表头取第一段的设置。
        frozen = {name: self._states[p].tables[i].frozen for name, _, members in sheets for p, i in members[:1]}
        path, chosen = QFileDialog.getSaveFileName(self, "导出表格", str(Path(directory) / filename), filters)
        if not path or not self._recheck_export(plan):
            return
        if not Path(path).suffix:
            path += "." + chosen.split("*.")[1].rstrip(")")
        audit = chosen == AUDIT_FILTER
        pages = None
        if audit:
            pages = {name: [p + 1 for p, _ in members] for name, _, members in sheets}
        try:
            export.save([(name, document) for name, document, _members in sheets], path, frozen=frozen,
                        audit=audit, pages=pages)
        except ValueError as exc:
            show_message(self, "导出失败", str(exc))
            return
        except OSError as exc:
            logging.exception("导出表格失败")
            show_message(self, "导出失败", f"{save_error_hint(exc)}\n{path}")
            return
        for table, document in snapshots:
            table.exported = document
        settings.setValue("table/export_dir", str(Path(path).parent))
        count = f" {len(sheets)} 张表" if len(sheets) > 1 else ""
        # 同截图保存：不动剪贴板，提示里可点复制路径。
        show_toast(f"已导出{count}" + note,
                   ("复制路径", lambda: QApplication.clipboard().setText(path)))


def _conflict_note(page, reason):
    return f"第 {page + 1} 页未接续，已分表。{reason}。请检查并修正表头或列线后再接续。"


def _column_name(index):
    name = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name
