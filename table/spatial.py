"""固定分栏；只有原图视口改变比例，表格与正文由 Qt 原生滚动。"""

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QInputMethodEvent, QKeyEvent, QKeySequence, QPainter, QRegion, QTextCursor, QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QGraphicsTextItem, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QProgressBar, QSizePolicy, QSplitter, QStackedWidget, QTableWidget, QTextEdit, QVBoxLayout, QWidget,
)

from styles import tokens as T
from ui import AppSegmented, menu_icon, zoom_step
from ui.motion import tween
from .reference import ComparisonLink
from .document_view import DocumentPane
from .image_tools import ImageTools

_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit)
_LABELS = {"source": "原图", "result": "结果", "reference": "译文"}
_M = T.GEMINI_METRICS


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


class StatusLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        line = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width())
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            painter.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, line)

    def setText(self, message):
        super().setText(message)
        self.setToolTip(message)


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
    """进度轨叠在卡头与正文之间的留白内，不参与布局。"""

    def __init__(self, card):
        super().__init__(card)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setTextVisible(False)
        self._fill = 0.
        self._slide = tween(self)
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
        radius = self.height() / 2
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            for ratio, role in ((1, "off"), (self._fill, "accent")):
                painter.setBrush(QColor(colors[role]))
                painter.drawRoundedRect(QRectF(0, 0, self.width() * ratio, self.height()), radius, radius)


