"""工作台的单一视口。卡片是几何槽位，原生正文在各自页面内终身不换父控件。"""

from math import ceil

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QRect, QSize, QSignalBlocker, Qt, QTextBoundaryFinder, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QFontMetricsF, QInputMethodEvent, QKeyEvent, QKeySequence, QPainter,
    QPen, QPixmap, QRegion, QTextBlockUserData, QTextCursor, QTextLayout, QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QPushButton, QTabBar, QTableWidget, QTextEdit, QToolButton, QWidget,
)

from styles import tokens as T
from ui import menu_icon, workbench_icon, zoom_step
from ui.motion import tween
from .reference import ComparisonLink
from .result_view import ReferenceGrid
from .workbench import PillLabel, ScaledTool, WorkbenchDropdown, draw_popup

_PAIR_WIDTH = 48 + 360 + 16 + 420
_MOUSE_EVENTS = (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseMove, QEvent.MouseButtonRelease)
_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit)


class _LinePlan(QTextBlockUserData):
    """按 100% 的逻辑宽度记录软换行，随段落释放，不写入正文或撤销栈。"""

    def __init__(self, block, font, width):
        super().__init__()
        self.key = block.revision(), width, font
        self.display = None
        self.ends = []
        self.tabs = []
        text = block.text()
        raw = text.encode("utf-16-le")
        breaks = QTextBoundaryFinder(QTextBoundaryFinder.Line, text)
        layout = QTextLayout(text, font)
        option = block.document().defaultTextOption()
        option.setTabStopDistance(T.WORKBENCH_TAB_STOP)
        layout.setTextOption(option)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(width)
            start = line.textStart()
            end = start + line.textLength()
            # Qt 的位置以 UTF-16 计数，不能用 Python 字符下标切分含生僻字的段落。
            parts = raw[start * 2:end * 2].decode("utf-16-le").split("\t")
            # Qt 的制表位换算会取整，临界处要给相邻光标保留可点击的间距。
            for part in parts[:-1]:
                stop = start + len(part.encode("utf-16-le")) // 2
                edge = line.cursorToX(stop + 1)[0]
                self.tabs.append((line.textStart(), end, stop, edge / width))
                if part and 0 < edge - line.cursorToX(stop)[0] < 2:
                    position = layout.previousCursorPosition(stop)
                    prefix = raw[start * 2:position * 2].decode("utf-16-le")
                    last = raw[position * 2:stop * 2].decode("utf-16-le")
                    self.ends.append((position, prefix, last, None, (edge - line.cursorToX(start)[0]) / width))
                start = stop + 1
            value = parts[-1].rstrip()
            if value and (end * 2 < len(raw) or line.naturalTextWidth() > width - font.pixelSize()):
                stop = start + len(value.encode("utf-16-le")) // 2
                position = layout.previousCursorPosition(stop)
                prefix = raw[start * 2:position * 2].decode("utf-16-le")
                last = raw[position * 2:stop * 2].decode("utf-16-le")
                advance = line.naturalTextWidth()
                following = ""
                if start != line.textStart():
                    # 只度量最后一个制表位后的文字，前面各列已经由原生布局定位。
                    advance -= line.cursorToX(start)[0]
                else:
                    breaks.setPosition(end)
                    next_end = breaks.toNextBoundary() if breaks.isAtBoundary() else layout.nextCursorPosition(end)
                    if next_end > end:
                        following = raw[stop * 2:next_end * 2].decode("utf-16-le").rstrip()
                self.ends.append((position, prefix, last, following, advance / width))
        layout.endLayout()

    def formats(self, metrics, normal, width, option, block, font):
        ranges = []
        for position, prefix, last, following, fraction in self.ends:
            # 回退字体未必同比缩放。行末字距只补足下一词不能挤进本行所需的空间。
            target = width * fraction
            if following is None:
                target -= max(1., option.tabStopDistance() / T.WORKBENCH_TAB_STOP)
            elif following:
                target = max(target, width - metrics.horizontalAdvance(following) + 1.)
            target = min(width - .25, target)
            # 末字可占不足一个逻辑像素，但不能让字形向前倒退。
            advance = target - metrics.horizontalAdvance(prefix)
            if advance <= 0:
                continue
            gap = advance - normal.horizontalAdvance(last)
            span = QTextLayout.FormatRange()
            span.start = position
            span.length = len(last.encode("utf-16-le")) // 2
            span.format.setFontLetterSpacingType(QFont.AbsoluteSpacing)
            span.format.setFontLetterSpacing(gap)
            ranges.append(span)
        if self.tabs:
            return self._fit_tabs(block.text(), font, option, width, ranges)
        return ranges

    def _fit_tabs(self, text, font, option, width, ranges):
        # 字体取整可能让制表符跨档。按与正文同宽的原生行实测，不能把整档差值塞进末字。
        def measure(formats):
            layout = QTextLayout(text, font)
            layout.setTextOption(option)
            layout.setFormats(formats)
            layout.beginLayout()
            while (line := layout.createLine()).isValid():
                line.setLineWidth(width)
            layout.endLayout()
            return layout

        layout = measure(ranges)
        changes = {}
        step = option.tabStopDistance()
        for i, (start, end, tab, fraction) in enumerate(self.tabs):
            line = layout.lineForTextPosition(tab)
            if line.textStart() != start:
                continue
            x = line.cursorToX(tab)[0]
            edge = line.cursorToX(tab + 1)[0]
            wanted = fraction * width
            if tab > start and edge < wanted - step / 2:
                changes[tab] = wanted - step - x + .25
            elif tab > start and (edge > wanted + step / 2 or 0 < edge - x < 1):
                changes[tab] = wanted - x - 1.25
            if start + line.textLength() > end and (i + 1 == len(self.tabs) or self.tabs[i + 1][0] != start):
                # 以制表符结尾的行没有末字可调，保留制表位，给下一词首字补回舍入余量。
                stop = layout.nextCursorPosition(end) if end == tab + 1 else end
                changes[stop] = width - line.horizontalAdvance() + .5
        if not changes:
            return ranges
        spans = {span.start: span for span in ranges}
        for stop, delta in changes.items():
            if abs(delta) > 2:
                continue
            pos = layout.previousCursorPosition(stop)
            span = QTextLayout.FormatRange()
            span.start, span.length = pos, stop - pos
            gap = spans[pos].format.fontLetterSpacing() if pos in spans else 0.
            span.format.setFontLetterSpacingType(QFont.AbsoluteSpacing)
            span.format.setFontLetterSpacing(gap + delta)
            spans[pos] = span
        candidate = list(spans.values())
        measured = measure(candidate)
        for start, end, tab, _ in self.tabs:
            line = measured.lineForTextPosition(tab)
            if line.textStart() != start or start + line.textLength() != end:
                return ranges
            if tab + 1 < end and round(line.cursorToX(tab)[0]) == round(line.cursorToX(tab + 1)[0]):
                return ranges
        for stop in changes:
            line = measured.lineForTextPosition(measured.previousCursorPosition(stop))
            if line.cursorToX(stop)[0] <= line.cursorToX(measured.previousCursorPosition(stop))[0]:
                return ranges
        return candidate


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
            if isinstance(widget, QToolButton):
                ScaledTool(widget)
        self.layout().addWidget(group)
        return group

    def place(self):
        self.window().space.schedule()

    def fit(self, width, *, icons=False):
        scale = self.window().space.scale
        for button in self.findChildren(QToolButton):
            if button.property("labelled"):
                compact = icons or width < 580
                button.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon)
                button.setFixedWidth(round(32 * scale) if compact else button.sizeHint().width())
        for label in self.findChildren(QLabel):
            if label.property("optional"):
                label.setVisible(width >= 460)
        for group in self.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            group.layout().setSpacing(round(2 * scale))
            group.layout().invalidate()
            group.layout().activate()
        self.layout().setSpacing(round(T.SPACE_1 * scale))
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


