"""工作台的单一视口。卡片是几何槽位，原生正文在各自页面内终身不换父控件。"""

from math import ceil

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QRect, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QTabBar, QTableWidget, QTextEdit, QToolButton, QWidget,
)

from styles import tokens as T
from ui import menu_icon, zoom_step
from ui.motion import tween
from .reference import ComparisonLink

_PAIR_WIDTH = 48 + 360 + 16 + 420
_MOUSE_EVENTS = (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseMove, QEvent.MouseButtonRelease)
_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit)


class StatusLabel(QLabel):
    def paintEvent(self, event):
        line = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width())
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

    def place(self):
        self.window().space.schedule()

    def fit(self, width, *, icons=False):
        for button in self.findChildren(QToolButton):
            if button.property("labelled"):
                compact = icons or width < 580
                button.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon)
        for label in self.findChildren(QLabel):
            if label.property("optional"):
                label.setVisible(width >= 460)
        self.layout().invalidate()
        self.layout().activate()
        if icons:
            self.adjustSize()


class Feedback(QWidget):
    def __init__(self, space):
        super().__init__(space)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.slot = None
        self.hud = ""
        self.fade = tween(self, 140)
        self.fade.setStartValue(1.)
        self.fade.setEndValue(0.)
        self.fade.valueChanged.connect(self.update_opacity)
        self.fade.finished.connect(self.clear_hud)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.fade.start)

    def flash(self, scale):
        self.fade.stop()
        self.hud = f"画布 {round(scale * 100)}%"
        self.update_opacity(1.)
        self.timer.start(850 - self.fade.duration())

    def clear_hud(self):
        self.hud = ""
        self.refresh()

    def update_opacity(self, value):
        self.opacity = value
        self.refresh()

    def refresh(self):
        self.setVisible(bool(self.hud or self.slot))
        if self.isVisible():
            self.move(0, 0)
            self.update()

    def hud_rect(self):
        space = self.parentWidget()
        blocked = [space.footer]
        editor = space.host.focusWidget()
        if isinstance(editor, _EDITORS) and editor.isVisible() and not editor.isReadOnly():
            blocked.append(QRect(editor.mapTo(space, QPoint()), editor.size()))
            if isinstance(editor, (QTextEdit, QPlainTextEdit)):
                blocked.append(editor.cursorRect().translated(editor.viewport().mapTo(space, QPoint())))
        # 结果卡底栏和向上展开的末行编辑框都可能占用底部，优先保持水平居中。
        rect = QRect((self.width() - 108) // 2, self.height() - 44, 108, 28)
        for obstacle in sorted(blocked, key=QRect.top, reverse=True):
            if rect.intersects(obstacle):
                rect.moveBottom(obstacle.top() - 8)
        return rect if self.rect().contains(rect) else QRect()

    def paintEvent(self, event):
        colors = T.GEMINI[self.window()._mode]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            if self.slot:
                fill = QColor(colors["note"])
                fill.setAlphaF(.18)
                painter.setBrush(fill)
                painter.setPen(QPen(QColor(colors["note"]), 2, Qt.DashLine))
                painter.drawRoundedRect(self.slot, 14, 14)
            if self.hud:
                painter.setOpacity(self.opacity)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(colors["text"]))
                rect = self.hud_rect()
                if rect.isEmpty():
                    return
                painter.drawRoundedRect(rect, 14, 14)
                painter.setPen(QColor(colors["sheet"]))
                painter.drawText(rect, Qt.AlignCenter, self.hud)


def _positions(order, below, sizes, gap, start):
    cards = {}
    x = start.x()
    for key in order:
        if key == below:
            continue
        w, h = sizes[key]
        cards[key] = QRect(x, start.y(), w, h)
        if key == "result" and below:
            width, height = sizes[below]
            cards[below] = QRect(x, start.y() + h + gap, width, height)
            w = max(w, width)
        x += w + gap
    return cards


