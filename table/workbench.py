"""表格校对的表格切换和金额预览；不持有校对文档。"""

import re

from PySide6.QtCore import QEvent, QMimeData, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QFontMetrics, QKeySequence, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QScrollArea, QSizePolicy, QStyle, QStyleOptionViewItem, QTabBar,
)

from styles import tokens as T
from ui import AppButton, MultilineDelegate, show_toast
from .export import to_html, to_tsv
from .reference import draw_link_frame, link_color
from .validation import Severity

AMOUNT_ROLE = Qt.UserRole + 17
SEVERITY_ROLE = Qt.UserRole + 18


def copy_capture_table(document, *, trim=False):
    data = QMimeData()
    text = to_tsv(document)
    data.setText(text.removesuffix("\r\n") if trim else text)
    data.setHtml(to_html(document, excel_clipboard=True))
    QApplication.clipboard().setMimeData(data)


class _SelectionTotal(AppButton):
    _padding = T.SPACE_1

    def _draw_label(self, painter, color):
        super()._draw_label(painter, self.palette().windowText().color())


class SelectionSummary(QFrame):
    """窄栏优先显示可点击的求和，完整汇总可悬停查看。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        self._summary = None
        self._excluded = 0
        self.count = QLabel()
        self.total = _SelectionTotal("")
        self.total.setObjectName("SelectionTotal")
        self.total.setFocusPolicy(Qt.TabFocus)
        self.total.clicked.connect(self._copy)
        self.average = QLabel()
        self.excluded = QLabel()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(T.SPACE_1)
        for label in (self.count, self.average, self.excluded):
            label.setProperty("class", "muted")
        for widget in (self.count, self.total, self.average, self.excluded):
            row.addWidget(widget)
        row.addStretch()
        self.hide()

    def display(self, summary, *, excluded=0):
        self._summary = summary
        self._excluded = excluded
        if summary is None:
            self.excluded.hide()
            self.hide()
            return
        self.count.setText(f"计数 {summary.count}" + (" ·" if summary.total else ""))
        self.count.show()
        self.total.setVisible(bool(summary.total))
        self.average.setVisible(bool(summary.total))
        self.excluded.setText(f"· 已排除 {excluded} 格" if excluded else "")
        self.excluded.setVisible(bool(excluded) and not summary.total)
        self._fit()
        self.show()

    def resizeEvent(self, event):
        self._fit()

    def _fit(self):
        if not self._summary or not self._summary.total:
            return
        total = "求和 " + self._summary.total
        average = "· 均值 " + self._summary.average
        excluded = f"· 已排除 {self._excluded} 格" if self._excluded else ""
        spacing = self.layout().spacing()
        width = self.width() - 2 * self.total._padding
        count_width = self.count.sizeHint().width() + spacing
        metrics = self.total.fontMetrics()
        total_width = metrics.horizontalAdvance(total)
        show_count = count_width + total_width <= width
        self.count.setVisible(show_count)
        if show_count:
            width -= count_width
        self.total.setText(metrics.elidedText(total, Qt.ElideMiddle, width))
        self.average.setText(average)
        show_average = show_count and total_width + spacing + self.average.sizeHint().width() <= width
        self.average.setVisible(show_average)
        used = total_width + (spacing + self.average.sizeHint().width() if show_average else 0)
        self.excluded.setText(excluded)
        show_excluded = bool(excluded) and show_average and used + spacing + self.excluded.sizeHint().width() <= width
        self.excluded.setVisible(show_excluded)
        detail = f"{self.count.text()} {total} {average}"
        if excluded:
            detail += f" {excluded}"
        tip = "点击复制求和结果"
        if not show_average or (excluded and not show_excluded):
            tip += f"（{detail}）"
        self.total.setToolTip(tip)

    def _copy(self):
        total = self._summary.total
        QApplication.clipboard().setText(total.replace(",", ""))
        show_toast(f"已复制求和：{total}")


class TableTabs(QTabBar):
    """表格标签槽宽不随选中、加粗或分析状态变化。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("TableTabs")
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.setElideMode(Qt.ElideNone)
        self.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.setAccessibleName("当前页的表格")

    def tabSizeHint(self, index):
        return QSize(80 + max(0, len(str(self.count())) - 2) * 8, 28)

    def minimumTabSizeHint(self, index):
        return self.tabSizeHint(index)


