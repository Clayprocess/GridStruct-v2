"""工作台的单一视口。卡片是几何槽位，原生正文在各自页面内终身不换父控件。"""

from math import ceil

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QTransform
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QTabBar, QTextEdit, QToolButton, QWidget,
)

from qml import GeminiView
from styles import tokens as T
from ui.motion import tween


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
        self.update()

    def update_opacity(self, value):
        self.opacity = value
        self.update()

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
                rect = QRect((self.width() - 108) // 2, self.height() - 44, 108, 28)
                space = self.parentWidget()
                if rect.intersects(space.footer) or isinstance(QApplication.focusWidget(), QPlainTextEdit):
                    rect.translate(0, -56)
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


def _scroll(view, top):
    view.verticalScrollBar().setValue(top)


class SpatialCanvas(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.host = dialog
        self.background = GeminiView("workbench/Space.qml", self)
        self.background.setFocusPolicy(Qt.NoFocus)
        self.background.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.overlay = Feedback(self)
        self.setObjectName('CardSpace')
        self.cards = {}
        self.heads = {}
        self.panel = None
        self.scale = 1.
        self.offset = QPointF()
        self.composing = False
        self._press = None
        self.space_down = False
        self.candidate = None
        self._layout = QTimer(self, singleShot=True)
        self._layout.timeout.connect(self.arrange)
        self._cursor = QTimer(self, singleShot=True)
        self._cursor.timeout.connect(self.reveal_cursor)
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
        self.hidden = self.settings is not None and self.settings.value("workbench/hideSource") == "yes"
        self._wide = True
        self._native_zoom = False
        QApplication.instance().installEventFilter(self)

    def schedule(self, *_):
        self._layout.start(0)

    def queue_cursor(self):
        if not self._press and self.zoom.state() != QAbstractAnimation.Running:
            self._cursor.start(0)

    def resizeEvent(self, event):
        self.host._stack.setGeometry(self.rect())
        self.background.setGeometry(self.rect())
        self.overlay.setGeometry(self.rect())
        self.overlay.raise_()
        self._wide = self.width() >= (1200 if self._wide else 1224)
        self.schedule()

    def toggle_source(self):
        if not self.composing:
            self.hidden = not self.hidden
            if self.settings is not None:
                self.settings.setValue("workbench/hideSource", "yes" if self.hidden else "no")
            self.offset = QPointF()
            self.arrange()
            self.reveal_cursor()

    def open_panel(self, panel, button):
        self.panel = panel
        self._toggle = button
        button.setChecked(True)
        panel.dismissed.connect(self._dismiss)
        panel.changed.connect(self.schedule)
        panel.show()
        self.arrange()
        self.show_card("reference")

    def _dismiss(self):
        if self.sender() is self.panel:
            self.panel = None
            self._toggle.setChecked(False)
            self._keys = ()
            self.schedule()
            self.queue_cursor()

    def _layout_order(self):
        keys = []
        if self.host.pages and not self.hidden:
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

    def _widths(self):
        count = len(self.order) - bool(self.bottom)
        width = self.width() - 48 - (count - 1) * 16
        if count == 3:
            source, ref = round(.28 * width), round(.34 * width)
            result = width - source - ref
        elif count == 2:
            source = ref = round(.45 * width)
            result = width - source
        else:
            result = min(960, .7 * self.width()) if self.host.mode == "text" else min(1440, width)
            source = ref = result
        widths = dict(source=max(360, source), result=max(420, result), reference=max(340, ref))
        if self.bottom:
            widths[self.bottom] = widths["result"]
        return {k: max(m, round(widths[k] * self.scale)) for k, m in
                (("source", 348), ("result", 362), ("reference", 348))}

    def arrange(self):
        d = self.host
        if self.composing or not self.isVisible():
            return
        self._layout.stop()
        self._layout_order()
        self.bottom = self.below if self._manual else (
            "reference" if len(self.order) == 3 and not self._wide else None)
        self.gap = round(16 * self.scale)
        widths = self._widths()
        self.inset = pad = round(16 * self.scale)
        self.header = {"source": 52, "result": 52, "reference": 52}
        self.foot = {"source": pad, "result": 56, "reference": 0}
        self.sizes = {}
        table = d.mode == "table"
        pane = d.text_pane
        if table:
            grid = d._table
            grid.fit_columns(self.scale, widths["result"] - 2 * pad)
            if grid.rowCount():
                widths["result"] = max(widths["result"], grid.horizontalHeader().length()
                                       + grid.verticalHeader().sizeHint().width() + 2 * pad + 2)
                height = grid.verticalHeader().length() + grid.horizontalHeader().height() + 2
                if grid.state() == grid.State.EditingState:
                    height = max(height, round(92 * self.scale))
            else:
                height = 140
            self.header["result"] += 40
            if d._tabs.count() > 1 and widths["result"] < 510:
                self.header["result"] += 36
        elif pane:
            pane._text.set_scale(self.scale)
            pane._text.resize(widths["result"] - 2 * pad, pane._text.height())
            height = max(round(90 * self.scale), ceil(pane._text.document().size().height()) + 6)
            self.header["result"] += 40
            for b in (pane._next, pane._no_spaces):
                b.setToolButtonStyle(Qt.ToolButtonIconOnly if widths["result"] < 480 else Qt.ToolButtonTextBesideIcon)
        else:
            height = 140
        self.sizes["result"] = widths["result"], height + self.header["result"] + 56 + pad
        if self.bottom:
            widths[self.bottom] = widths["result"]
        d._sidebar.setChecked(self.hidden)
        source = "source" in self.order
        d._source_name.setVisible(source)
        if len(d.pages) > 1:
            d._page_tools.setVisible(source)
            d._page_tools.adjustSize()
        if table:
            d._area.setVisible(source)
            d._source_tools.setVisible(source and d._state.analyzed)
        elif pane:
            pane.preview.setVisible(source)
        if source:
            w = widths["source"]
            image_width = w - 2 * pad
            if table:
                d._schemes.setFixedWidth(140 if w >= 398 else 68)
                d._merge.setVisible(d._merge.isEnabled())
                d._split.setVisible(d._split.isEnabled())
                d._source_tools.fit(w, icons=True)
                if d._source_tools.width() > w - 32:
                    d._schemes.setFixedWidth(68)
                    d._source_tools.fit(w, icons=True)
                pages = d._page_tools.width() if len(d.pages) > 1 else 0
                if not d._source_tools.isHidden() and w < d._source_tools.width() + pages + 110:
                    self.header["source"] += 38
                canvas = d._canvas
                factor = image_width / canvas._pixmap.width()
                if canvas.scale != factor or canvas.width() != image_width:
                    canvas.set_scale(factor)
                h = canvas.height()
            elif pane and pane._pixmap:
                size = pane._pixmap.deviceIndependentSize()
                factor = image_width / size.width()
                pane.preview.setTransform(QTransform.fromScale(factor, factor))
                h = ceil(size.height() * factor)
            else:
                h = 140
            self.sizes["source"] = w, h + self.header["source"] + 2 * pad
        if self.panel:
            w = max(widths["reference"], self.panel.minimumSizeHint().width())
            if self.panel.cells:
                w = max(w, round(88 * self.scale) * self.panel.output.columnCount() + 76)
            h = self.panel.measure(w, self.scale)
            self.sizes["reference"] = w, h
        self._place()
        QApplication.inputMethod().update(Qt.ImCursorRectangle | Qt.ImAnchorRectangle)

    def _rects(self, order, below):
        start = QPoint(round(24 * self.scale), round(12 * self.scale))
        cards = _positions(order, below, self.sizes, self.gap, start)
        spare = self.width() - max(r.right() + 1 for r in cards.values()) - start.x()
        if spare > 0:
            start.setX(start.x() + spare // 2)
        start += self.offset.toPoint()
        return _positions(order, below, self.sizes, self.gap, start)

    def _place(self):
        d = self.host
        self.cards = self._rects(self.order, self.bottom)
        self.heads = {}
        sheets = []
        for key, card in self.cards.items():
            head = self.header[key]
            foot = self.foot[key]
            y, end = card.top(), card.bottom() + 1
            visible = min(end, self.height()) - max(y, 0)
            if visible >= head + foot + 64:
                end = min(end, self.height())
            if visible >= head + 64:
                y = max(y, 0)
            rect = QRect(card.x(), y, card.width(), head)
            # 宽表横向平移时，整表复制和表签跟着可见部分走。
            if key == "result" and rect.width() > 420:
                visible_head = rect.intersected(QRect(0, y, self.width(), head))
                if visible_head.width() >= 420:
                    rect = visible_head
            self.heads[key] = rect
            sheets.append(dict(x=card.x(), y=card.y(), width=card.width(), height=card.height(),
                               rule=y + head - card.y() - 1))
            if key == "reference":
                self.panel.place_card(card, y, end)
                continue
            body = QRect(card.x() + self.inset, y + head + self.inset, card.width() - 2 * self.inset,
                         max(0, end - foot - y - head - self.inset))
            top = y - card.y()
            if key == "source":
                self._source(rect, body, top)
            else:
                self.footer = QRect(rect.x() + 16, end - foot, rect.width() - 32, foot)
                self._result(rect, body, top)
        root = self.background.rootObject()
        root.setProperty("pitch", 20 * self.scale)
        root.setProperty("origin", self.offset)
        root.setProperty("cards", sheets)
        d._mode_bar.raise_()
        self.overlay.raise_()

    def _source(self, rect, body, top):
        d = self.host
        edge = rect.right() - 14
        if d.mode == "table":
            tools = d._source_tools
            if not tools.isHidden():
                tools.move(edge - tools.width(), rect.bottom() - 9 - tools.height())
                if rect.height() == 52:
                    edge -= tools.width() + 8
            image = d._area
        elif d.text_pane:
            image = d.text_pane.preview
        else:
            image = None
        if image:
            image.setGeometry(body)
            _scroll(image, top)
        if len(d.pages) > 1:
            tools = d._page_tools
            tools.move(edge - tools.width(), rect.y() + (52 - tools.height()) // 2)
            edge -= tools.width() + 8
        width = max(0, edge - rect.x() - 18)
        name = d._source_name
        name.setGeometry(rect.x() + 18, rect.y(), width, 52)
        name.setText(name.fontMetrics().elidedText(name.toolTip(), Qt.ElideMiddle, width))

    def _result(self, rect, body, top):
        d = self.host
        d._mode_bar.setGeometry(rect.x() + 14, rect.y() + 2, 152, 48)
        if d.mode == "table":
            content, tools, footer, button = d._table, d._review_tools, d._footer, d._translate
            status = d._info
            if d._tabs.count() > 1:
                picker = d._table_picker
                narrow = self.cards["result"].width() < 510
                picker.available = rect.width() - (32 if narrow else 314)
                picker.refresh()
                picker.move(rect.x() + (16 if narrow else 174), rect.y() + (51 if narrow else 9))
        elif d.text_pane:
            p = d.text_pane
            content, tools, footer, button = p._text, p._tools, p.footer, p._translate
            status = p._status
        else:
            d._wait_label.setGeometry(body)
            return
        button.adjustSize()
        button.move(rect.right() - button.width() - 14, rect.y() + (52 - button.height()) // 2)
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
        footer.setGeometry(self.footer)
        content.setGeometry(body)
        _scroll(content, top)

    def _locked(self):
        return self.composing or bool(self.host._amount_preview)

    def pan(self, delta):
        if self._locked() or not self.cards or not self.isVisible():
            return
        if not self._keys:
            self.arrange()
        bounds = QRect()
        for rect in self.cards.values():
            bounds |= rect
        dx = min(self.width() - 64 - bounds.left(), max(64 - bounds.right(), delta.x()))
        dy = min(self.height() - 64 - bounds.top(), max(64 - bounds.bottom(), delta.y()))
        self.offset += QPointF(dx, dy)
        self._place()

    def show_card(self, key):
        rect = self.cards[key]
        dx = max(0, 16 - rect.left()) + min(0, self.width() - 16 - rect.right())
        if rect.width() > self.width() - 32:
            dx = 16 - rect.left()
        dy = 0
        if rect.top() < 0 or rect.top() + 180 > self.height():
            dy = 12 - rect.top()
        self.pan(QPoint(dx, dy))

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
        # Qt 的键盘导航可能已移动隐藏的滚动条。还原文档中的绝对位置后只移动画布。
        card = self.cards["result"]
        y = self.header["result"] + self.inset
        rect.translate(card.x() + self.inset + view.viewport().x(),
                       card.y() + y + view.viewport().y() + view.verticalScrollBar().value())
        limit = self.rect().adjusted(8, y + view.viewport().y(), -8, -56)
        dx = max(0, limit.left() - rect.left()) + min(0, limit.right() - rect.right())
        dy = max(0, limit.top() - rect.top()) + min(0, limit.bottom() - rect.bottom())
        self.pan(QPoint(dx, dy))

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
        if d.mode == "table":
            table = d._table
            local = table.viewport().mapFrom(self, point)
            index = table.indexAt(local)
            if index.isValid() and table.viewport().rect().contains(local):
                def cell():
                    rect = table.visualRect(index)
                    return table.viewport().mapTo(self, rect.topLeft()) + QPoint(
                        round(u * rect.width()), round(v * rect.height()))
                rect = table.visualRect(index)
                u = (local.x() - rect.x()) / max(1, rect.width())
                v = (local.y() - rect.y()) / max(1, rect.height())
                return cell
        elif d.text_pane:
            text = d.text_pane._text
            local = text.viewport().mapFrom(self, point)
            if text.viewport().rect().contains(local):
                cursor = text.cursorForPosition(local)
                delta = local - text.cursorRect(cursor).topLeft()
                return lambda: text.viewport().mapTo(self, text.cursorRect(cursor).topLeft() + delta)
        for key, rect in self.cards.items():
            if rect.contains(point):
                origin = rect.topLeft() + QPoint(self.inset, self.header[key] + self.inset)
                relative = QPointF(point - origin) / max(1, rect.width() - 2 * self.inset)
                return lambda: (self.cards[key].topLeft() + QPoint(self.inset, self.header[key] + self.inset)
                                + (relative * (self.cards[key].width() - 2 * self.inset)).toPoint())
        world = (QPointF(point) - self.offset) / self.scale
        return lambda: (self.offset + world * self.scale).toPoint()

    def set_scale(self, value, point=None):
        value = min(2., max(.45, value))
        if self._locked() or value == self.scale:
            return
        if point is None:
            point = self.rect().center()
        anchor = self._anchor(point)
        self.scale = value
        self.arrange()
        if self.cards:
            self.pan(point - anchor())
        self.overlay.flash(value)

    def _animate(self, target, point):
        self.zoom.stop()
        self._cursor.stop()
        self._point = point
        self.zoom.setStartValue(self.scale)
        self.zoom.setEndValue(min(2., max(.45, target)))
        self.zoom.start()

    def _step(self, value):
        self.set_scale(value, self._point)

    def _finish_zoom(self):
        if self._edit is not None:
            item, self._edit = self._edit, None
            self.host._table.editItem(item)
            self.reveal_cursor()

    def stop(self):
        self.zoom.stop()
        self._cursor.stop()
        self._native_zoom = False
        self._edit = None
        self._press = None
        self.candidate = None
        self.overlay.slot = None
        self.overlay.update()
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
        self.candidate = None
        self.overlay.slot = None
        for target, card in self.cards.items():
            if target == key or not card.adjusted(-12, -12, 12, 40).contains(point):
                continue
            if target == "result" and point.y() >= min(card.bottom(), self.height()) - 64:
                side = "below"
            else:
                side = "left" if point.x() < card.center().x() else "right"
            self.candidate = self.move_card(key, target, side)
            preview = self._rects(*self.candidate)[key]
            self.overlay.slot = preview.intersected(self.rect().adjusted(2, 2, -2, -2))
            if self.overlay.slot.height() < 40 or self.overlay.slot.width() < 40:
                self.overlay.slot = QRect(point.x() - 70, point.y() - 24, 140, 48)
            break
        self.overlay.update()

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
        others = [k for k in self.order if k != key]
        if others:
            menu.addAction("移到左侧", lambda: self.commit(*self.move_card(key, others[0], "left")))
            menu.addAction("移到右侧", lambda: self.commit(*self.move_card(key, others[-1], "right")))
            if key != "result":
                menu.addAction("移到结果下方", lambda: self.commit(*self.move_card(key, "result", "below")))
        menu.addAction("恢复默认布局", lambda: self.commit(list(self._keys), None, False))
        menu.addAction("返回识别结果", lambda: self.show_card("result"))
        if "source" in self.cards:
            menu.addAction("定位原图", lambda: self.show_card("source"))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.mapToGlobal(point))

    def _mouse(self, obj, event):
        point = self.mapFromGlobal(event.globalPosition().toPoint())
        kind = event.type()
        if self._press:
            key, start, button = self._press
            if kind == QEvent.MouseMove:
                if key == "pan":
                    self.pan(point - start)
                    self._press = key, point, button
                elif self.candidate or (point - start).manhattanLength() >= QApplication.startDragDistance():
                    self._snap(key, point)
            elif kind == QEvent.MouseButtonRelease and button == event.button():
                if self.candidate:
                    self._snap(key, point)
                if self.candidate:
                    self.commit(*self.candidate)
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
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseMove,
                        QEvent.MouseButtonRelease, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod,
                        QEvent.Wheel, QEvent.WindowDeactivate, QEvent.UngrabMouse, QEvent.NativeGesture,
                        QEvent.FocusOut, QEvent.ShortcutOverride):
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self.host:
            return False
        if kind in (QEvent.WindowDeactivate, QEvent.UngrabMouse):
            self.stop()
            return False
        if kind == QEvent.InputMethod and obj.hasFocus():
            self.composing = bool(event.preeditString())
            if self.composing:
                self.stop()
            else:
                self.schedule()
            return False
        if kind == QEvent.FocusOut:
            self.space_down = False
            if self.composing:
                self.composing = False
                self.schedule()
            return False
        if self.composing:
            if kind == QEvent.ShortcutOverride:
                event.accept()
                return True
            if kind == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape):
                return True
            return kind in (QEvent.Wheel, QEvent.NativeGesture, QEvent.MouseButtonPress, QEvent.MouseButtonDblClick)
        if kind in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride):
            if event.key() == Qt.Key_Escape and (self._press or self._edit is not None):
                event.accept()
                if kind == QEvent.KeyPress:
                    self.stop()
                return True
            if kind == QEvent.ShortcutOverride:
                return False
            if self.host._amount_preview:
                return obj is self.host._table and event.key() != Qt.Key_Escape
            if not isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit)):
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
        return self._mouse(obj, event)