class SpatialCanvas(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.host = dialog
        self._tile_key = None
        self.overlay = Feedback(self)
        self.overlay.hide()
        self.setObjectName('CardSpace')
        self.cards = {}
        self.heads = {}
        self.panel = None
        self.scale = 1.
        self.offset = QPointF()
        self._ime_editor = None
        self._press = None
        self.space_down = False
        self.candidate = None
        self._frame = QTimer(self, singleShot=True, interval=16, timerType=Qt.PreciseTimer)
        self._frame.timeout.connect(self._flush_pan)
        self._layout = QTimer(self, singleShot=True)
        self._layout.timeout.connect(self.arrange)
        self._cursor = QTimer(self, singleShot=True)
        self._cursor.timeout.connect(self.reveal_cursor)
        self.follow = tween(self, 140)
        self.follow.valueChanged.connect(self._move_to)
        self.zoom = tween(self, 80)
        self.zoom.valueChanged.connect(self._step)
        self.zoom.finished.connect(self._finish_zoom)
        self._edit = None
        self._route = QTimer(self, singleShot=True, interval=150)
        self._keys = ()
        from settings import get_settings
        try:
            self.settings = get_settings()
        except OSError:
            self.settings = None
        self._narrow_start = False
        self.hidden = self.settings is not None and self.settings.value("workbench/hideSource") == "yes"
        self._wide = True
        self._native_zoom = False
        QApplication.instance().installEventFilter(self)

    @property
    def composing(self):
        return self._ime_editor is not None

    def schedule(self, *_):
        # 动画每帧已经读取文档高度，异步 documentSizeChanged 留给下一帧合并。
        if self.zoom.state() != QAbstractAnimation.Running:
            self._layout.start(0)

    def queue_cursor(self):
        if not self._press and self.zoom.state() != QAbstractAnimation.Running:
            self._cursor.start(0)

    def paintEvent(self, event):
        mode = self.host._mode
        colors = T.GEMINI[mode]
        dpr = self.devicePixelRatioF()
        side = round(20 * self.scale * dpr)
        if self._tile_key != (mode, dpr, side):
            self._tile_key = mode, dpr, side
            tile = QPixmap(side, side)
            tile.fill(QColor(colors["canvas" if mode == "dark" else "sidebar"]))
            with QPainter(tile) as dot:
                dot.setRenderHint(QPainter.Antialiasing)
                dot.setPen(Qt.NoPen)
                dot.setBrush(QColor(colors["dot"]))
                dot.drawEllipse(QPointF(side / 2, side / 2), dpr, dpr)
            tile.setDevicePixelRatio(dpr)
            self._dots = QBrush(tile)
        radius = T.GEMINI_METRICS["cardRadius"]
        inset = T.GEMINI_METRICS["inset"]
        with QPainter(self) as painter:
            half = round(side / (2 * dpr))
            painter.setBrushOrigin(self.offset.toPoint() - QPoint(half, half))
            painter.fillRect(event.rect(), self._dots)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["sheet"]))
            painter.setRenderHint(QPainter.Antialiasing)
            for key, rect in self.cards.items():
                if event.region().intersects(rect):
                    painter.drawRoundedRect(rect, radius, radius)
                    painter.fillRect(rect.x() + inset, self.heads[key].bottom(),
                                     rect.width() - 2 * inset, 1, QColor(colors["line"]))

    def resizeEvent(self, event):
        if self._narrow_start and not self.narrow:
            self._narrow_start = False
            self._keys = ()
            self.hidden = self.settings is not None and self.settings.value("workbench/hideSource") == "yes"
        self.overlay.setGeometry(self.rect())
        self.overlay.raise_()
        self._wide = self.width() >= (1200 if self._wide else 1224)
        self.schedule()

    @property
    def narrow(self):
        return self.width() < _PAIR_WIDTH

    def fit_first_open(self):
        self.arrange()
        if self.narrow and self.host.mode == "table":
            # 首格变化还会延迟触发定位，不能把顶部操作区或用户已选的视口带走。
            self._cursor.stop()
            if self._narrow_start or not self.offset.isNull() or self.scale != 1:
                return
        # 上下排布还放不下开关时，首开临时收起原图，不覆盖用户偏好。
        if self.host.pages and self.narrow and not self.rect().contains(self.host._sidebar.geometry()):
            self._narrow_start = True
            self.hidden = True
            # 宽表右侧可能在屏幕外，临时使用左侧槽位，放宽后恢复保存的顺序。
            self.order = ["source", "result"]
            self.arrange()
        elif self.cards["result"].right() > self.width():
            self.show_card("result")

    def toggle_source(self):
        if not self.composing:
            self.hidden = not self.hidden
            if self.settings is not None:
                self.settings.setValue("workbench/hideSource", "yes" if self.hidden else "no")
            anchor = self.host._sidebar.pos()
            self.arrange()
            self.pan(anchor - self.host._sidebar.pos())

    def open_panel(self, panel, button):
        self.panel = panel
        panel.collapse.setToolTip("收起译文 (Ctrl+Shift+T / Esc)")
        self._toggle = button
        button.setChecked(True)
        panel.dismissed.connect(self._dismiss)
        panel.changed.connect(self.schedule)
        source = self.host._table if panel.cells else self.host.text_pane._text
        self.link = ComparisonLink(self, panel, source)
        panel.show()
        self.arrange()
        self._move_to(self.offset + self._show_delta(self.cards["reference"]))

    def _dismiss(self):
        if self.sender() is self.panel:
            self.stop()
            self.panel = self.link = None
            self._toggle.setChecked(False)
            self._keys = ()
            self.schedule()
            self.queue_cursor()

    def _layout_order(self):
        keys = []
        if self.host.pages:
            keys.append("source")
        keys.append("result")
        if self.panel:
            keys.append("reference")
        if self._keys != tuple(keys):
            self._keys = tuple(keys)
            self._pref = "workbench/order_" + "_".join(keys)
            self.order, self.below = keys, None
            if len(keys) == 3 and self.settings is not None:
                pair = self.settings.value("workbench/order_source_result", "")
                if str(pair).startswith("result,source,"):
                    self.order = ["result", "source", "reference"]
            if self.settings is not None:
                saved = str(self.settings.value(self._pref, "")).split(",")
                if sorted(saved[:-1]) == sorted(keys) and saved[-1] in ["auto", "row", *keys]:
                    self.order = saved[:-1]
                    self.below = saved[-1] if saved[-1] in keys and saved[-1] != "result" else None
                    self._manual = saved[-1] != "auto"
                    return
            self._manual = False

    def _widths(self, order, below):
        # 右置收起时保留左侧原宽，避免为固定原图按钮把结果卡反推到视口外。
        slot = self.hidden and order[0] == "source" and below != "source"
        count = len(order) - bool(below) - slot
        width = self.width() - 48 - (count - 1) * 16 - (72 if slot else 0)
        if count == 3:
            source, ref = round(.28 * width), round(.34 * width)
            result = width - source - ref
        elif count == 2:
            source = ref = round(.45 * width)
            result = width - source
        else:
            result = min(960, .7 * self.width()) if self.host.mode == "text" else min(1440, width)
            source = ref = result
        widths = dict(source=max(360, source), result=max(362 if self.hidden else 420, result), reference=max(340, ref))
        return {k: max(m, round(widths[k] * self.scale)) for k, m in
                (("source", 348), ("result", 362), ("reference", 348))}

    def arrange(self):
        d = self.host
        if self.composing or not self.isVisible():
            return
        self._layout_order()
        self.bottom = self.below if self._manual else (
            "reference" if len(self.order) == 3 and not self._wide else None)
        if len(self.order) == 2 and "source" in self.order and self.narrow:
            self.bottom = None if self._narrow_start else "source"
        self.gap = self.inset = round(16 * self.scale)
        self.foot = {"source": self.inset, "result": 56, "reference": 0}
        table = d.mode == "table"
        pane = d.text_pane
        d._sidebar.setChecked(self.hidden)
        d._sidebar.setToolTip(("展开原图" if self.hidden else "收起原图") + " (Ctrl+\\)")
        source = "source" in self.order and not self.hidden
        d._source_name.setVisible(source)
        if len(d.pages) > 1:
            d._page_tools.setVisible(source)
            d._page_tools.adjustSize()
        if table:
            d._area.setVisible(source)
            d._source_tools.setVisible(source and d._state.analyzed)
            d._merge.setVisible(d._merge.isEnabled())
            d._split.setVisible(d._split.isEnabled())
        elif pane:
            pane.preview.setVisible(source)
        self.header, self.sizes = self._measure(self.order, self.bottom)
        # 缩放测量已读取新文档高度，消费同一轮 documentSizeChanged，避免再排一次。
        self._layout.stop()
        self._place()
        if self.candidate:
            self._preview_slot(self._press[0])
        QApplication.inputMethod().update(Qt.ImCursorRectangle | Qt.ImAnchorRectangle)

    def _measure(self, order, below, *, preview=False):
        # 预览和落位共用列宽、换行高度与卡间距，试排时不挪动正在编辑的控件。
        d = self.host
        pad = self.inset
        widths = self._widths(order, below)
        header = {"source": 52, "result": 52, "reference": 52}
        table = d.mode == "table"
        pane = d.text_pane
        if not preview:
            self._tool_width = widths["result"]
        available = widths["result"] - 2 * pad
        height = 140
        if table:
            grid = d._table
            if not preview:
                grid.fit_columns(self.scale, available)
            if grid.rowCount():
                widths["result"] = max(available, grid.content_width()) + 2 * pad
                height = grid.verticalHeader().length() + grid.horizontalHeader().height() + 2
                if grid.state() == grid.State.EditingState:
                    height = max(height, round(92 * self.scale))
            header["result"] += 40
            if d._tabs.count() > 1 and available + 2 * pad < 510:
                header["result"] += 36
        elif pane:
            if preview:
                text_height = pane._text.content_height(available)
            else:
                pane._text.set_scale(self.scale)
                pane._text.resize(available, pane._text.height())
                text_height = pane._text.document().size().height()
                for b in (pane._next, pane._no_spaces):
                    b.setToolButtonStyle(Qt.ToolButtonIconOnly if widths["result"] < 480 else Qt.ToolButtonTextBesideIcon)
            height = max(round(90 * self.scale), ceil(text_height) + 6)
            header["result"] += 40
        sizes = {"result": (widths["result"], height + header["result"] + self.foot["result"] + pad)}
        if below:
            widths[below] = widths["result"]
        if self.hidden and "source" in order:
            keep_width = order[0] != "source" and below != "source"
            sizes["source"] = (widths["source"] if keep_width else 56), 52
        elif "source" in order:
            w = widths["source"]
            image_width = w - 2 * pad
            if table:
                tools = d._source_tools
                if not preview:
                    tools.fit(w, icons=True)
                buttons = tools.width() - d._schemes.width()
                combo = 140 if w >= 398 and buttons + 140 <= w - 32 else 68
                if not preview:
                    d._schemes.setFixedWidth(combo)
                    tools.adjustSize()
                pages = d._page_tools.width() if len(d.pages) > 1 else 0
                if not tools.isHidden() and w < buttons + combo + pages + 144:
                    header["source"] += 38
                canvas = d._canvas
                factor = image_width / canvas._pixmap.width()
                if not preview and (canvas.scale != factor or canvas.width() != image_width):
                    canvas.set_scale(factor)
                h = round(canvas._pixmap.height() * factor)
            elif pane and pane._pixmap:
                size = pane._pixmap.deviceIndependentSize()
                factor = image_width / size.width()
                if not preview:
                    pane.preview.setTransform(QTransform.fromScale(factor, factor))
                h = ceil(size.height() * factor)
            else:
                h = 140
            sizes["source"] = w, h + header["source"] + 2 * pad
        if self.panel:
            w = max(widths["reference"], self.panel.minimumSizeHint().width())
            if self.panel.cells:
                w = max(w, round(88 * self.scale) * self.panel.output.columnCount() + 76)
            sizes["reference"] = w, self.panel.measure(w, self.scale, preview=preview)
        return header, sizes

    def _rects(self, order, below, sizes):
        start = QPoint(round(24 * self.scale), round(12 * self.scale))
        cards = _positions(order, below, sizes, self.gap, start)
        spare = self.width() - max(r.right() + 1 for r in cards.values()) - start.x()
        if spare > 0:
            start.setX(start.x() + spare // 2)
        start += self.offset.toPoint()
        return _positions(order, below, sizes, self.gap, start)

    def _place(self):
        # QSS 会在 polish 时清除此属性，排版后再声明底板不透明，Qt 才能复用已绘区域。
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        d = self.host
        self.cards = self._rects(self.order, self.bottom, self.sizes)
        self.heads = {}
        origin = self.offset.toPoint()
        # 整页随画布滚动。页面覆盖完整内容，裁剪留给视口，避免移动时重绘全部可见单元格。
        d._stack.setGeometry(origin.x(), origin.y(),
                             max(card.right() for card in self.cards.values()) + 1 - origin.x(),
                             max(card.bottom() for card in self.cards.values()) + 1 - origin.y())
        if "source" in self.cards:
            d._sidebar.move(self.cards["source"].topLeft() + QPoint(12, (52 - d._sidebar.height()) // 2))
            d._sidebar.raise_()
            if self.hidden:
                del self.cards["source"]
        for key, card in self.cards.items():
            head = self.header[key]
            foot = self.foot[key]
            rect = QRect(card.x(), card.y(), card.width(), head)
            self.heads[key] = rect
            if key == "reference":
                card = card.translated(-origin)
                self.panel.place_card(card, card.y(), card.bottom() + 1)
                continue
            body = card.adjusted(self.inset, head + self.inset, -self.inset, -foot)
            if key == "source":
                self._source(rect, body.translated(-origin))
            else:
                self.footer = QRect(rect.x() + 16, card.bottom() + 1 - foot, rect.width() - 32, foot)
                bar = d._mode_bar
                bar.setGeometry(rect.x() + T.WORKBENCH_PILL_PADDING, rect.y() + (52 - bar.height()) // 2,
                                bar._capsule.width(), bar.height())
                self._result(rect.translated(-origin), body.translated(-origin))
        self.update()
        d._mode_bar.raise_()
        self.overlay.raise_()

    def _source(self, rect, body):
        d = self.host
        edge = rect.right() - 14
        if d.mode == "table":
            tools = d._source_tools
            if not tools.isHidden():
                tools.move(QPoint(edge - tools.width(), rect.bottom() - 9 - tools.height()) - self.offset.toPoint())
                if rect.height() == 52:
                    edge -= tools.width() + 8
            image = d._area
        elif d.text_pane:
            image = d.text_pane.preview
        else:
            image = None
        if image:
            image.setGeometry(body)
        if len(d.pages) > 1:
            tools = d._page_tools
            tools.move(edge - tools.width(), rect.y() + (52 - tools.height()) // 2)
            edge -= tools.width() + 8
        width = max(0, edge - rect.x() - 52)
        name = d._source_name
        name.setGeometry(rect.x() + 52, rect.y(), width, 52)
        name.setText(name.fontMetrics().elidedText(name.toolTip(), Qt.ElideMiddle, width))

    def _result(self, rect, body):
        d = self.host
        if d.mode == "table":
            # 横向长表保留原始列宽，操作区按槽位宽度排版，不推到末列。
            rect.setWidth(self._tool_width)
            content, tools, footer, button = d._table, d._review_tools, d._footer, d._translate
            status = d._info
            if d._tabs.count() > 1:
                picker = d._table_picker
                narrow = rect.width() < 510
                picker.available = rect.width() - (32 if narrow else 314)
                picker.refresh()
                start = T.WORKBENCH_PILL_PADDING + d._mode_bar._capsule.width() + T.SPACE_2
                picker.move(rect.x() + (16 if narrow else start), rect.y() + (51 if narrow else 9))
        elif d.text_pane:
            p = d.text_pane
            content, tools, footer, button = p._text, p._tools, p.footer, p._translate
            status = p._status
        else:
            d._wait_label.setGeometry(body)
            return
        button.move(rect.right() + 1 - button.width() - T.WORKBENCH_PILL_PADDING, rect.y() + (52 - button.height()) // 2)
        available = rect.width() - 32
        if d.mode == "table":
            tools.fit(available)
        used = min(available, tools.sizeHint().width()) if not tools.isHidden() else 0
        tools.setGeometry(rect.x() + 16, rect.bottom() - 38, used, 34)
        room = max(0, available - used - 8)
        width = min(room, status.sizeHint().width())
        if d.mode == "text" and width < status.sizeHint().width():
            width = 0
        status.setGeometry(rect.right() - width - 16, rect.bottom() - 38, width, 34)
        footer.setGeometry(self.footer.translated(-self.offset.toPoint()))
        content.setGeometry(body)

    def _locked(self):
        return self.composing or bool(self.host._amount_preview)

    def _stop_follow(self):
        self.follow.stop()
        if self.panel:
            self.link.pending = None

    def pan(self, delta):
        if self._locked() or not self.cards or not self.isVisible():
            return
        if not self._keys:
            self.arrange()
        self._stop_follow()
        self._move_to(self.offset + QPointF(delta))

    def _move_to(self, position):
        old = self.offset.toPoint()
        self.offset = position
        step = self.offset.toPoint() - old
        if step.isNull():
            return
        # 原生正文随整卡移动。保持视口尺寸、布局与选区，不触发文字重排或重算表头。
        for rect in (*self.cards.values(), *self.heads.values(), self.footer):
            rect.translate(step)
        self.scroll(step.x(), step.y())
        if self.overlay.isVisible():
            self.overlay.move(0, 0)
        if isinstance(self.host.focusWidget(), _EDITORS):
            QApplication.inputMethod().update(Qt.ImCursorRectangle | Qt.ImAnchorRectangle)

    def _flush_pan(self):
        key, start, button = self._press
        delta = self._pointer - start
        # 150% 下奇数位移落在半个物理像素，Qt 会放弃位块复制。余下的 1px 随下一帧或松手结清。
        if self.devicePixelRatioF() % 1 == .5:
            delta = QPoint(int(delta.x() / 2) * 2, int(delta.y() / 2) * 2)
        self.pan(delta)
        self._press = key, start + delta, button

    def _show_delta(self, rect):
        dx = max(0, 16 - rect.left()) + min(0, self.width() - 16 - rect.right())
        if rect.width() > self.width() - 32:
            dx = 16 - rect.left()
        dy = 0
        if rect.top() < 0 or rect.top() + 180 > self.height():
            dy = 12 - rect.top()
        return QPoint(dx, dy)

    def show_card(self, key):
        self.pan(self._show_delta(self.cards[key]))

    def reveal_cursor(self):
        if self._locked() or self._press or not self.cards or not self.isVisible():
            return
        if self._layout.isActive():
            self.arrange()
        d = self.host
        if d.mode == "table":
            view = d._table
            if view.currentItem() is None:
                return
            rect = view.visualItemRect(view.currentItem())
        elif d.text_pane:
            view = d.text_pane._text
            rect = view.cursorRect()
        else:
            return
        rect.translate(view.viewport().mapTo(self, QPoint()))
        self.reveal_rect(rect)

    def reveal_rect(self, rect, *, smooth=False):
        limit = self.rect().adjusted(8, 8, -8, -8)
        dx = max(0, limit.left() - rect.left()) + min(0, limit.right() - rect.right())
        dy = max(0, limit.top() - rect.top()) + min(0, limit.bottom() - rect.bottom())
        if not dx and not dy:
            return
        if not smooth or not self.follow.duration():
            self.follow.stop()
            self._move_to(self.offset + QPointF(dx, dy))
            return
        self.follow.stop()
        # 复用已结束的动画时，设置端点也会发出旧进度的 valueChanged。
        with QSignalBlocker(self.follow):
            self.follow.setStartValue(self.offset)
            self.follow.setEndValue(self.offset + QPointF(dx, dy))
        self.follow.start()

    def reset(self):
        if self._locked():
            return
        self.stop()
        self.set_scale(1.)
        self.offset = QPointF()
        self.arrange()
        self.show_card("result")
        if isinstance(QApplication.focusWidget(), (QTextEdit, QPlainTextEdit)):
            self.reveal_cursor()

    def _anchor(self, point):
        d = self.host
        views = []
        if self.panel:
            views.append(self.panel.output)
        if d.mode == "table":
            views.append(d._table)
        elif d.text_pane:
            views.append(d.text_pane._text)
        for view in views:
            viewport = view.viewport()
            local = viewport.mapFrom(self, point)
            if not viewport.rect().contains(local):
                continue
            if isinstance(view, QTableWidget):
                index = view.indexAt(local)
                if not index.isValid():
                    break
                # 用实际格心做比例原点，奇偶像素宽度来回切换时不会累积半像素的误差。
                rect = view.visualRect(index)
                delta = local - rect.center()
                u, v = delta.x() / rect.width(), delta.y() / rect.height()

                def cell():
                    actual = view.visualRect(index)
                    offset = QPoint(round(u * actual.width()), round(v * actual.height()))
                    self.pan(point - viewport.mapTo(self, actual.center() + offset))

                return cell
            cursor = view.cursorForPosition(local)
            delta = local - view.cursorRect(cursor).center()
            return lambda: self.pan(point - viewport.mapTo(self, view.cursorRect(cursor).center() + delta))
        for key, rect in self.cards.items():
            if rect.contains(point):
                origin = rect.topLeft() + QPoint(self.inset, self.header[key] + self.inset)
                relative = QPointF(point - origin) / max(1, rect.width() - 2 * self.inset)
                return lambda: self.pan(point - self.cards[key].topLeft() - QPoint(self.inset, self.header[key] + self.inset)
                                        - (relative * (self.cards[key].width() - 2 * self.inset)).toPoint())
        world = (QPointF(point) - self.offset) / self.scale
        return lambda: self.pan(point - (self.offset + world * self.scale).toPoint())

    def set_scale(self, value, point=None):
        value = min(2., max(.45, value))
        if self._locked() or value == self.scale:
            return
        self._stop_follow()
        if point is None:
            point = self.rect().center()
        restore = self._zoom_anchor if self.zoom.state() == QAbstractAnimation.Running else self._anchor(point)
        self.scale = value
        self.arrange()
        if self.cards:
            restore()
        self.overlay.flash(value)

    def _animate(self, target, point):
        self._stop_follow()
        if not self.zoom.duration():
            self.set_scale(target, point)
            self._finish_zoom()
            return
        # 一次连续手势只采集一次命中位置，不在逐帧重排时重新命中邻行。
        if self.zoom.state() != QAbstractAnimation.Running or point != self._point:
            self._zoom_anchor = self._anchor(point)
        self.zoom.stop()
        self._cursor.stop()
        self._point = point
        self.zoom.setStartValue(self.scale)
        self.zoom.setEndValue(min(2., max(.45, target)))
        self.zoom.start()

    def _step(self, value):
        if self.zoom.state() == QAbstractAnimation.Running:
            self.set_scale(value, self._point)

    def _finish_zoom(self):
        self._zoom_anchor = None
        if self._edit is not None:
            item, self._edit = self._edit, None
            self.host._table.editItem(item)
            self.reveal_cursor()

    def stop(self):
        self._frame.stop()
        self.follow.stop()
        self.zoom.stop()
        self._zoom_anchor = None
        self._cursor.stop()
        self._native_zoom = False
        self._edit = None
        self._press = None
        self.candidate = None
        self.overlay.slot = None
        self.overlay.refresh()
        self.space_down = False
        if self.host._table_pane is not None:
            self.host._table.stop_interaction()

    def move_card(self, key, target, side):
        order = list(self.order)
        order.remove(key)
        below = self.bottom
        if key in ("result", below):
            below = None
        if side == "below":
            below = key
        order.insert(order.index(target) + (side != "left"), key)
        return order, below

    def _snap(self, key, point):
        for target, card in self.cards.items():
            if target == key or not card.adjusted(-12, -12, 12, 40).contains(point):
                continue
            if target == "result" and point.y() >= min(card.bottom(), self.height()) - 64:
                side = "below"
            else:
                side = "left" if point.x() < card.center().x() else "right"
            candidate = self.move_card(key, target, side)
            if candidate != self.candidate:
                self.candidate = candidate
                self._preview_slot(key)
            return
        self.candidate = None
        self.overlay.slot = None
        self.overlay.refresh()

    def _preview_slot(self, key):
        _, sizes = self._measure(*self.candidate, preview=True)
        preview = self._rects(*self.candidate, sizes)[key]
        # 保留完整槽位，让画布自行裁剪；放手后同样会把新卡平移到可见范围。
        self.overlay.slot = preview.translated(self._show_delta(preview))
        self.overlay.refresh()

    def commit(self, order, below, manual=True):
        if self._locked():
            return
        self.order, self.below, self._manual = order, below, manual
        if self.settings is not None:
            relation = (below or "row") if manual else "auto"
            self.settings.setValue(self._pref, ",".join([*order, relation]))
        self.arrange()

    def _menu(self, key, point):
        menu = QMenu(self)
        others = [k for k in self.order if k != key and k in self.cards]
        if others:
            menu.addAction(menu_icon("chevron-left"), "移到左侧", lambda: self.commit(*self.move_card(key, others[0], "left")))
            menu.addAction(menu_icon("chevron-right"), "移到右侧", lambda: self.commit(*self.move_card(key, others[-1], "right")))
            if key != "result":
                menu.addAction(menu_icon("chevron-down"), "移到结果下方", lambda: self.commit(*self.move_card(key, "result", "below")))
        menu.addAction(menu_icon("plus"), "放大\tCtrl++ / Ctrl+=", lambda: self.set_scale(self.scale * 1.08))
        menu.addAction(menu_icon("minus"), "缩小\tCtrl+-", lambda: self.set_scale(self.scale / 1.08))
        menu.addAction(menu_icon("undo-2"), "重置视图\tCtrl+0", self.reset)
        menu.addSeparator()
        menu.addAction(menu_icon("undo-2"), "恢复默认布局", lambda: self.commit(list(self._keys), None, False))
        menu.addAction(menu_icon("open-wb"), "回到结果卡片", lambda: self.show_card("result"))
        if "source" in self.cards:
            menu.addAction(menu_icon("scan"), "回到原图卡片", lambda: self.show_card("source"))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.mapToGlobal(point))

    def _mouse(self, obj, event):
        point = self.mapFromGlobal(event.globalPosition().toPoint())
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            self.follow.stop()
        if self._press:
            key, start, button = self._press
            if kind == QEvent.MouseMove:
                if key == "pan":
                    self._pointer = point
                    if not self._frame.isActive():
                        self._frame.start()
                elif self.candidate or (point - start).manhattanLength() >= QApplication.startDragDistance():
                    self._snap(key, point)
            elif kind == QEvent.MouseButtonRelease and button == event.button():
                if key == "pan":
                    self.pan(point - start)
                if self.candidate:
                    self._snap(key, point)
                if self.candidate:
                    candidate, self.candidate = self.candidate, None
                    self.commit(*candidate)
                    self.show_card(key)
                self.stop()
            return True
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            return False
        if obj is self.host._canvas and event.button() == Qt.LeftButton and not self.space_down:
            return False
        key = next((k for k, r in self.cards.items() if r.contains(point)), None)
        head = next((k for k, r in self.heads.items() if r.contains(point)), None)
        control = isinstance(obj, (QAbstractButton, QLineEdit, QComboBox, QTabBar))
        if kind == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            if not key and not control:
                self.reset()
                return True
            d = self.host
            if self.scale < .85 and d.mode == "table" and obj is d._table.viewport():
                item = d._table.itemAt(event.position().toPoint())
                if item:
                    d._table.setCurrentItem(item)
                    self._edit = item
                    self._animate(.85, point)
                    return True
        if kind == QEvent.MouseButtonPress:
            if event.buttons() & ~event.button():
                return False
            if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton
                                                     and (self.space_down or (not key and not control))):
                self.stop()
                self._stop_follow()
                self._press = "pan", point, event.button()
                return True
            if head and not control and not isinstance(obj.parentWidget(), QTabBar):
                if event.button() == Qt.RightButton:
                    self._menu(head, point)
                    return True
                if event.button() == Qt.LeftButton:
                    self.stop()
                    self._press = head, point, event.button()
                    return True
        return False

    def _wheel(self, event):
        pixels = event.pixelDelta()
        delta = pixels if not pixels.isNull() else event.angleDelta()
        if delta.isNull():
            if event.phase() == Qt.ScrollEnd:
                self._route.stop()
            return
        if not self._route.isActive() or event.phase() == Qt.ScrollBegin:
            self._scroll = "vertical" if event.modifiers() & Qt.ShiftModifier else (
                "horizontal" if not delta.y() else "zoom")
        self._route.start()
        if self._scroll != "zoom":
            factor = 1 if not pixels.isNull() else .8
            if self._scroll == "vertical":
                self.pan(QPoint(0, round((delta.y() or delta.x()) * factor)))
            else:
                self.pan(delta * factor)
        elif delta.y():
            old = self.zoom.endValue() if self.zoom.state() == QAbstractAnimation.Running else self.scale
            self._animate(old * 1.08 ** (delta.y() / 120), self.mapFromGlobal(event.globalPosition().toPoint()))

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (*_MOUSE_EVENTS, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod,
                        QEvent.Wheel, QEvent.WindowDeactivate, QEvent.UngrabMouse, QEvent.NativeGesture,
                        QEvent.FocusOut, QEvent.ShortcutOverride):
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self.host:
            return False
        if kind in (QEvent.WindowDeactivate, QEvent.UngrabMouse):
            self.stop()
            return False
        if kind == QEvent.InputMethod:
            # 切走焦点后输入法仍可能向原编辑器提交文字。交给原控件同步草稿，不改新焦点的锁。
            if isinstance(obj, _EDITORS) and obj.hasFocus():
                self._ime_editor = obj if event.preeditString() else None
                if self.composing:
                    self.stop()
                else:
                    self.schedule()
            return False
        if kind == QEvent.FocusOut:
            self.space_down = False
            if obj is self._ime_editor:
                self._ime_editor = None
                self.schedule()
            return False
        if self.composing:
            if kind == QEvent.ShortcutOverride:
                event.accept()
                return True
            return kind in (QEvent.Wheel, QEvent.NativeGesture, QEvent.MouseButtonPress, QEvent.MouseButtonDblClick)
        if kind in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride):
            if event.key() == Qt.Key_Escape and (self._press or self._edit is not None):
                event.accept()
                if kind == QEvent.KeyPress:
                    self.stop()
                return True
            # 文本编辑器会接管缩放组合键，统一缩放卡片，保留正文和选区。
            if step := zoom_step(event):
                event.accept()
                if kind == QEvent.KeyPress:
                    self.set_scale(self.scale * 1.08 ** step)
                return True
            if kind == QEvent.ShortcutOverride:
                return False
            if self.host._amount_preview:
                return obj is self.host._table and event.key() != Qt.Key_Escape
            if not isinstance(obj, _EDITORS) and not isinstance(self.host.focusWidget(), _EDITORS):
                if event.key() == Qt.Key_Space and not isinstance(obj, QAbstractButton):
                    if not event.isAutoRepeat():
                        self.space_down = kind == QEvent.KeyPress
                    return True
                if kind == QEvent.KeyPress and not event.modifiers() and event.key() in (Qt.Key_PageDown, Qt.Key_PageUp):
                    step = max(32, self.height() - 220)
                    self.pan(QPoint(0, step if event.key() == Qt.Key_PageUp else -step))
                    return True
            if kind == QEvent.KeyPress and event.key() == Qt.Key_Menu:
                key = next((k for k, card in self.cards.items()
                            if card.contains(obj.mapTo(self, obj.rect().center()))), "result")
                self._menu(key, self.heads[key].center())
                return True
            return False
        if obj is not self and not self.isAncestorOf(obj):
            return False
        if kind in (QEvent.Wheel, QEvent.NativeGesture):
            if not self._locked() and not self._press and self._edit is None:
                if kind == QEvent.Wheel:
                    if not self._native_zoom and not event.buttons():
                        self._wheel(event)
                elif event.gestureType() == Qt.ZoomNativeGesture:
                    self._native_zoom = True
                    self._animate(self.scale * (1 + event.value()), self.mapFromGlobal(event.globalPosition().toPoint()))
                elif event.gestureType() == Qt.EndNativeGesture:
                    self._native_zoom = False
                elif event.gestureType() == Qt.PanNativeGesture:
                    self.pan(event.delta())
            event.accept()
            return True
        if self.host._amount_preview:
            return obj is self.host._table or self.host._table.isAncestorOf(obj)
        return kind in _MOUSE_EVENTS and self._mouse(obj, event)
