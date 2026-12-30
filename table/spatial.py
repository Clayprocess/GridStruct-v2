"""固定分栏；只有原图视口改变比例，表格与正文由 Qt 原生滚动。"""

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QInputMethodEvent, QKeyEvent, QKeySequence, QPainter, QPainterPath, QRegion, QTextCursor, QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QGraphicsTextItem, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QProgressBar, QSplitter, QStackedWidget, QTableWidget, QTextEdit, QVBoxLayout, QWidget,
)

from styles import tokens as T
from ui import AppSegmented, menu_icon, motion, show_toast, zoom_step
from .reference import ComparisonLink
from .document_view import DocumentPane
from .image_tools import ImageTools

_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit)
_LABELS = {"source": "原图", "result": "结果", "reference": "译文"}
_M = T.GEMINI_METRICS
_INTERACTIVE_EVENTS = frozenset((
    QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
    QEvent.Resize, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod, QEvent.Wheel,
    QEvent.WindowDeactivate, QEvent.UngrabMouse, QEvent.NativeGesture, QEvent.FocusOut,
    QEvent.ShortcutOverride,
))
_WATCHED_EVENTS = _INTERACTIVE_EVENTS | frozenset((
    QEvent.ChildAdded, QEvent.Polish, QEvent.Hide, QEvent.LayoutRequest,
    QEvent.DragEnter, QEvent.Show, QEvent.Paint,
))


class _WaitingPreview(QWidget):
    """文字编辑器尚未就绪时，仍可核对经过处理的原图。"""
    image = None

    def paintEvent(self, event):
        if self.image is None:
            return
        rect = QRect(QPoint(), self.image.size().scaled(self.size(), Qt.KeepAspectRatio))
        rect.moveCenter(self.rect().center())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(rect, self.image)


def draw_popup(painter, rect, colors):
    # 阴影完全留在透明窗口内，避免系统给圆角另套一层矩形阴影。
    m = T.GEMINI_METRICS
    rect = rect.adjusted(8, 8, -8, -12)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(m["shadow"]))
    for i in range(m["small"]):
        painter.setOpacity((m["small"] - i) / (4 * m["small"]))
        r = m["cardRadius"] + i
        painter.drawRoundedRect(rect.adjusted(-i, 4 - i, i, i + 4), r, r)
    painter.setOpacity(1)
    painter.setBrush(QColor(colors["popup"]))
    painter.drawRoundedRect(rect, m["cardRadius"], m["cardRadius"])


class ToolRow(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("CardTools")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(T.SPACE_1)

    def group(self, *widgets):
        group = QWidget()
        row = QHBoxLayout(group)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        for widget in widgets:
            row.addWidget(widget)
        self.layout().addWidget(group)
        return group


class TaskProgress(QProgressBar):
    """沿卡片描边内缘绘制，不参与布局。"""

    def __init__(self, card):
        super().__init__(card)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setTextVisible(False)
        self._fill = 0.
        self._slide = motion.tween(self)
        self._slide.valueChanged.connect(self._set_fill)
        self.hide()

    def _set_fill(self, fraction):
        self._fill = fraction
        self.update()

    def sync(self, text, finished, total):
        self.setAccessibleName(text)
        self.setRange(0, total)
        self.setValue(finished)
        target = finished / total
        self._slide.stop()
        if self.isHidden() or target <= self._fill:
            self._set_fill(target)
        else:
            self._slide.setStartValue(self._fill)
            self._slide.setEndValue(target)
            self._slide.start()
        self.show()

    def paintEvent(self, event):
        colors = T.GEMINI[self.window()._mode]
        # 描边中心距外缘半像素，内缘的半径也要相应减去半个线宽。
        radius = _M["cardRadius"] - T.HAIRLINE / 2
        inner = QPainterPath()
        inner.addRoundedRect(QRectF(0, 0, self.width(), 2 * radius), radius, radius)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setClipPath(inner)
            painter.fillRect(self.rect(), QColor(colors["off"]))
            painter.fillRect(QRectF(0, 0, self.width() * self._fill, self.height()), QColor(colors["accent"]))


class _Card(QWidget):
    header_line = T.SPACE_2 + _M["control"] + T.SPACE_1

    def __init__(self, minimum, key):
        super().__init__()
        self.setMinimumSize(minimum, 326)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_2, T.SPACE_2, T.SPACE_2, T.SPACE_2)
        layout.setSpacing(T.SPACE_2)
        self.header = QHBoxLayout()
        self.header.setSpacing(T.SPACE_1)
        layout.addLayout(self.header)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.progress = TaskProgress(self) if key != "source" else None

    def resizeEvent(self, event):
        if self.progress:
            self.progress.setGeometry(T.HAIRLINE, T.HAIRLINE,
                                      self.width() - 2 * T.HAIRLINE, T.WORKBENCH_PROGRESS_HEIGHT)

    def paintEvent(self, event):
        colors = T.GEMINI[self.window()._mode]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(QColor(colors["sheet"]))
            painter.setPen(QColor(colors["line"]))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), _M["cardRadius"], _M["cardRadius"])
            bottom = self.height() - self.header_line
            for y in (self.header_line, bottom):
                painter.fillRect(T.SPACE_2, y, self.width() - 2 * T.SPACE_2, T.HAIRLINE, QColor(colors["line"]))