class TablePicker(QFrame):
    """结果卡左下角的工作表标签；独立滚动，不挤占复核工具。"""

    def __init__(self, area, tabs):
        super().__init__(area)
        self.setObjectName("TablePicker")
        self._tabs = tabs
        self.available = 180
        self._preferred_width = T.WORKBENCH_PILL_HEIGHT
        self.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        self.setMinimumWidth(T.WORKBENCH_PILL_HEIGHT)
        self._layout_signature = None
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(2)
        self._switch = AppButton("切换工作表", kind="icon", icon="table")
        self._switch.clicked.connect(self._choose)
        self._row.addWidget(self._switch)
        self._back = self._arrow("向左滚动工作表标签", -1)
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("TableTabViewport")
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFixedHeight(28)
        self._scroll.setWidget(tabs)
        self._row.addWidget(self._scroll, 1)
        self._forward = self._arrow("向右滚动工作表标签", 1)
        self._scroll.horizontalScrollBar().valueChanged.connect(self._sync_arrows)
        self._scroll.horizontalScrollBar().rangeChanged.connect(self._sync_arrows)
        self._reveal_timer = QTimer(self, singleShot=True)
        self._reveal_timer.timeout.connect(self.reveal_current)
        tabs.currentChanged.connect(lambda _index: self._reveal_timer.start(0))
        self.hide()

    def sizeHint(self):
        return QSize(self._preferred_width, T.WORKBENCH_PILL_HEIGHT)

    def _choose(self):
        menu = QMenu(self)
        for index in range(self._tabs.count()):
            action = menu.addAction(self._tabs.tabText(index),
                                    lambda checked=False, i=index: self._tabs.setCurrentIndex(i))
            action.setCheckable(True)
            action.setChecked(index == self._tabs.currentIndex())
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.mapToGlobal(self.rect().topLeft()))

    def _arrow(self, label, direction):
        button = AppButton(label, self, kind="icon", icon="chevron-left" if direction < 0 else "chevron-right")
        button.setAccessibleName(label)
        button.clicked.connect(lambda: self._scroll_by(direction))
        self._row.addWidget(button)
        return button

    def _scroll_by(self, direction):
        bar = self._scroll.horizontalScrollBar()
        bar.setValue(bar.value() + direction * max(80, round(self._scroll.viewport().width() * .8)))

    def _sync_arrows(self, *_args):
        bar = self._scroll.horizontalScrollBar()
        self._back.setEnabled(bar.value() > bar.minimum())
        self._forward.setEnabled(bar.value() < bar.maximum())

    def refresh(self, reveal=False):
        if self._tabs.count() < 2:
            self.hide()
            return
        self.show()
        available = self.available
        tab_size = self._tabs.tabSizeHint(0)
        self._scroll.setFixedHeight(tab_size.height())
        tab_width = tab_size.width()
        content_width = tab_width * self._tabs.count()
        self._tabs.setFixedSize(content_width, tab_size.height())
        compact = available < tab_width + 2 * (T.WORKBENCH_PILL_HEIGHT + self._row.spacing())
        self._switch.setVisible(compact)
        self._switch.setToolTip("切换工作表 · " + self._tabs.tabText(self._tabs.currentIndex()))
        self._scroll.setVisible(not compact)
        overflow = not compact and content_width > available
        self._back.setVisible(overflow)
        self._forward.setVisible(overflow)
        width = T.WORKBENCH_PILL_HEIGHT if compact else min(available, content_width)
        # 让页脚一次分配标签和来源的位置。强制改宽会在相邻控件移动前先盖住它们一帧。
        if width != self._preferred_width:
            self._preferred_width = width
            self.updateGeometry()
        self._row.activate()
        signature = (self._tabs.count(), available, tab_width)
        if reveal or signature != self._layout_signature:
            self._reveal_timer.start(0)
        self._layout_signature = signature
        self._sync_arrows()

    def reveal_current(self):
        index = self._tabs.currentIndex()
        if index < 0:
            return
        rect = self._tabs.tabRect(index)
        bar = self._scroll.horizontalScrollBar()
        width = self._scroll.viewport().width()
        if rect.left() < bar.value():
            bar.setValue(rect.left())
        elif rect.right() >= bar.value() + width:
            bar.setValue(rect.right() - width + 1)
        self._sync_arrows()