class _Card(QWidget):
    header_line = T.SPACE_3 + _M["control"] + T.SPACE_1

    def __init__(self, minimum, key):
        super().__init__()
        self.setMinimumSize(minimum, 326)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_3, T.SPACE_3, T.SPACE_3, T.SPACE_3)
        layout.setSpacing(T.SPACE_2)
        self.header = QHBoxLayout()
        self.header.setSpacing(T.SPACE_1)
        layout.addLayout(self.header)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.footer_height = 0
        self.progress = TaskProgress(self) if key != "source" else None

    def resizeEvent(self, event):
        if self.progress:
            self.progress.setGeometry(T.SPACE_3, self.header_line + T.HAIRLINE,
                                      self.width() - 2 * T.SPACE_3, T.WORKBENCH_PROGRESS_HEIGHT)

    def paintEvent(self, event):
        colors = T.GEMINI[self.window()._mode]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(QColor(colors["sheet"]))
            painter.setPen(QColor(colors["line"]))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), _M["cardRadius"], _M["cardRadius"])
            bottom = self.height() - T.SPACE_3 - self.footer_height - T.SPACE_1
            for y in (self.header_line, bottom):
                painter.fillRect(T.SPACE_3, y, self.width() - 2 * T.SPACE_3, T.HAIRLINE, QColor(colors["line"]))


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
        self.splitter.setHandleWidth(T.SPACE_3)
        self.splitter.splitterMoved.connect(self.schedule)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_3, 0, T.SPACE_3, T.SPACE_3)
        layout.addWidget(self.splitter)
        self.empty = QLabel("从左上角选择要展开的卡片")
        self.empty.setProperty("class", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty)
        self.panes = {key: _Card(width, key) for key, width in zip(_LABELS, (316, 354, 306))}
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
        self.source_bottom = QVBoxLayout()
        self.source_bottom.addWidget(self.image_tools)
        self.panes["source"].layout().addLayout(self.source_bottom)
        self.waiting = QWidget()
        self.source.addWidget(self.waiting)
        self.result = self.panes["result"].stack
        self._sync_cards()
        self.splitter.setSizes([500] * 3)
        QApplication.instance().installEventFilter(self)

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
        for key, card in self.panes.items():
            present = key == "result" or (self.host.has_source if key == "source" else self.panel is not None)
            card.setVisible(bool(present) and key not in self.folded)
            button = self.switches.button(key)
            button.setChecked(not card.isHidden())
            tip = ("收起" if button.isChecked() else "展开") + _LABELS[key]
            if key == "source":
                tip = tip + " (Ctrl+\\)" if present else "当前记录不含原图"
            button.setToolTip(tip)
        empty = all(card.isHidden() for card in self.panes.values())
        self.empty.setVisible(empty)
        self.splitter.setVisible(not empty)
        # Qt 会分轮传递最小尺寸。恢复或关闭一栏后，下一次缩窗必须立即按可见栏数计算。
        self.splitter.refresh()
        self.layout().activate()
        self.host.layout().activate()
        self.schedule()

    def toggle(self, key):
        if self.composing or self.host._amount_preview:
            self._sync_cards()
            return
        if key == "reference" and self.panel is None:
            if self._can_translate():
                self._translate_button().click()
            else:
                self._sync_cards()
            return
        self.stop()
        self.folded.symmetric_difference_update({key})
        if key == "source":
            self.settings.setValue("workbench/hideSource", "yes" if self.hidden else "no")
        self._sync_cards()

    def _can_translate(self):
        return self.result.currentWidget() is not self.host._waiting and self._translate_button().isEnabled()

    def _translate_button(self):
        return self.host._translate if self.host.mode == "table" else self.host.text_pane._translate

    def show_card(self, key):
        if key in self.folded:
            self.toggle(key)

    def _menu(self, key, pos):
        menu = QMenu(self)
        visible = [k for k in self.order if k in self.cards]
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

    def open_panel(self, panel, button):
        self.panel = panel
        self._toggle = button
        button.setChecked(True)
        card = self.panes["reference"]
        card.stack.addWidget(panel)
        card.stack.setCurrentWidget(panel)
        # 标题只保留一行。关闭与折叠是独立动作，折叠时继续接收翻译。
        card.header.insertWidget(0, panel.title, 1)
        # 译表保留方向工具行，与结果表的校对工具行等高。
        if not panel.cells:
            card.header.insertWidget(1, panel.direction)
        card.header.addWidget(panel.collapse)
        panel.layout().setContentsMargins(0, 0, 0, 0)
        panel.collapse.setToolTip("关闭译文 (Ctrl+Shift+T / Esc)")
        panel.collapse.setAccessibleName("关闭译文")
        panel.dismissed.connect(self._dismiss)
        if not isinstance(self.host.text_pane, DocumentPane):
            source = self.host._table if panel.cells else self.host.text_pane._text
            self.link = ComparisonLink(self, panel, source)
        self._sync_cards()
        panel.show()

    def dismiss(self):
        if self.panel is None:
            return False
        self.panel.close()
        return True

    def _dismiss(self):
        panel = self.panel
        if self.sender() is panel:
            # 原面板要等到下一轮事件才销毁。先移出栈，否则立即重开会收到一次 Hide 并取消新任务。
            self.panes["reference"].stack.removeWidget(panel)
            for widget in (panel.title, panel.direction, panel.collapse):
                widget.setParent(panel)
            self.panel = self.link = None
            self._toggle.setChecked(False)
            self.folded.discard("reference")
            self._sync_cards()

    def schedule(self, *_):
        self._layout.start(0)

    def resizeEvent(self, event):
        self.schedule()

    def _align_footers(self):
        # 原图工具会折行，错误和校对提示也会换行。只比较各栏内容高度，排除上次补齐的留白。
        heights = {}
        for key, card in self.panes.items():
            if card.isHidden():
                continue
            bottom = self.source_bottom if key == "source" else card.stack.currentWidget().bottom
            if bottom.spacing() != T.SPACE_1:
                bottom.setSpacing(T.SPACE_1)
            height = (bottom.heightForWidth(card.stack.width()) if bottom.hasHeightForWidth()
                      else bottom.sizeHint().height())
            heights[card] = bottom, height - bottom.contentsMargins().top()
        common = max(_M["control"], max((height for _, height in heights.values()), default=0))
        for card, (bottom, height) in heights.items():
            bottom.setContentsMargins(0, common - height, 0, 0)
            if card.footer_height != common:
                card.footer_height = common
                card.update()

    def arrange(self):
        self._layout.stop()
        self._align_footers()
        d = self.host
        self.switches.button("reference").setEnabled(self._can_translate())
        if d.mode == "table" and d._table_pane:
            if d._table.rowCount():
                output = self.panel.output if self.panel else None
                d._table.fit_columns(d._table.width(), d._amount_preview, output)
                if output is not None:
                    self.link.align_tables()
            d._table_picker.available = d._table.width()
            d._table_picker.refresh()
            for label in (d._position, d._selected_count):
                label.setVisible(d._table.width() >= 510)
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
        self.image_tools.setEnabled(view is not None and not self.host._amount_preview)
        if self.host.pages:
            self.image_tools.set_page(self.host.pages[self.host._index], self.host._regions_mode)
        self.source.setCurrentWidget(page)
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
        for bar, distance in ((self._view.horizontalScrollBar(), delta.x()),
                              (self._view.verticalScrollBar(), delta.y())):
            bar.setValue(bar.value() - round(distance))

    def stop(self):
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

    def prepare_write(self, view, *, whole=False, target=None, event=None, from_menu=False):
        """只定位首次不可见的目标，不重放写入事件。"""
        if not self.result_interactive or not view.isVisible():
            return False
        # 原生菜单关闭到触发动作之间，Qt 可能尚未把活动窗口交回工作台。
        if not self.host.isActiveWindow() and not (from_menu and QApplication.activeWindow() is None):
            return False
        if self.composing and not isinstance(event, QInputMethodEvent):
            return False
        viewport = view.viewport()
        if target is None:
            if isinstance(view, QTableWidget):
                target = QRegion(view.visualItemRect(view.currentItem()))
            else:
                target = QRegion(self._edit_area(view, whole, event))
        if target.isEmpty():
            return False
        area = target.boundingRect()
        visible = viewport.visibleRegion()
        if isinstance(view, QPlainTextEdit):
            # 重排时编辑器与表格可能分步更新。只允许写入真实单元格与编辑器重合的可见部分。
            table = self.host._table
            cell = table.visualItemRect(table.currentItem())
            visible &= cell.translated(-viewport.mapTo(table.viewport(), QPoint()))
        if (target - visible).isEmpty():
            return True
        if self.composing:
            QApplication.sendEvent(view, QInputMethodEvent())
        if isinstance(self.host.text_pane, DocumentPane):
            body = self.host.text_pane.body
            pos = viewport.mapTo(body.widget(), area.center())
            body.ensureVisible(pos.x(), pos.y())
        elif isinstance(view, QTableWidget):
            if area.width() > viewport.width() or area.height() > viewport.height():
                # 超宽单格与跨屏批量撤销无法同时放进视口，至少要求首个目标露出。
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
        history = (event.matches(QKeySequence.Undo) or event.matches(QKeySequence.Redo)
                   or key == Qt.Key_Y and event.modifiers() == Qt.ControlModifier)
        commit = key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab)
        writes = (history or commit or key in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_F2)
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
        if kind == QEvent.LayoutRequest and obj in (self.result.currentWidget(), self.panel, self.image_tools):
            self.schedule()
        # 文件交给文档窗口，不能由正文或单元格编辑器把路径插入草稿。
        if (kind == QEvent.DragEnter and self.host.acceptDrops() and obj is not self.host
                and isinstance(obj, QWidget) and obj.window() is self.host and event.mimeData().hasUrls()):
            event.ignore()
            return True
        if kind == QEvent.Show and isinstance(obj, QMenu) and self.host.text_pane and obj.parentWidget():
            view = obj.parentWidget().parentWidget()
            if isinstance(view, QTextEdit) and self.host.text_pane.isAncestorOf(view):
                self._guard_text_menu(obj, view)
        if kind == QEvent.Paint and isinstance(obj, QMenu) and obj in self.host.findChildren(QMenu):
            with QPainter(obj) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                draw_popup(painter, obj.rect(), T.GEMINI[self.host._mode])
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
                        QEvent.Resize, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod, QEvent.Wheel,
                        QEvent.WindowDeactivate, QEvent.UngrabMouse, QEvent.NativeGesture, QEvent.FocusOut,
                        QEvent.ShortcutOverride):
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