class WorkbenchSplit(QWidget):
    compositionEnded = Signal()

    def __init__(self, dialog):
        super().__init__(dialog)
        self.host = dialog
        self.setObjectName("CardSpace")
        self.panel = self.link = None
        self._ime_editor = self._blocked_ime = self._blocked_key = None
        self._press = None
        self.space_down = False
        self.scale = 1.
        self._fit = True
        self._view = self._center = None
        self._cell_move = motion.tween(self)
        self._cell_move.valueChanged.connect(self._scroll_to_cell)
        self._layout = QTimer(self, singleShot=True)
        self._layout.timeout.connect(self.arrange)
        self._cursor = QTimer(self, singleShot=True)
        self._cursor.timeout.connect(self.reveal_cursor)
        from settings import get_settings
        self.settings = get_settings()
        self.folded = set()
        if dialog.pages and self.settings.value("workbench/hideSource") == "yes":
            self.folded.add("source")
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(T.SPACE_2)
        self.splitter.splitterMoved.connect(self.schedule)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_2, 0, T.SPACE_2, T.SPACE_2)
        layout.addWidget(self.splitter)
        self.empty = QLabel("从左上角选择要展开的卡片")
        self.empty.setProperty("class", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty)
        self.panes = {key: _Card(width, key) for key, width in zip(_LABELS, (360, 354, 306))}
        self.order = list(self.panes)
        saved = self.settings.value("workbench/splitOrder", "")
        if sorted(saved.split(",")) == sorted(self.order):
            self.order = saved.split(",")
        self.switches = AppSegmented([(label, key) for key, label in _LABELS.items()], dialog, multiple=True)
        self.switches.button("source").setEnabled(dialog.has_source)
        self.switches.activated.connect(self.toggle)
        for key in self.order:
            card = self.panes[key]
            self.splitter.addWidget(card)
            card.setContextMenuPolicy(Qt.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda pos, k=key: self._menu(k, pos))
        self.source = self.panes["source"].stack
        self.image_tools = ImageTools(self)
        self.panes["source"].layout().addWidget(self.image_tools)
        self.waiting = _WaitingPreview()
        self.source.addWidget(self.waiting)
        self.result = self.panes["result"].stack
        self._sync_cards()
        self.splitter.setSizes([500] * 3)
        # 仅监听工作台宿主及其子控件，避免全局过滤器拦截应用内非控件对象（如数万个 QGraphicsTextItem）。
        self._watch_widget(self.host)

    def _watch_widget(self, widget):
        widget.installEventFilter(self)
        if widget.children():
            for child in widget.findChildren(QWidget):
                child.installEventFilter(self)

    @property
    def composing(self):
        return self._ime_editor is not None

    @property
    def hidden(self):
        return "source" in self.folded

    @property
    def result_interactive(self):
        return "result" not in self.folded

    @property
    def cards(self):
        return {k: QRect(w.mapTo(self, QPoint()), w.size()) for k, w in self.panes.items() if not w.isHidden()}

    def _sync_cards(self):
        for number, (key, card) in enumerate(self.panes.items(), 1):
            present = key == "result" or (self.host.has_source if key == "source" else self.panel is not None)
            card.setVisible(bool(present) and key not in self.folded)
            button = self.switches.button(key)
            button.setChecked(not card.isHidden())
            tip = ("收起" if button.isChecked() else "展开") + _LABELS[key]
            if key != "reference" or self.panel:
                button.setToolTip(f"{tip} (Ctrl+{number})" if present else "当前记录不含原图")
        widths = [card.minimumWidth() for card in self.panes.values() if not card.isHidden()]
        self.empty.setVisible(not widths)
        self.splitter.setVisible(bool(widths))
        # 分隔条的显隐要到下一轮布局才更新。只同步缩窗下限，不在点击栈内强排各栏正文。
        minimum = sum(widths) + max(0, len(widths) - 1) * self.splitter.handleWidth()
        if minimum != self.splitter.minimumWidth():
            self.splitter.setMinimumWidth(minimum)
            self.updateGeometry()
            self.host.layout().activate()
        self.schedule()

    def toggle(self, key):
        if self.composing or self.host._amount_preview:
            self._sync_cards()
            return
        if key == "reference" and self.panel is None:
            self.host.translate()
            return
        self.stop()
        self.folded.symmetric_difference_update({key})
        if key == "source":
            self.settings.setValue("workbench/hideSource", "yes" if self.hidden else "no")
        self._sync_cards()

    def show_card(self, key):
        if key in self.folded:
            self.toggle(key)

    def _menu(self, key, pos):
        menu = QMenu(self)
        visible = [k for k in self.order if k in self.cards]
        if key == "result" and self.host.text_pane is not None:
            pane = self.host.text_pane
            if not isinstance(pane, DocumentPane):
                pane.add_hidden_actions(menu)
            menu.addAction(menu_icon("export"), "导出 TXT\tCtrl+S", self.host.export_text)
            if len(visible) > 1:
                menu.addSeparator()
        i = visible.index(key)
        for offset, icon, label in ((-1, "chevron-left", "左移"), (1, "chevron-right", "右移")):
            if 0 <= i + offset < len(visible):
                target = visible[i + offset]
                menu.addAction(menu_icon(icon), label + _LABELS[key], lambda checked=False, k=target: self.swap(key, k))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.panes[key].mapToGlobal(pos))

    def swap(self, key, target):
        i, j = self.order.index(key), self.order.index(target)
        self.order[i], self.order[j] = target, key
        sizes = self.splitter.sizes()
        for index, name in enumerate(self.order):
            self.splitter.insertWidget(index, self.panes[name])
        self.splitter.setSizes(sizes)
        self.settings.setValue("workbench/splitOrder", ",".join(self.order))
        self.schedule()

    def open_panel(self, panel):
        self.panel = panel
        card = self.panes["reference"]
        card.stack.addWidget(panel)
        card.stack.setCurrentWidget(panel)
        # 标题只保留一行。关闭与折叠是独立动作，折叠时继续接收翻译。
        card.header.insertWidget(0, panel.title, 1)
        card.header.insertWidget(1, panel.direction)
        panel.layout().removeItem(panel._header)
        card.header.addWidget(panel.collapse)
        panel.layout().setContentsMargins(0, 0, 0, 0)
        panel.collapse.setToolTip("关闭译文 (Esc)")
        panel.collapse.setAccessibleName("关闭译文")
        if not isinstance(self.host.text_pane, DocumentPane):
            source = self.host._table if panel.cells else self.host.text_pane._text
            self.link = ComparisonLink(self, panel, source)
        panel.dismissed.connect(self._dismiss)
        self._sync_cards()
        panel.show()

    def dismiss(self):
        if self.panel is None:
            return False
        self.panel.close()
        return True

    def _dismiss(self):
        panel = self.sender()
        if panel is not self.panel:
            return
        self.panel = self.link = None
        panel.progressChanged.disconnect(self.host._sync_translation_progress)
        card = self.panes["reference"]
        card.stack.removeWidget(panel)
        card.progress._slide.stop()
        card.progress.hide()
        # 卡头拥有这些控件。不能在 × 的 clicked 栈中把发送者搬回面板。
        for widget in (panel.title, panel.direction, panel.collapse):
            widget.hide()
            widget.deleteLater()
        self.host.sync_translation()
        self.folded.discard("reference")
        self._sync_cards()

    def schedule(self, *_):
        self._layout.start(0)

    def resizeEvent(self, event):
        self.schedule()

    def arrange(self):
        self._layout.stop()
        d = self.host
        if d.mode == "table" and d._table_pane:
            if d._table.rowCount():
                output = self.panel.output if self.panel else None
                d._table.fit_columns(d._table.width(), d._amount_preview, output)
                if output is not None:
                    self.link.align_tables()
            d._fit_table_tools()
        if self._fit:
            self._fit_image()

    def queue_cursor(self):
        self._cursor.start(0)

    def reveal_cursor(self):
        d = self.host
        if not self.result_interactive or self.composing or self._press:
            return
        if d.mode == "table":
            if d._table.currentItem():
                d._table.scrollToItem(d._table.currentItem())
        elif d.text_pane and not isinstance(d.text_pane, DocumentPane):
            d.text_pane._text.ensureCursorVisible()

    def reveal_amounts(self, cells):
        self.arrange()
        table = self.host._table
        table.scrollToItem(table.item(*next(iter(cells))))

    def _pixel(self, point):
        if self.host.mode == "table":
            return QPointF(point - self.host._canvas.pos()) / self.scale
        return self._view.mapToScene(point) * self.host.text_pane._pixmap.devicePixelRatio()

    def _align(self, pixel, anchor):
        if self.host.mode == "table":
            point = self.host._canvas.pos() + (pixel * self.scale).toPoint()
        else:
            point = self._view.mapFromScene(pixel / self.host.text_pane._pixmap.devicePixelRatio())
        self.pan(anchor - point)

    def remember_center(self):
        if self._view and not self._fit:
            self._center = self._pixel(self._view.viewport().rect().center())

    def set_preview(self, page, view):
        self.stop()
        self._view = view
        self.image_tools.setVisible(bool(self.host.pages))
        if self.host.pages:
            current = self.host.pages[self.host._index]
            # 文档卡等待识别时已有静态预览，仍可旋转、纠偏和去章。
            available = view is not None or self.waiting.image is not None or current.stamp_removal
            self.image_tools.setEnabled(available and not self.host._amount_preview)
            self.image_tools.set_page(current, self.host._regions_mode, view is not None)
        if page is not self.waiting:
            self.waiting.image = None
        self.source.setCurrentWidget(page)
        # 确保预览视口与画布的过滤器位于 QScrollArea 内部过滤器之前，不丢滚轮缩放与平移手势。
        if view is not None:
            view.viewport().installEventFilter(self)
        if self.host._canvas is not None:
            self.host._canvas.installEventFilter(self)
        if self._fit:
            self._fit_image()
        elif view:
            self._apply_scale()
            if self._center is not None:
                self._align(self._center, view.viewport().rect().center())
        self._center = None
        self.schedule()

    def _fit_image(self):
        if self._view is None or not self._view.isVisible():
            return
        size = self._view.viewport().size()
        if self.host.mode == "table":
            scale = self.host._canvas.fit_scale(size)
        else:
            scene = self._view.scene().sceneRect()
            if scene.isEmpty():
                return
            scale = min(size.width() / scene.width(), size.height() / scene.height()) / self.host.text_pane._pixmap.devicePixelRatio()
        self.scale = min(2., max(.01, scale))
        self._apply_scale()

    def _apply_scale(self):
        self._cell_move.stop()
        self.image_tools.sync_zoom(self.scale, self._fit)
        if self.host.mode == "table":
            self.host._canvas.set_scale(self.scale)
        elif self._view:
            scale = self.scale * self.host.text_pane._pixmap.devicePixelRatio()
            # 表格视口上下各有一行工具。给文字视口留出同等滚动余量，切模式时页首也能对齐。
            scene = self._view.scene().sceneRect()
            row = _M["control"] + T.SPACE_2
            margin = 0 if self._fit or scene.height() * scale <= self._view.height() - row * 2 else row / scale
            self._view.setSceneRect(scene.adjusted(0, -margin, 0, margin))
            self._view.setTransform(QTransform.fromScale(scale, scale))

    def center_cell(self, *, immediate=False):
        self._cell_move.stop()
        canvas = self.host._canvas
        rect = canvas.focus_rect()
        if rect.isEmpty() or self._press or not canvas.isVisible():
            return
        view = QRectF(self._view.viewport().rect())
        target = QRectF(rect.topLeft() * canvas.scale, rect.size() * canvas.scale)
        visible = target.translated(canvas.pos())
        # 中间三分之一区域内完整可见的格子无需反复微调。
        dx, dy = view.width() / 3, view.height() / 3
        if view.contains(visible) and view.adjusted(dx, dy, -dx, -dy).contains(visible.center()):
            return
        x, y = self._view.horizontalScrollBar(), self._view.verticalScrollBar()
        start = QPoint(x.value(), y.value())
        end = (target.center() - view.center()).toPoint()
        end = QPoint(max(0, min(end.x(), x.maximum())), max(0, min(end.y(), y.maximum())))
        if start == end:
            return
        if immediate or not motion.motion_enabled():
            self._scroll_to_cell(end)
            return
        # 重新指定端点时 Qt 也会发 valueChanged，不能让上一段的进度带动新目标。
        with QSignalBlocker(self._cell_move):
            self._cell_move.setDuration(T.MOTION_BASE)
            self._cell_move.setStartValue(start)
            self._cell_move.setEndValue(end)
        self._cell_move.start()

    def _scroll_to_cell(self, point):
        self._view.horizontalScrollBar().setValue(point.x())
        self._view.verticalScrollBar().setValue(point.y())

    def reset(self):
        if not self.host._amount_preview:
            self._fit = True
            self._fit_image()

    def set_scale(self, value, point=None):
        view = self._view
        if view is None or self.hidden or self.composing or self.host._amount_preview:
            return
        self._fit = False
        anchor = view.viewport().rect().center() if point is None else point
        pixel = self._pixel(anchor)
        self.scale = min(8., max(.01, value))
        self._apply_scale()
        self._align(pixel, anchor)

    def pan(self, delta):
        self._cell_move.stop()
        for bar, distance in ((self._view.horizontalScrollBar(), delta.x()),
                              (self._view.verticalScrollBar(), delta.y())):
            bar.setValue(bar.value() - round(distance))

    def stop(self):
        self._cell_move.stop()
        self._cursor.stop()
        self.space_down = False
        if self._press:
            widget, cursor, _, _ = self._press
            widget.setCursor(cursor)
            self._press = None

    def _writing_view(self, obj):
        d = self.host
        if not obj.hasFocus():
            return False
        if d.mode == "text":
            if isinstance(d.text_pane, DocumentPane):
                return isinstance(obj, QTextEdit) and obj in d.text_pane.body.views
            return d.text_pane and obj is d.text_pane._text
        return d._table_pane and (obj is d._table or obj is d.cell_editor())

    def _edit_area(self, view, whole, event=None):
        viewport = view.viewport()
        cursor = view.textCursor()
        rect = view.cursorRect()
        if cursor.hasSelection():
            cursor.setPosition(cursor.anchor())
            rect |= view.cursorRect(cursor)
        # 光标贴边仍可见，待删的字可能已经在屏外。只移动副本，保留原生选区和撤销记录。
        elif isinstance(event, QInputMethodEvent) and event.replacementLength():
            start = cursor.position() + event.replacementStart()
            for pos in (start, start + event.replacementLength()):
                cursor.setPosition(max(0, min(pos, view.document().characterCount() - 1)))
                rect |= view.cursorRect(cursor)
        elif isinstance(event, QKeyEvent) and not whole and event.key() in (Qt.Key_Backspace, Qt.Key_Delete):
            if event.key() == Qt.Key_Backspace:
                word, char = QTextCursor.PreviousWord, QTextCursor.PreviousCharacter
                by_word = event.matches(QKeySequence.DeleteStartOfWord)
            else:
                word, char = QTextCursor.NextWord, QTextCursor.NextCharacter
                by_word = event.matches(QKeySequence.DeleteEndOfWord)
            cursor.movePosition(word if by_word else char)
            rect |= view.cursorRect(cursor)
        # 长文全选允许明确替换，不要求一屏放下整篇。提交草稿还须看见展开的正文。
        if whole and isinstance(view, QPlainTextEdit):
            rect |= viewport.rect()
        if rect.height() > min(self.height() - 16, viewport.height()) or rect.width() > self.width() - 16:
            selection = view.textCursor()
            if selection.hasSelection() and selection.selectionStart() == 0 and selection.atEnd():
                part = viewport.rect().intersected(self.rect().translated(-viewport.mapTo(self, QPoint())))
                if part.height() >= view.cursorRect().height() and part.width() >= view.fontMetrics().height():
                    return part
            return view.cursorRect()
        return rect

    def _prepare_cells(self, table, cells, history_action):
        viewport = table.viewport()
        frozen_rows, frozen_columns = table.frozen
        # 冻结区和被它遮住的正文坐标重叠，合成可见区域之前必须分轴检查正文。
        horizontal, vertical = QRect(), QRect()
        target = QRegion()
        for row, column in cells:
            rect = table.visualItemRect(table.item(row, column))
            target |= rect
            if row >= frozen_rows:
                vertical |= rect
            if column >= frozen_columns:
                horizontal |= rect
        left = table.horizontalHeader().sectionPosition(frozen_columns)
        top = table.verticalHeader().sectionPosition(frozen_rows)
        if (horizontal.width() > viewport.width() - left or vertical.height() > viewport.height() - top):
            if history_action is None:
                show_toast("粘贴区域无法完整显示，请扩大窗口或分批粘贴")
            else:
                # 整列修改或改字后行高增加，不能让跨屏历史永久无法撤销。
                table.scrollToItem(table.item(*cells[0]))
                self.host.confirm_history(history_action, len(cells))
            return False
        moved = False
        for bar, span, start, end, edge, extent in (
            (table.horizontalScrollBar(), horizontal, horizontal.left(), horizontal.right(), left, viewport.width()),
            (table.verticalScrollBar(), vertical, vertical.top(), vertical.bottom(), top, viewport.height()),
        ):
            if not span.isEmpty() and (start < edge or end >= extent):
                self._cursor.stop()
                bar.setValue(bar.value() + (start - edge if start < edge else end + 1 - extent))
                moved = True
        if moved:
            return False
        return self._target_visible(table, target)

    def _target_visible(self, view, target):
        viewport = view.viewport()
        visible = viewport.visibleRegion()
        if isinstance(view, QTableWidget) and any(view.frozen):
            # Qt 在不透明主题下从主视口扣除了子视图，三块冻结区仍是可见表格。
            for pane in view.panes.views:
                visible |= pane.viewport().visibleRegion()
        if isinstance(view, QPlainTextEdit):
            # 重排时编辑器与表格可能分步更新。只允许写入真实单元格与编辑器重合的可见部分。
            table = self.host._table
            cell = table.visualItemRect(table.currentItem())
            visible &= cell.translated(-viewport.mapTo(table.viewport(), QPoint()))
        return (target - visible).isEmpty()

    def prepare_write(self, view, *, whole=False, cells=None, history_action=None, event=None, from_menu=False):
        """只定位首次不可见的目标，不重放写入事件。"""
        if not self.result_interactive or not view.isVisible():
            return False
        # 原图工具菜单的按钮先触发动作再收起，Qt 此时可能仍把该菜单当作活动窗口。
        if not self.host.isActiveWindow():
            active = QApplication.activeWindow()
            own_menu = isinstance(active, QMenu) and self.host.isAncestorOf(active.parentWidget())
            if not from_menu or (active is not None and not own_menu):
                return False
        if self.composing and not isinstance(event, QInputMethodEvent):
            return False
        viewport = view.viewport()
        if cells is not None:
            if self._layout.isActive():
                self.arrange()
            if cells:
                return self._prepare_cells(view, cells, history_action)
            # 结构撤销作用于整张表。
            target = QRegion(viewport.rect())
        else:
            if isinstance(view, (QTableWidget, QPlainTextEdit)):
                table = self.host._table
                if table.reveal_covered(table.currentIndex()):
                    return False
            if isinstance(view, QTableWidget):
                target = QRegion(view.visualItemRect(view.currentItem()))
            else:
                target = QRegion(self._edit_area(view, whole, event))
        if target.isEmpty():
            return False
        area = target.boundingRect()
        if self._target_visible(view, target):
            return True
        if self.composing:
            QApplication.sendEvent(view, QInputMethodEvent())
        if isinstance(self.host.text_pane, DocumentPane):
            body = self.host.text_pane.body
            pos = viewport.mapTo(body.widget(), area.center())
            body.ensureVisible(pos.x(), pos.y())
        elif isinstance(view, QTableWidget):
            if area.width() > viewport.width() or area.height() > viewport.height():
                # 超宽单格无法放进视口，至少要求左上角露出。
                first = next(iter(target))
                if viewport.rect().contains(first.topLeft()):
                    return True
                area = first
            self._cursor.stop()
            for bar, pos in ((view.horizontalScrollBar(), area.left()), (view.verticalScrollBar(), area.top())):
                bar.setValue(bar.value() + pos)
        else:
            if isinstance(view, QPlainTextEdit):
                table.scrollToItem(table.currentItem(), table.ScrollHint.PositionAtCenter)
                view.ensureCursorVisible()
            else:
                # 光标可见但待删的换行仍在屏外时，单独定位光标会让下一次退格也被拦下。
                for bar, start, end, edge in (
                    (view.verticalScrollBar(), area.top(), area.bottom(), viewport.height()),
                    (view.horizontalScrollBar(), area.left(), area.right(), viewport.width()),
                ):
                    bar.setValue(bar.value() + (start if start < 0 else max(0, end + 1 - edge)))
        return False

    def _guard_text_menu(self, menu, view):
        def apply(command):
            if self.prepare_write(view, from_menu=True):
                command()

        # 原生菜单直接调用编辑器，不经过 KeyPress。保留复制、全选和原生撤销的连接。
        commands = {"edit-cut": view.cut, "edit-paste": view.paste,
                    "edit-delete": lambda: view.textCursor().removeSelectedText()}
        for action in menu.actions():
            if command := commands.get(action.objectName()):
                action.triggered.disconnect()
                action.triggered.connect(lambda checked=False, run=command: apply(run))

    def _input_key(self, view, event):
        key = event.key()
        if event.isAutoRepeat() and self._blocked_key == key:
            return True
        # 表格粘贴解析剪贴板后按整个区域定位，长按不得在定位后自动补写。
        if isinstance(view, QTableWidget) and event.matches(QKeySequence.Paste):
            return event.isAutoRepeat()
        history = (event.matches(QKeySequence.Undo) or event.matches(QKeySequence.Redo)
                   or key == Qt.Key_Y and event.modifiers() == Qt.ControlModifier)
        commit = key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab)
        fill = isinstance(view, QTableWidget) and key == Qt.Key_D and event.modifiers() == Qt.ControlModifier
        writes = (history or commit or fill or key in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_F2)
                  or event.matches(QKeySequence.Cut) or event.matches(QKeySequence.Paste)
                  or event.text().isprintable() and bool(event.text()))
        if not writes or event.matches(QKeySequence.Copy) or event.matches(QKeySequence.SelectAll):
            return False
        if self.prepare_write(view, whole=history or commit and not event.modifiers() & Qt.AltModifier, event=event):
            return False
        self._blocked_key = key
        event.accept()
        return True

    def _preview_event(self, obj, event):
        view = self._view
        if view is None or obj not in (view.viewport(), self.host._canvas):
            return False
        kind = event.type()
        if kind == QEvent.Resize:
            if obj is view.viewport() and self._fit:
                self.schedule()
            return False
        if kind == QEvent.NativeGesture:
            if event.gestureType() == Qt.ZoomNativeGesture:
                self.set_scale(self.scale * (1 + event.value()), view.viewport().mapFromGlobal(event.globalPosition().toPoint()))
            elif event.gestureType() == Qt.PanNativeGesture:
                self.pan(event.delta())
            return True
        if kind == QEvent.Wheel:
            if not self._press and not event.buttons():
                delta = event.angleDelta().y() or event.pixelDelta().y()
                self.set_scale(self.scale * 1.08 ** (delta / 120), view.viewport().mapFromGlobal(event.globalPosition().toPoint()))
            return True
        if kind == QEvent.MouseButtonPress:
            self._cell_move.stop()
            point = event.position().toPoint()
            if self.host.mode == "table":
                blank = obj is view.viewport() or obj.pans_at(point)
            else:
                blank = not isinstance(view.itemAt(point), QGraphicsTextItem)
            if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton and (self.space_down or blank)):
                self._press = obj, obj.cursor(), event.globalPosition().toPoint(), event.button()
                obj.setCursor(Qt.ClosedHandCursor)
                return True
        if self._press:
            widget, cursor, last, button = self._press
            if kind == QEvent.MouseMove:
                point = event.globalPosition().toPoint()
                self.pan(point - last)
                self._press = widget, cursor, point, button
                return True
            if kind == QEvent.MouseButtonRelease and event.button() == button:
                self.stop()
                return True
        return False

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in _WATCHED_EVENTS:
            return False
        if kind == QEvent.ChildAdded:
            child = event.child()
            if isinstance(child, QWidget):
                self._watch_widget(child)
            return False
        if kind == QEvent.Polish:
            # QAbstractScrollArea 等在构造后给 viewport 挂内部过滤器；Polish 时把工作台过滤器重新置顶。
            obj.installEventFilter(self)
            return False
        if kind == QEvent.Hide:
            if obj is self._view:
                self._cell_move.stop()
            return False
        if kind == QEvent.LayoutRequest:
            if obj in (self.result.currentWidget(), self.panel, self.image_tools):
                self.schedule()
            return False
        if kind == QEvent.DragEnter:
            # 文件交给文档窗口，不能由正文或单元格编辑器把路径插入草稿。
            if (self.host.acceptDrops() and obj is not self.host
                    and isinstance(obj, QWidget) and obj.window() is self.host and event.mimeData().hasUrls()):
                event.ignore()
                return True
            return False
        if kind == QEvent.Show:
            if isinstance(obj, _EDITORS):
                # 单元格编辑器在构造后会被 delegate 挂上过滤器；显示前把工作台过滤器重新置顶。
                obj.installEventFilter(self)
            elif isinstance(obj, QMenu) and self.host.text_pane and obj.parentWidget():
                view = obj.parentWidget().parentWidget()
                if isinstance(view, QTextEdit) and self.host.text_pane.isAncestorOf(view):
                    self._guard_text_menu(obj, view)
            return False
        if kind == QEvent.Paint:
            if isinstance(obj, QMenu) and obj in self.host.findChildren(QMenu):
                with QPainter(obj) as painter:
                    painter.setRenderHint(QPainter.Antialiasing)
                    draw_popup(painter, obj.rect(), T.GEMINI[self.host._mode])
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self.host:
            return False
        if kind in (QEvent.WindowDeactivate, QEvent.UngrabMouse):
            self.stop()
            return False
        if kind == QEvent.InputMethod:
            if self.host._amount_preview and obj is self.host._table:
                return True
            if obj is self._blocked_ime:
                if not event.preeditString():
                    self._blocked_ime = None
                event.accept()
                return True
            if self._writing_view(obj) and (not self.composing or event.replacementLength()):
                writing = event.commitString() or event.replacementLength()
                if (writing or event.preeditString()) and not self.prepare_write(obj, event=event):
                    # Qt 预编辑第一帧就会删选区；整次被拒的组词都不能交给它。
                    if writing or isinstance(obj, QTableWidget) or obj.textCursor().hasSelection():
                        if event.preeditString():
                            self._blocked_ime = obj
                        event.accept()
                        return True
            # 切走焦点后输入法仍可能向原编辑器提交文字。交给原控件同步草稿，不改新焦点的锁。
            if isinstance(obj, _EDITORS) and obj.hasFocus():
                self._ime_editor = obj if event.preeditString() else None
                if self.composing:
                    self.stop()
                else:
                    self.compositionEnded.emit()
                    self.schedule()
            return False
        if kind == QEvent.FocusOut:
            self._blocked_key = None
            self.space_down = False
            if obj is self._ime_editor:
                self._ime_editor = None
                self.compositionEnded.emit()
                self.schedule()
            return False
        if self.composing:
            if kind == QEvent.ShortcutOverride:
                event.accept()
                return True
            return kind in (QEvent.Wheel, QEvent.NativeGesture, QEvent.MouseButtonPress, QEvent.MouseButtonDblClick)
        if kind in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride):
            if event.key() == Qt.Key_Escape and self._press:
                event.accept()
                if kind == QEvent.KeyPress:
                    self.stop()
                return True
            # 拦截文本编辑器的字号快捷键，只让原图响应。
            if step := zoom_step(event):
                event.accept()
                if kind == QEvent.KeyPress:
                    self.set_scale(self.scale * 1.08 ** step)
                return True
            if kind == QEvent.ShortcutOverride:
                return False
            if kind == QEvent.KeyRelease and not event.isAutoRepeat() and event.key() == self._blocked_key:
                self._blocked_key = None
            # 结果折叠后校对快捷键停用，Ctrl+Enter 不能落到焦点开关上重新展开结果。
            if (obj.parentWidget() is self.switches and event.key() in (Qt.Key_Return, Qt.Key_Enter)
                    and event.modifiers() & Qt.ControlModifier):
                return True
            if self.host._amount_preview:
                if event.key() != Qt.Key_Space:
                    return obj is self.host._table and event.key() != Qt.Key_Escape
            elif kind == QEvent.KeyPress and self._writing_view(obj) and self._input_key(obj, event):
                return True
            if not isinstance(obj, _EDITORS) and not isinstance(self.host.focusWidget(), _EDITORS):
                if event.key() == Qt.Key_Space and not isinstance(obj, QAbstractButton):
                    if not event.isAutoRepeat():
                        self.space_down = kind == QEvent.KeyPress
                    return True
            return False
        if self.host._amount_preview and kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if obj is self.host._table.viewport():
                return True
        if kind == QEvent.Wheel and event.modifiers() & Qt.ControlModifier and isinstance(obj.parentWidget(), _EDITORS):
            return True
        return self._preview_event(obj, event)