class AmountDelegate(MultilineDelegate):
    linked = ()
    editing = Signal(bool)

    def eventFilter(self, editor, event):
        # Enter / Tab 会立即打开下一格。空编辑历史不应截走表格的撤销和重做。
        if event.type() == QEvent.ShortcutOverride and (
                event.matches(QKeySequence.Undo) or event.matches(QKeySequence.Redo)
                or event.key() == Qt.Key_Y and event.modifiers() == Qt.ControlModifier):
            document = editor.document()
            if not document.isUndoAvailable() and not document.isRedoAvailable():
                event.ignore()
                return True
        # 选词键交给原生编辑器，跳过父委托的提交、换格与取消。
        if (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape)
                and editor.window().space.composing):
            return False
        return super().eventFilter(editor, event)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        font = option.font
        if re.fullmatch(r"[+−(¥￥$€£\s-]*\d[\d.,'％%()\s-]*", option.text):
            font.setFamily(QFontDatabase.systemFont(QFontDatabase.FixedFont).family())
        font.setPixelSize(T.GEMINI_METRICS["bodySize"])
        option.font = font

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # 连续长编号在列宽达到上限时没有空格可断行，按实际绘制宽度撑高。
        if size.width() > option.rect.width() > 2 * T.SPACE_2:
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            rect = option.rect.adjusted(T.SPACE_2, 0, -T.SPACE_2, 0)
            bounds = QFontMetrics(opt.font).boundingRect(rect, Qt.TextWrapAnywhere, opt.text)
            size.setHeight(max(size.height(), bounds.height() + 4))
        return size

    def updateEditorGeometry(self, editor, option, index):
        font = option.font
        font.setPointSizeF(T.GEMINI_METRICS["bodySize"] * 72 / editor.logicalDpiY())
        editor.document().setDefaultFont(font)
        # 编辑框跟随真实单元格一起滚出视口。多行草稿在格内滚动，不能覆盖相邻行的点击区。
        editor.setGeometry(option.rect)
        if self.parent().panes:
            self.parent().panes.clip_editor(editor, index)

    def createEditor(self, parent, option, index):
        self.editing.emit(True)
        editor = super().createEditor(parent, option, index)
        # Alt+Enter 由委托插入换行，下一次按键到来前要把新行滚到格内。
        editor.cursorPositionChanged.connect(editor.ensureCursorVisible)
        return editor

    def destroyEditor(self, editor, index):
        super().destroyEditor(editor, index)
        self.editing.emit(False)

    def _amount_font(self):
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPixelSize(T.FONT_SM)
        return font

    @staticmethod
    def _amount_lines(preview):
        if preview.status == "ambiguous":
            return (preview.before + " ?",)
        return preview.before, "→ " + preview.after

    def amount_size(self, preview):
        metrics = QFontMetrics(self._amount_font())
        lines = self._amount_lines(preview)
        width = max(metrics.horizontalAdvance(text) for text in lines)
        return QSize(width + 2 * T.SPACE_2, (metrics.height() + T.SPACE_1) * len(lines))

    def paint(self, painter, option, index):
        mode = QApplication.instance().property("theme_mode") or "light"
        colors = T.THEMES[mode]
        preview = index.data(AMOUNT_ROLE)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        current = index == opt.widget.currentIndex()
        selected = bool(opt.state & QStyle.State_Selected)
        opt.state &= ~QStyle.State_HasFocus
        text = opt.text
        opt.text = ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setClipRect(option.rect)
        if preview is None or preview.status not in ("changed", "ambiguous"):
            foreground = colors["table_foreground"]
            linked = any(area.contains(index.column(), index.row()) for area in self.linked)
            severity = index.data(SEVERITY_ROLE)
            if severity:
                token = "table_error" if severity == Severity.ERROR else "table_pending"
                painter.fillRect(option.rect, QColor(colors[token]))
                foreground = colors[token + "_foreground"]
                # 让选区透出待核底色，避免选中后误以为已经核对。
                if selected:
                    painter.fillRect(option.rect, QColor(colors["table_tint"]))
            elif not selected and linked:
                painter.fillRect(option.rect, link_color())
            painter.setPen(QColor(foreground))
            painter.setFont(opt.font)
            painter.drawText(option.rect.adjusted(T.SPACE_2, 2, -T.SPACE_2, -2), int(opt.displayAlignment) | int(Qt.TextWrapAnywhere), text)
            if linked and (selected or severity):
                draw_link_frame(painter, option.rect)
        else:
            ambiguous = preview.status == "ambiguous"
            background = colors["table_pending"] if ambiguous else T.GEMINI[mode]["selected"]
            painter.fillRect(option.rect, QColor(background))
            if selected:
                painter.fillRect(option.rect, QColor(colors["table_tint"]))
            painter.setFont(self._amount_font())
            lines = self._amount_lines(preview)
            rect = option.rect.adjusted(T.SPACE_2, 0, -T.SPACE_2, 0)
            rect.setHeight(rect.height() // len(lines))
            for i, line in enumerate(lines):
                color = "table_pending_foreground" if ambiguous else ("table_foreground" if i or selected else "table_muted")
                painter.setPen(QColor(colors[color]))
                painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, line)
                rect.translate(0, rect.height())
        if current:
            painter.setPen(QPen(QColor(colors["table_green"]), T.GEMINI_METRICS["ring"]))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(option.rect.adjusted(1, 1, -1, -1))
        painter.restore()