def _positions(order, below, sizes, gap):
    cards = {}
    x = 0
    for key in order:
        if key in below:
            continue
        w, h = sizes[key]
        cards[key] = QRect(x, 0, w, h)
        if key == "result":
            for lower in below:
                width, height = sizes[lower]
                # 原图在右时下置译文向左扩宽，不能推走原图。
                left = min(x, x + w - width) if lower == "reference" and x == 0 else x
                cards[lower] = QRect(left, h + gap, width, height)
                h += gap + height
                if lower != "reference":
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
        self.cards = self._paint_cards = {}
        self.heads = {}
        self.panel = None
        self._handles = []
        self.scale = 1.
        self.offset = QPointF()
        self._ime_editor = None
        self._blocked_ime = None
        self._blocked_key = None
        self._jump_origin = None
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
        self._route = QTimer(self, singleShot=True, interval=150)
        self._keys = ()
        from settings import get_settings
        try:
            self.settings = get_settings()
        except OSError:
            self.settings = None
        self._narrow_start = False
        self.hidden = self.settings is not None and self.settings.value("workbench/hideSource") == "yes"
        self.reference_width = self.reference_height = 0
        self._native_zoom = False
        self.folded = set()
        self.fold_motion = tween(self, 160)
        self.fold_motion.valueChanged.connect(self._clip_cards)
        self.fold_motion.finished.connect(self._place)
        QApplication.instance().installEventFilter(self)

    def build_toggles(self):
        self.toggles = {"source": self.host._sidebar}
        for key in ("result", "reference"):
            button = QToolButton(self)
            button.setObjectName("SourceToggle")
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda checked=False, k=key: self.toggle(k))
            self.toggles[key] = button
        self.jump = QToolButton(self)
        self.jump.setProperty("class", "outline")
        self.jump.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        self.jump.setFocusPolicy(Qt.NoFocus)
        self.jump.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.jump.clicked.connect(self._jump)
        self.jump.hide()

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

    def paint_dots(self, painter, rect):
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
        half = round(side / (2 * dpr))
        painter.setBrushOrigin(self.offset.toPoint() - QPoint(half, half))
        painter.fillRect(rect, self._dots)

    def paintEvent(self, event):
        colors = T.GEMINI[self.host._mode]
        radius = self.px(T.GEMINI_METRICS["cardRadius"])
        inset = T.GEMINI_METRICS["inset"]
        with QPainter(self) as painter:
            self.paint_dots(painter, event.rect())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["sheet"]))
            painter.setRenderHint(QPainter.Antialiasing)
            for key, rect in self._paint_cards.items():
                if event.region().intersects(rect):
                    painter.drawRoundedRect(rect, radius, radius)
                    painter.fillRect(rect.x() + inset, self.heads[key].bottom(),
                                     rect.width() - 2 * inset, 1, QColor(colors["line"]))

    def resizeEvent(self, event):
        if self._narrow_start and not self.narrow:
            self._narrow_start = False
            if not self.panel:
                self._keys = ()
            self.hidden = self.settings is not None and self.settings.value("workbench/hideSource") == "yes"
        self.overlay.setGeometry(self.rect())
        self.overlay.raise_()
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
        if self.host.pages and self.narrow and not self.rect().contains(self._slots["source"].topLeft() + QPoint(44, 42)):
            self._narrow_start = True
            self.hidden = True
            # 宽表右侧可能在屏幕外，临时使用左侧槽位，放宽后恢复保存的顺序。
            self.order = ["source", "result"]
            self.arrange()
        elif "result" in self.cards and self.cards["result"].right() > self.width():
            self.show_card("result")

    def toggle_source(self):
        self.toggle("source")

    def toggle(self, key):
        if self._locked():
            self.toggles[key].setChecked(key not in self.cards)
            return
        self.stop()
        if key == "source":
            self.hidden = not self.hidden
            if self.settings is not None:
                self.settings.setValue("workbench/hideSource", "yes" if self.hidden else "no")
        else:
            self.folded.symmetric_difference_update({key})
        self.arrange()
        closing = key not in self.cards
        if closing:
            self._release_hidden_focus(self.host.focusWidget())
        if not closing and not self.rect().contains(self.toggles[key].geometry()):
            self.show_card(key)
        self._fold_key = key
        with QSignalBlocker(self.fold_motion):
            self.fold_motion.setStartValue(1. if closing else 0.)
            self.fold_motion.setEndValue(0. if closing else 1.)
        self.fold_motion.start()

    @property
    def result_interactive(self):
        return "result" not in self.folded and not (
            self.fold_motion.state() == QAbstractAnimation.Running and self._fold_key == "result")

    def _release_hidden_focus(self, widget):
        # 裁剪不会像 hide 一样交出焦点，不能让键盘继续修改看不见的单元格。
        if widget and self.host._stack.isAncestorOf(widget):
            center = widget.mapTo(self, widget.rect().center())
            if any(rect.contains(center) for key, rect in self._slots.items()
                   if key not in self.cards or key == "result" and not self.result_interactive):
                self.setFocus(Qt.OtherFocusReason)

    def _clip_cards(self, fraction):
        # 隐藏译文控件会取消流式任务。这里只裁剪其可见区域，原生编辑器也保留原位。
        self._paint_cards = dict(self.cards)
        if fraction:
            key = self._fold_key
            rect = QRect(self._slots[key])
            rect.setWidth(round(rect.width() * fraction))
            self._paint_cards[key] = rect
        region = QRegion(-1, -1, 1, 1)
        for rect in self._paint_cards.values():
            region |= QRegion(rect.translated(-self.host._stack.pos()))
        self.host._stack.setMask(region)
        self.update()

    def _dock(self):
        # 只在原槽越界时把展开入口移到画布边缘。三张卡都收起时仍有独立命中区。
        names = {"source": ("原图", "sidebar"), "result": ("识别结果", "mode-text"), "reference": ("译文", "languages")}
        for index, (key, button) in enumerate(self.toggles.items()):
            if key not in self._slots:
                button.hide()
                continue
            folded = key not in self.cards
            name, icon = names[key]
            label = ("展开" if folded else "收起") + name
            button.setAccessibleName(label)
            button.setToolTip(label + (" (Ctrl+\\)" if key == "source" else ""))
            button.setChecked(folded)
            size = T.WORKBENCH_PILL_HEIGHT if folded else self.px(T.WORKBENCH_PILL_HEIGHT)
            button.setFixedSize(size, size)
            button.setIconSize(QSize(size // 2, size // 2))
            button.setIcon(workbench_icon(icon if folded else "chevron-left", self.host._mode))
            button.move(self._slots[key].topLeft() + QPoint(self.px(12), (self.px(52) - size) // 2))
            dock = folded or key == "source" and self._narrow_start
            if not self.cards or (dock and not self.rect().contains(button.geometry())):
                button.move(12 + index * 40, self.height() - 44)
            button.show()
            button.raise_()
        target = None
        if "reference" in self.cards:
            panel = self.panel
            # 只露折叠箭头时正文和复制按钮仍不可达。
            reference = all(self.rect().contains(w.rect().translated(w.mapTo(self, QPoint())))
                            for w in (panel.direction, panel.copy))
            result = "result" in self.cards and self.rect().contains(self.host._mode_bar.geometry())
            if not reference:
                target = "reference"
            if not result and "result" in self.cards:
                if reference or (self.cards["reference"].intersected(self.rect()).width()
                                 > self.cards["result"].intersected(self.rect()).width()):
                    target = "result"
        if not target and self._narrow_start and "source" in self.cards and not self.rect().intersects(self.cards["source"]):
            target = "source"
        self.jump.setVisible(bool(target))
        if target:
            self.jump.setProperty("card", target)
            self.jump.setText({"reference": "查看译文", "source": "查看原图", "result": "回到结果"}[target])
            side = "chevron-right" if self._slots[target].x() > 0 else "chevron-left"
            if self._slots[target].top() > self.height():
                side = "chevron-down"
            self.jump.setIcon(workbench_icon(side, self.host._mode))
            self._place_jump()

    def _place_jump(self):
        # 首选当前卡片的标题空隙。避开正文、完整底栏和两侧操作，短窗也不截走复制点击。
        d = self.host
        room = QRegion(self.rect())
        controls = [*self.toggles.values(), d._mode_bar]
        if "result" in self.cards:
            controls.append(d._translate if d.mode == "table" else d.text_pane._translate)
        if "reference" in self.cards:
            p = self.panel
            controls.extend((p.direction, p.title, p.copy, p.collapse))
        for key, rect in self.cards.items():
            room -= rect.adjusted(0, 0 if key == "source" else self.px(52), 0, 0)
        for widget in controls:
            if widget.isVisible():
                room -= widget.rect().translated(widget.mapTo(self, QPoint())).adjusted(-3, -3, 3, 3)
        if self.overlay.hud:
            room -= self.overlay.hud_rect()
        button = self.jump
        button.setToolTip(button.text())
        for style in (Qt.ToolButtonTextBesideIcon, Qt.ToolButtonIconOnly):
            button.setToolButtonStyle(style)
            button.adjustSize()
            candidates = [r for r in room if r.width() >= button.width() and r.height() >= button.height()]
            if candidates:
                rect = max(candidates, key=lambda r: r.width())
                button.move(rect.center() - button.rect().center())
                button.raise_()
                return
        # 放大到只见正文时在正文边沿浮动，避开操作栏。
        for key, rect in self.cards.items():
            body = rect.adjusted(0, self.heads[key].height(), 0,
                                 -self.footer.height() if key == "result" else 0).intersected(self.rect())
            if body.width() >= button.width() and body.height() >= button.height():
                button.move(body.right() - button.width() + 1, body.top())
                button.raise_()
                return
        button.hide()

    def open_panel(self, panel, button):
        self.panel = panel
        WorkbenchDropdown(panel.direction)
        for action in panel.findChildren(QPushButton):
            ScaledTool(action)
        self.reference_width = self.reference_height = 0
        self._handles = []
        for cursor in (Qt.SizeHorCursor, Qt.SizeVerCursor, Qt.SizeFDiagCursor):
            handle = QWidget(panel)
            handle.setCursor(cursor)
            handle.setToolTip("拖动调整译文大小")
            self._handles.append(handle)
        panel.collapse.setToolTip("关闭译文 (Ctrl+Shift+T / Esc)")
        panel.collapse.setAccessibleName("关闭译文")
        self._toggle = button
        button.setChecked(True)
        panel.dismissed.connect(self._dismiss)
        panel.changed.connect(self.schedule)
        source = self.host._table if panel.cells else self.host.text_pane._text
        self.link = ComparisonLink(self, panel, source)
        if panel.cells:
            panel.output.setItemDelegate(ReferenceGrid(panel.output))
        panel.show()
        self.arrange()
        self._stop_follow()
        self._cursor.stop()

    def _dismiss(self):
        if self.sender() is self.panel:
            # 关闭译文会重排剩余卡片，取消旧动画，避免 finished 再按已关闭的面板排版。
            self.fold_motion.stop()
            self.stop()
            self._handles = []
            self.panel = self.link = None
            self._jump_origin = None
            self.folded.discard("reference")
            self._toggle.setChecked(False)
            # 下一次快捷键可能早于零延迟布局到达，先同步移除本次译文。
            self.order.remove("reference")
            self.cards.pop("reference", None)
            if self.below == "reference":
                self.below = self.bottom = None
            self._keys = ()
            self.schedule()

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
            if self.settings is not None:
                saved = str(self.settings.value(self._pref, "")).split(",")
                if sorted(saved[:-1]) == sorted(keys) and saved[-1] in ["auto", "row", *keys]:
                    if self.panel:
                        # 两卡关闭译文后可能已换位。只取译文的吸附关系，不回放旧的两卡顺序。
                        slot = saved.index("reference")
                        if saved[-1] == "reference":
                            slot = self.order.index("result") + 1
                            self.below, self._manual = "reference", True
                        elif 0 < slot < len(self.order):
                            self.order.append("reference")
                            return True
                        self.order.insert(slot, "reference")
                    else:
                        self.order = saved[:-1]
                        self.below = "source" if saved[-1] == "source" else None
                        self._manual = saved[-1] != "auto"
                    return
            if self.panel:
                self.order = [*self.order, "reference"]
            else:
                self.order, self.below, self._manual = keys, None, False

    def _lower_cards(self, order, below):
        if below == "reference" and "source" in order:
            # 原图已经在结果下方时，译文只能从原图下沿继续扩展。
            if self.narrow or (self.settings is not None and self.settings.value(
                    "workbench/order_source_result") == "result,source,source"):
                return ["source", "reference"]
        return [below] if below else []

    def _widths(self, lower):
        # 译文是右侧的延伸，永不参与原图和结果两卡的分栏计算。
        width = self.width() - 48
        if self._narrow_start:
            source = result = max(362, width - 72)
        elif self.host.pages and not self.narrow and "source" not in lower:
            source = max(360, round(.45 * (width - 16)))
            result = max(420, width - 16 - source)
        else:
            result = min(960, round(.7 * self.width())) if not self.host.pages else min(1440, width)
            source = result = max(420, result)
        return dict(source=source, result=result, reference=result)

    def px(self, value):
        return round(value * self.scale)

    def _scale_text(self, view, size, width, actual):
        # Qt 把字号取整到像素。补回字距的舍入误差，保留原生选区、撤销和输入法定位。
        document = view.document()
        document.setUseDesignMetrics(True)
        font = view.font()
        font.setFamilies(["Arial", *font.families()])
        font.setHintingPreference(QFont.PreferNoHinting)
        font.setPixelSize(size)
        scaled = QFont(font)
        scaled.setPixelSize(round(size * self.scale))
        scaled.setLetterSpacing(QFont.PercentageSpacing, 100 * size * actual / (width * scaled.pixelSize()))
        # 字距不会缩放制表位。原生排版与行末度量必须共用同一组实际停靠点。
        tab = T.WORKBENCH_TAB_STOP * actual / width
        option = document.defaultTextOption()
        if option.tabStopDistance() != tab and not document.find("\t").isNull():
            option.setTabStopDistance(tab)
            document.setDefaultTextOption(option)
        metrics = QFontMetricsF(scaled)
        plain = QFont(scaled)
        plain.setLetterSpacing(QFont.AbsoluteSpacing, 0)
        normal = QFontMetricsF(plain)
        display = (actual, scaled.pixelSize()) if self.scale != 1. else None
        block = document.begin()
        dirty = False
        while block.isValid():
            plan = block.userData()
            if display and (not plan or plan.key != (block.revision(), width, font)):
                plan = _LinePlan(block, font, width)
                block.setUserData(plan)
            if plan and plan.display != display:
                plan.display = display
                if plan.ends or plan.tabs or block.layout().formats():
                    block.layout().setFormats(plan.formats(metrics, normal, actual, option, block, scaled) if display else [])
                    dirty = True
            block = block.next()
        # setFormats 会清空行缓存。同一字号下也必须让文档重新生成可命中的行。
        if document.defaultFont() != scaled:
            document.setDefaultFont(scaled)
        elif dirty:
            document.markContentsDirty(0, document.characterCount())

    def _size_tools(self):
        d = self.host
        bar = d._mode_bar
        track = bar._capsule
        for label in self.findChildren(PillLabel):
            label.parent().setFixedSize(label.size * self.scale)
        inset = self.px(T.WORKBENCH_TRACK_INSET)
        track.layout().setContentsMargins(inset, inset, inset, inset)
        track.layout().setSpacing(self.px(2))
        track.setFixedSize(track.layout().sizeHint().width(), self.px(T.WORKBENCH_PILL_HEIGHT))
        bar.setFixedHeight(self.px(48))
        if len(d.pages) > 1:
            size = self.px(T.WORKBENCH_PILL_HEIGHT)
            for b in (d._previous_page, d._next_page):
                b.setFixedSize(size, size)
            d._page_input.setFixedSize(self.px(10 + 8 * len(str(len(d.pages)))), size)
        name_font = d._source_name.font()
        name_font.setPixelSize(self.px(T.GEMINI_METRICS["bodySize"]))
        d._source_name.setFont(name_font)
        if d.mode == "table":
            rows = (d._source_tools, d._review_tools, d._info)
            if len(d.pages) > 1:
                d._progress.setFixedWidth(self.px(72))
        elif d.text_pane:
            rows = (d.text_pane._tools, d.text_pane._status)
            d.text_pane._layouts.setFixedWidth(self.px(116))
        else:
            rows = ()
        if len(d.pages) > 1:
            rows += (d._page_tools,)
        for row in rows:
            for widget in [row, *row.findChildren(QWidget)]:
                if isinstance(widget, (QLabel, QToolButton, QLineEdit, QComboBox)):
                    font = widget.font()
                    font.setPixelSize(self.px(T.FONT_SM if isinstance(widget, QLabel) else T.FONT_MD))
                    widget.setFont(font)
                if isinstance(widget, QToolButton):
                    widget.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE) * self.scale)
                if isinstance(widget, (QToolButton, QComboBox)):
                    widget.setFixedHeight(self.px(T.WORKBENCH_PILL_HEIGHT))

    def arrange(self):
        d = self.host
        if self.composing or not self.isVisible():
            return
        middle = self._layout_order()
        self.bottom = self.below if self._manual else None
        if "source" in self.order and self.narrow and self.bottom != "reference":
            self.bottom = "source"
        self.gap = self.inset = round(16 * self.scale)
        self.foot = {"source": self.inset, "result": self.px(56), "reference": 0}
        self._size_tools()
        table = d.mode == "table"
        pane = d.text_pane
        source = "source" in self.order
        if len(d.pages) > 1:
            d._page_tools.fit(self.width(), icons=True)
        if table:
            d._area.setVisible(source)
            d._source_tools.setVisible(source and d._state.analyzed)
            d._merge.setVisible(d._merge.isEnabled())
            d._split.setVisible(d._split.isEnabled())
        elif pane:
            pane.preview.setVisible(source)
        self.header, self.sizes = self._measure(self.order, self.bottom)
        if middle:
            # 两卡已吸附，不再有中间空位。只在重开时选外侧，流式增长不换边。
            left = ["reference", *self.order[:-1]]

            def visible_width(order):
                return self._rects(order, self.bottom, self.sizes)["reference"].intersected(self.rect()).width()

            if visible_width(left) > visible_width(self.order):
                self.order = left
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
        lower = self._lower_cards(order, below)
        widths = self._widths(lower)
        header = {"source": 52, "result": 92, "reference": 52}
        table = d.mode == "table"
        pane = d.text_pane
        if not preview:
            self._tool_width = self.px(widths["result"])
        available = widths["result"] - 32
        height = self.px(140)
        if table:
            grid = d._table
            if not preview:
                grid.fit_columns(self.scale, available, d._amount_preview)
            if grid.rowCount():
                widths["result"] = max(available, grid.content_width()) + 32
                height = grid.verticalHeader().length() + grid.horizontalHeader().height() + 2
                if grid.state() == grid.State.EditingState:
                    height = max(height, round(92 * self.scale))
        elif pane:
            # 原生文档边距属于可撤销的格式，改编辑器外框来补偿，不能写进撤销历史。
            available = self.px(widths["result"] - 40) + 8
            if preview:
                text_height = pane._text.content_height(available)
            else:
                pane._text.scale = self.scale
                self._scale_text(pane._text, T.FONT_LG, widths["result"] - 40, available - 8)
                pane._text.resize(available, pane._text.height())
                text_height = pane._text.document().size().height()
                for b in (pane._next, pane._no_spaces):
                    b.setToolButtonStyle(Qt.ToolButtonIconOnly if widths["result"] < 480 else Qt.ToolButtonTextBesideIcon)
                # 原生 sizeHint 里勾选区是固定像素，高倍率要给文字和勾分别留出位置。
                button = pane._no_spaces
                font = button.font()
                font.setPixelSize(T.FONT_MD)
                label = QFontMetrics(font).horizontalAdvance(button.text()) if widths["result"] >= 480 else 0
                button.setFixedWidth(self.px(T.WORKBENCH_PILL_HEIGHT + label + T.ICON_SIZE + T.SPACE_1))
            height = max(round(90 * self.scale), ceil(text_height) + 6)
        minimum = self.px(max(T.WORKBENCH_CARD_MIN_HEIGHT, min(540, round(self.height() * .58))))
        height = max(minimum, height + self.px(header["result"]) + self.foot["result"] + pad)
        sizes = {"result": (self.px(widths["result"]), height)}
        for key in lower:
            widths[key] = widths["result"]
        if "source" in order:
            w = widths["source"]
            image_width = self.px(w) - 2 * pad
            # 预留合并和拆分同时可用的空间，选区变化不推动图片。
            pages = 120 if len(d.pages) > 1 else 0
            buttons = 8 * T.WORKBENCH_PILL_HEIGHT + 24
            combo = 140 if buttons + 140 <= w - 32 else 68
            # 两种模式预留同一段工具区，避免切换时原图跟着标题移动。
            header["source"] = source_head = 90 if w < buttons + combo + pages + 144 else 52
            if table:
                tools = d._source_tools
                if not preview:
                    d._schemes.setFixedWidth(self.px(combo))
                    tools.fit(w, icons=True)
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
                h = round(size.height() * factor)
            else:
                h = 140
            sizes["source"] = self.px(w), max(minimum, h + self.px(source_head) + 2 * pad)
        if self.panel:
            w = max(420, widths["reference"], self.reference_width)
            if self.panel.cells:
                w = max(w, 88 * self.panel.output.columnCount() + 76)
            elif not preview:
                self._scale_text(self.panel.output, T.GEMINI_METRICS["bodySize"], round(w) - 40, self.px(w) - 2 * pad - 8)
            measured = self.panel.measure(w, self.scale, preview=preview)
            sizes["reference"] = self.px(w), max(measured, sizes["result"][1], self.px(self.reference_height))
        return {key: self.px(value) for key, value in header.items()}, sizes

    def _rects(self, order, below, sizes):
        start = QPoint(round(24 * self.scale), round(12 * self.scale))
        cards = _positions(order, self._lower_cards(order, below), sizes, self.gap)
        # 左侧译文向负坐标延伸，与右侧默认布局一样不挤走已有两卡。
        pair = [r for key, r in cards.items() if key != "reference"]
        left = min(r.left() for r in pair)
        spare = self.px(self.width()) - (max(r.right() for r in pair) + 1 - left) - 2 * start.x()
        start.setX(start.x() - left + max(0, spare // 2))
        start += self.offset.toPoint()
        for rect in cards.values():
            rect.translate(start)
        return cards

    def _place(self):
        # QSS 会在 polish 时清除此属性，排版后再声明底板不透明，Qt 才能复用已绘区域。
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        d = self.host
        self._slots = self._rects(self.order, self.bottom, self.sizes)
        self.heads = {}
        origin = self.offset.toPoint()
        origin.setX(min(origin.x(), min(card.left() for card in self._slots.values())))
        # 整页随画布滚动。页面覆盖完整内容，裁剪留给视口，避免移动时重绘全部可见单元格。
        d._stack.setGeometry(origin.x(), origin.y(),
                             max(card.right() for card in self._slots.values()) + 1 - origin.x(),
                             max(card.bottom() for card in self._slots.values()) + 1 - origin.y())
        for key, card in self._slots.items():
            head = self.header[key]
            foot = self.foot[key]
            rect = QRect(card.x(), card.y(), card.width(), head)
            self.heads[key] = rect
            if key == "reference":
                card = card.translated(-origin)
                self.panel.place_card(card, card.y(), card.bottom() + 1)
                right, bottom, corner = self._handles
                w, h = card.width(), card.height()
                right.setGeometry(w - 8, 12, 8, h - 24)
                bottom.setGeometry(12, h - 8, w - 24, 8)
                corner.setGeometry(w - 12, h - 12, 12, 12)
                continue
            body = card.adjusted(self.inset, head + self.inset, -self.inset, -foot)
            if key == "source":
                self._source(rect, body.translated(-origin))
            else:
                if d.mode == "text" and d.text_pane:
                    body.setWidth(d.text_pane._text.width())
                self.footer = QRect(rect.x() + self.inset, card.bottom() + 1 - foot, rect.width() - 2 * self.inset, foot)
                bar = d._mode_bar
                bar.setGeometry(rect.x() + self.px(50), rect.y() + (self.px(52) - bar.height()) // 2,
                                bar._capsule.width(), bar.height())
                self._result(rect.translated(-origin), body.translated(-origin))
        self.cards = {k: v for k, v in self._slots.items()
                      if k not in self.folded and not (k == "source" and self.hidden)}
        d._mode_bar.setVisible("result" in self.cards)
        d._source_name.setVisible("source" in self.cards)
        if len(d.pages) > 1:
            d._page_tools.setVisible("source" in self.cards)
        self._paint_cards = self.cards
        if len(self.cards) < len(self._slots):
            self._clip_cards(0.)
        else:
            d._stack.clearMask()
        if d._amount_preview:
            self._place_amount_tools()
        self._dock()
        self.update()
        d._mode_bar.raise_()
        self.overlay.raise_()

    def _source(self, rect, body):
        d = self.host
        edge = rect.right() - self.px(14)
        if d.mode == "table":
            tools = d._source_tools
            if not tools.isHidden():
                tools.move(QPoint(edge - tools.width(), rect.bottom() - self.px(9) - tools.height()) - d._stack.pos())
                if rect.height() == self.px(52):
                    edge -= tools.width() + 8
            image = d._area
        elif d.text_pane:
            image = d.text_pane.preview
            # QGraphicsView 居中按浮点场景取整，按网格画布的整像素高度对齐。
            h = round(image.sceneRect().height() * image.transform().m22())
            image.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            body.setY(body.y() + body.height() // 2 - h // 2)
            body.setHeight(h)
        else:
            image = None
        if image:
            image.setGeometry(body)
        if len(d.pages) > 1:
            tools = d._page_tools
            tools.move(edge - tools.width(), rect.y() + (self.px(52) - tools.height()) // 2)
            edge -= tools.width() + 8
        width = max(0, edge - rect.x() - self.px(52))
        name = d._source_name
        name.setGeometry(rect.x() + self.px(52), rect.y(), width, self.px(52))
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
                picker.available = self.footer.width() - d._export.width() - d._copy_button.width() - self.px(24)
                picker.refresh()
                picker.move(body.left(), body.bottom() + 1 + (self.footer.height() - picker.height()) // 2)
                picker.raise_()
        elif d.text_pane:
            p = d.text_pane
            content, tools, footer, button = p._text, p._tools, p.footer, p._translate
            status = p._status
        else:
            d._wait_label.setGeometry(body)
            return
        button.move(rect.right() + 1 - button.width() - self.px(T.WORKBENCH_PILL_PADDING), rect.y() + (self.px(52) - button.height()) // 2)
        available = rect.width() - 2 * self.inset
        if d.mode == "table":
            tools.fit(available / self.scale)
        used = min(available, tools.sizeHint().width()) if not tools.isHidden() else 0
        tools.setGeometry(rect.x() + self.inset, rect.bottom() - self.px(38), used, self.px(34))
        room = 0 if d._amount_preview else max(0, available - used - 8)
        width = min(room, status.sizeHint().width())
        if d.mode == "text" and width < status.sizeHint().width():
            width = 0
        status.setGeometry(rect.right() - width - self.inset, rect.bottom() - self.px(38), width, self.px(34))
        footer.setGeometry(self.footer.translated(-d._stack.pos()))
        content.setGeometry(body)

    def _place_amount_tools(self):
        # 金额扩列时让应用、取消留在当前可见的表头内。
        tools = self.host._review_tools
        rect = self.heads["result"]
        x = max(rect.left() + self.inset, min(self.inset, rect.right() - tools.width() - self.inset))
        tools.move(x - self.host._stack.x(), tools.y())

    def reveal_amounts(self, cells):
        self.stop()
        self.arrange()
        table = self.host._table
        origin = table.viewport().mapTo(self, QPoint())
        bounds = QRect()
        for row, column in cells:
            rect = table.visualItemRect(table.item(row, column)).translated(origin)
            if bounds.isNull():
                first = rect
            bounds |= rect
        # 预览按扩列后的实际区域定位。超宽选区从第一格开始，平移不更改快照。
        fits = bounds.width() <= self.width() - 16 and bounds.height() <= self.height() - 16
        self.reveal_rect(bounds if fits else first)

    def _locked(self):
        return self.composing or bool(self.host._amount_preview)

    def _stop_follow(self):
        self.follow.stop()
        if self.panel:
            self.link.pending = None

    def pan(self, delta):
        if self.composing or not self.isVisible():
            return
        self._cursor.stop()
        self._jump_origin = None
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
        for rect in (*self._slots.values(), *self.heads.values(), self.footer):
            rect.translate(step)
        self.scroll(step.x(), step.y())
        if self.host._amount_preview:
            self._place_amount_tools()
        self.host.update(0, 0, self.width(), self.y())
        if self.panel or self.hidden or self.folded or self._narrow_start:
            self._dock()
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

    def _jump(self):
        if self._locked():
            return
        key = self.jump.property("card")
        if key == "reference":
            before = self.offset
            if self.host.mode == "text" or not self.host.cell_editor():
                self.panel.output.setFocus()
            self.show_card(key)
            self._jump_origin = before
        elif key == "result" and self._jump_origin is not None:
            self.pan((self._jump_origin - self.offset).toPoint())
        else:
            self.show_card(key)

    def show_card(self, key):
        self.pan(self._show_delta(self.cards[key]))

    def _writing_view(self, obj):
        d = self.host
        if not obj.hasFocus():
            return False
        if d.mode == "text":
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

    def prepare_write(self, view, *, whole=False, target=None, defer=False, event=None, from_menu=False):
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
        origin = viewport.mapTo(self, QPoint())
        visible = viewport.visibleRegion().translated(origin)
        for button in (*self.toggles.values(), self.jump):
            if button.isVisible():
                visible -= button.geometry()
        if self.overlay.hud:
            visible -= self.overlay.hud_rect()
        area = target.translated(origin)
        if (area - visible).isEmpty():
            return True
        if self.composing:
            # 拒绝组词末帧的屏外替换时，仍须让原生编辑器结束预编辑。
            QApplication.sendEvent(view, QInputMethodEvent())
        self.zoom.stop()
        self._stop_follow()
        self._cursor.stop()
        if isinstance(view, _EDITORS):
            view.ensureCursorVisible()
            area = QRegion(self._edit_area(view, whole, event).translated(viewport.mapTo(self, QPoint())))
        if defer and not isinstance(view, QTableWidget):
            # 同一轮事件中的连按发生在定位画面绘制之前。
            self.queue_cursor()
        else:
            rect = area.boundingRect()
            if self.rect().contains(rect):
                self.pan(self.rect().center() - rect.center())
            else:
                self.reveal_rect(rect, smooth=defer)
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

    def reveal_cursor(self):
        if self._locked() or self._press or "result" not in self.cards or not self.isVisible():
            return
        if self._layout.isActive():
            self.arrange()
        d = self.host
        if d.mode == "table":
            if editor := d.cell_editor():
                self.reveal_rect(self._edit_area(editor, True).translated(editor.viewport().mapTo(self, QPoint())))
                return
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
        if smooth and self.folded:
            return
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
        if "result" in self.cards:
            self.show_card("result")
        if isinstance(QApplication.focusWidget(), (QTextEdit, QPlainTextEdit)):
            self.reveal_cursor()

    def _anchor(self, point):
        d = self.host
        views = []
        if "reference" in self.cards:
            views.append(self.panel.output)
        if "result" in self.cards and d.mode == "table":
            views.append(d._table)
        elif "result" in self.cards and d.text_pane:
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
        self._cursor.stop()
        if point is None:
            point = self.rect().center()
        restore = self._zoom_anchor if self.zoom.state() == QAbstractAnimation.Running else self._anchor(point)
        self._jump_origin = None
        self.scale = value
        self.host.update(0, 0, self.width(), self.y())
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

    def stop(self):
        if self.fold_motion.state() == QAbstractAnimation.Running:
            self.fold_motion.setCurrentTime(self.fold_motion.duration())
        self._frame.stop()
        self.follow.stop()
        self.zoom.stop()
        self._zoom_anchor = None
        self._cursor.stop()
        self._native_zoom = False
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
        self._jump_origin = None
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
        if "result" in self.cards:
            menu.addAction(menu_icon("open-wb"), "回到结果卡片", lambda: self.show_card("result"))
        if "source" in self.cards:
            menu.addAction(menu_icon("scan"), "回到原图卡片", lambda: self.show_card("source"))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.mapToGlobal(point))

    def _mouse(self, obj, event):
        point = self.mapFromGlobal(event.globalPosition().toPoint())
        kind = event.type()
        if (kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and not self.result_interactive
                and self.host._stack.isAncestorOf(obj) and self._slots["result"].contains(point)):
            return True
        if kind == QEvent.MouseButtonPress:
            self.follow.stop()
        if self._press:
            key, start, button = self._press
            if key == "size":
                if kind in (QEvent.MouseMove, QEvent.MouseButtonRelease):
                    delta = point - start
                    width, height, axis = self._resize_start
                    if axis != 1:
                        self.reference_width = (width + delta.x()) / self.scale
                    if axis != 0:
                        self.reference_height = (height + delta.y()) / self.scale
                    self.arrange()
                    if kind == QEvent.MouseButtonRelease:
                        self.stop()
                return True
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
        head = key if key and self.heads[key].contains(point) else None
        control = isinstance(obj, (QAbstractButton, QLineEdit, QComboBox, QTabBar))
        pan = event.button() == Qt.MiddleButton or (
            event.button() == Qt.LeftButton and (self.space_down or not key and not control))
        if self.host._amount_preview and not (kind == QEvent.MouseButtonPress and pan):
            return obj is self.host._table or self.host._table.isAncestorOf(obj)
        if kind == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            if not key and not control:
                self.reset()
                return True
            if self.host.mode == "table" and obj is self.host._table.viewport():
                table = self.host._table
                item = table.itemAt(event.position().toPoint())
                if item and item.flags() & Qt.ItemIsEditable:
                    table.setCurrentItem(item)
                    table.editItem(item)
                    return True
        if kind == QEvent.MouseButtonPress:
            if event.buttons() & ~event.button():
                return False
            if pan:
                self.stop()
                self._stop_follow()
                self._press = "pan", point, event.button()
                return True
            if key == "reference" and obj in self._handles and event.button() == Qt.LeftButton:
                self.stop()
                self._resize_start = (*self.sizes[key], self._handles.index(obj))
                self._press = "size", point, event.button()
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
        elif delta.y() and not self.host._amount_preview:
            old = self.zoom.endValue() if self.zoom.state() == QAbstractAnimation.Running else self.scale
            self._animate(old * 1.08 ** (delta.y() / 120), self.mapFromGlobal(event.globalPosition().toPoint()))

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Show and isinstance(obj, QMenu) and self.host.text_pane:
            view = self.host.text_pane._text
            if obj.parentWidget() is view.viewport():
                self._guard_text_menu(obj, view)
        if kind == QEvent.Paint and isinstance(obj, QMenu) and obj in self.host.findChildren(QMenu):
            with QPainter(obj) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                draw_popup(painter, obj.rect(), T.GEMINI[self.host._mode])
        if kind not in (*_MOUSE_EVENTS, QEvent.FocusIn, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod,
                        QEvent.Wheel, QEvent.WindowDeactivate, QEvent.UngrabMouse, QEvent.NativeGesture,
                        QEvent.FocusOut, QEvent.ShortcutOverride):
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self.host:
            return False
        if kind == QEvent.FocusIn and (self.folded or self.hidden or not self.result_interactive) and self._keys:
            self._release_hidden_focus(obj)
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
                    self.schedule()
            return False
        if kind == QEvent.FocusOut:
            self._blocked_key = None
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
            if event.key() == Qt.Key_Escape and self._press:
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
            if kind == QEvent.KeyRelease and not event.isAutoRepeat() and event.key() == self._blocked_key:
                self._blocked_key = None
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
            if not self._press:
                if kind == QEvent.Wheel:
                    if not self._native_zoom and not event.buttons():
                        self._wheel(event)
                elif event.gestureType() == Qt.ZoomNativeGesture and not self.host._amount_preview:
                    self._native_zoom = True
                    self._animate(self.scale * (1 + event.value()), self.mapFromGlobal(event.globalPosition().toPoint()))
                elif event.gestureType() == Qt.EndNativeGesture:
                    self._native_zoom = False
                elif event.gestureType() == Qt.PanNativeGesture:
                    self.pan(event.delta())
            event.accept()
            return True
        return kind in _MOUSE_EVENTS and self._mouse(obj, event)
