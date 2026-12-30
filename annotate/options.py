"""当前工具的二级配置：单行紧凑条，高频项平铺，开关类收进"更多"菜单。

动作使用统一图标，色块、线型和端点直接预览画布效果。
"""

from functools import cache

from PySide6.QtCore import QEvent, Qt, QPointF, QRectF, QSize, QTimer, Slot
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QWidget, QHBoxLayout, QVBoxLayout, QLabel, QSpinBox, QToolButton,
    QButtonGroup, QColorDialog, QFrame, QMenu, QSizePolicy, QWidgetAction,
)

from styles import tokens as T
from ui import AppDropdown, menu_icon, paint_svg, painted_icon, round_corners, subscribe_theme, tinted_icon
from ui.motion import SelectionPill
from .items import ArrowMarkItem, LineMarkItem, MarkStyle, SerialMarkItem, arrow_heads

_COLOR_NAMES = ("红", "黑", "白", "蓝", "绿", "黄")
_SWATCH = T.ICON_SIZE


def _theme_mode():
    return QApplication.instance().property("theme_mode") or "light"


def _theme():
    return T.THEMES[_theme_mode()]


_preview_cache: dict = {}


@cache
def _font_families():
    return tuple(name for name in QFontDatabase.families() if not QFontDatabase.isPrivateFamily(name))


_ICON = QSize(_SWATCH, _SWATCH)
# 下拉预览要横向展开才看得出箭头头部和线型差别。
_PREVIEW = QSize(36, 16)


# 色块按钮的图标铺满整个按钮，选中环也画在图标里。
_SWATCH_BOX = QSize(T.SWATCH_SIZE, T.SWATCH_SIZE)


def _ringed(draw, ring_color=None):
    """选中时外圈加一道描边环。QSS 的圆角边框不抗锯齿，在 125%/150% 缩放下会发毛、变成方圆。"""
    color = QColor(_theme()["ring"]) if ring_color is None else ring_color
    icon = painted_icon(_SWATCH_BOX, draw)

    def ring(p, r):
        draw(p, r)
        p.setPen(QPen(color, 1.5))
        p.setBrush(Qt.NoBrush)
        radius = T.SWATCH_SIZE / 2 - T.OVERLAY_SPACING
        p.drawEllipse(r.center(), radius, radius)

    return painted_icon(_SWATCH_BOX, ring, icon, QIcon.Normal, QIcon.On)


def _swatch_icon(color, current=False):
    # 色块是数据（颜色值）而非图标。圆形是预设色；方形是"当前颜色"，点开自定义取色，
    # 同 PixPin 调色板里那块最大的当前色。白色色块需要描边才能在浅色面板上看见。
    c = QColor(color)
    mode = _theme_mode()
    key = ("swatch", c.rgba(), current, mode)
    cached = _preview_cache.get(key)
    if cached is not None:
        return cached
    theme = T.THEMES[mode]
    swatch_ring = QColor(theme["swatch_ring"])
    ring_color = QColor(theme["ring"])

    def draw(p, r):
        # 深色主题的 border 与面板几乎同色，黑色色块会消失，描边用专门的 swatch_ring。
        p.setPen(QPen(swatch_ring, 1))
        p.setBrush(c)
        if current:
            p.drawRoundedRect(r.adjusted(2.5, 2.5, -2.5, -2.5), T.RADIUS_SM, T.RADIUS_SM)
        else:
            p.drawEllipse(r.center(), T.SWATCH_FACE / 2, T.SWATCH_FACE / 2)

    icon = _ringed(draw, ring_color)
    if len(_preview_cache) > 256:
        _preview_cache.clear()
    _preview_cache[key] = icon
    return icon


def _two_state(cache_key, draw, size=_ICON):
    """未选中用弱化色、选中用前景色，和分段控件里文字的两态一致。"""
    def render():
        mode = _theme_mode()
        key = ("two_state", cache_key, mode)
        cached = _preview_cache.get(key)
        if cached is not None:
            return cached
        t = T.THEMES[mode]
        icon = QIcon()
        for state, role in ((QIcon.Off, "muted_foreground"), (QIcon.On, "foreground")):
            color = QColor(t[role])
            painted_icon(size, lambda p, r, c=color: draw(p, c, r), icon, QIcon.Normal, state)
        _preview_cache[key] = icon
        return icon
    return render


def _symbol(name):
    def render():
        mode = _theme_mode()
        key = ("symbol", name, mode)
        cached = _preview_cache.get(key)
        if cached is not None:
            return cached
        theme = T.THEMES[mode]
        icon = tinted_icon(name, theme["muted_foreground"], icon=QIcon())
        icon = tinted_icon(name, theme["foreground"], icon=icon, state=QIcon.On)
        _preview_cache[key] = icon
        return icon
    return render


def _cap_icon(cap):
    def draw(p, c, r):
        p.setPen(QPen(c, 6, Qt.SolidLine, cap))
        p.drawLine(QPointF(5, r.center().y()), QPointF(r.right() - 5, r.center().y()))
    return _two_state(("cap", cap), draw)


def _join_icon(join):
    def draw(p, c, r):
        p.setPen(QPen(c, 4, Qt.SolidLine, Qt.FlatCap, join))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline([QPointF(2.5, 13), QPointF(8, 5), QPointF(13.5, 13)])
    return _two_state(("join", join), draw)


def _endpoint_icon(start, head):
    mode = _theme_mode()
    key = ("endpoint", start, head, mode)
    cached = _preview_cache.get(key)
    if cached is not None:
        return cached
    color = QColor(T.THEMES[mode]["foreground"])

    def draw(p, r):
        # 画布箭头会按线长限制头部，缩到菜单尺寸后开口消失。这里单独放大端点，杆线止于开口前。
        p.translate(r.center())
        if start:
            p.scale(-1, 1)
        unit = r.width() / 8
        span = 3 * unit
        p.setPen(QPen(color, unit, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        shaft = {"none": span, "open": -1.5 * unit, "filled": 0}
        p.drawLine(QPointF(-span, 0), QPointF(shaft[head], 0))
        if head == "none":
            return
        path = QPainterPath()
        path.moveTo(-unit, -span)
        path.lineTo(span, 0)
        path.lineTo(-unit, span)
        if head == "filled":
            path.closeSubpath()
            p.setBrush(color)
        p.drawPath(path)

    icon = painted_icon(_ICON, draw)
    _preview_cache[key] = icon
    return icon


def _arrow_preview(p, color, r, arrow_type):
    style = MarkStyle()
    style.color, style.width, style.arrow_size, style.arrow_type = color, 2, 7, arrow_type
    style.arrow_start, style.arrow_end = arrow_heads(arrow_type)
    item = ArrowMarkItem(style)
    item.set_line(QPointF(r.left() + 3, r.center().y()), QPointF(r.right() - 3, r.center().y()))
    item.paint(p, None, None)


def _line_preview(p, color, r, line_style):
    style = MarkStyle()
    style.color, style.width, style.line_style = color, 2, line_style
    item = LineMarkItem(style)
    item.set_line(QPointF(r.left() + 3, r.center().y()), QPointF(r.right() - 3, r.center().y()))
    item.paint(p, None, None)


def _serial_preview(p, _color, r, serial_type):
    # 序号预览用真实的标注红：白字画在前景色上，深色主题里会看不见。
    style = MarkStyle()
    style.serial_type, style.serial_size = serial_type, 15
    p.translate(r.center())
    SerialMarkItem(style, 1).paint(p, None, None)


class _Glyph(QWidget):
    """图形标签：每次按屏幕的实际缩放直接矢量绘制，不像 QLabel 位图那样在高缩放下发虚。"""

    def __init__(self, name, tip):
        super().__init__()
        self._name = name
        self.setFixedSize(_ICON + QSize(4, 0))
        self.setToolTip(tip)

    def paintEvent(self, _event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.translate(2, (self.height() - _SWATCH) / 2)
            paint_svg(p, self._name, _theme()["foreground"], QRectF(0, 0, _SWATCH, _SWATCH))


class _PickerPanel(QWidget):
    """预览按钮保留样式下拉的方向键与确认键操作。"""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Up, Qt.Key_Down):
                buttons = self.findChildren(QToolButton)
                step = -1 if key == Qt.Key_Up else 1
                buttons[(buttons.index(watched) + step) % len(buttons)].setFocus(Qt.TabFocusReason)
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                watched.click()
                return True
        return super().eventFilter(watched, event)


class ToolOptions(QWidget):
    def __init__(self, canvas, parent=None):
        super().__init__(parent)
        self.setObjectName("ToolOptions")
        self._canvas = canvas
        frame = QHBoxLayout(self)
        frame.setContentsMargins(T.SPACE_2, T.OVERLAY_PAD, T.SPACE_2, T.OVERLAY_PAD)
        frame.setSpacing(T.SPACE_1)
        self._palette = QHBoxLayout()
        self._controls = QHBoxLayout()
        self._leading = QHBoxLayout()
        self._layout = QHBoxLayout()
        frame.addLayout(self._palette)
        frame.addLayout(self._controls)
        self._controls.addLayout(self._leading)
        self._controls.addLayout(self._layout)
        self._bindings = []
        self._icons = []
        self._palette_icons = []
        self._tool_id = ""
        self._init_palette()
        canvas.optionsChanged.connect(self.sync_tool)
        canvas.textColorChanged.connect(self._sync_color)
        self.setVisible(False)
        subscribe_theme(self._refresh_icons, initial=False)

    def _bind_icon(self, button, render):
        self._icons.append((button, render))
        button.setIcon(render())

    @Slot(str)
    def _refresh_icons(self, _mode):
        # 不重放数值与字体绑定，保留尚未提交的输入及焦点；换肤会重置 QSS 最小宽度，同步恢复色块尺寸。
        for button, render in (*self._palette_icons, *self._icons):
            button.setIcon(render())
        self._fix_palette_size()

    def sync_tool(self, tool_id):
        if tool_id != self._tool_id:
            self.set_tool(tool_id)
        else:
            self._sync(tool_id)

    def fit_width(self, available):
        # 背景、描边会动态增加色块。每次按当前控件重新量宽，不重建正在输入的控件。
        # 窄屏折行后允许字体按钮缩短，弹出列表仍独立按完整字体名测宽。
        self.setMaximumWidth(available)
        frame = self.layout()
        frame.setDirection(QHBoxLayout.LeftToRight)
        self._controls.setDirection(QHBoxLayout.LeftToRight)
        # 子布局恢复横排后必须清掉外层缓存，否则重复测量时会在折行与单行之间跳动。
        frame.invalidate()
        frame.activate()
        if not self._palette_row.isHidden():
            first = self._leading if self._leading.count() else self._layout
            separator = first.itemAt(0).widget()
            separator.show()
            if frame.sizeHint().width() > available:
                separator.hide()
                frame.setDirection(QHBoxLayout.TopToBottom)
        if frame.sizeHint().width() > available:
            self._controls.setDirection(QHBoxLayout.TopToBottom)

    def set_tool(self, tool_id):
        # 在已显示的布局里添加控件，Qt 会延迟到下一轮才显示；整行重建后一起显示才能立即量准。
        self.hide()
        for layout in (self._leading, self._layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().hide()
                    item.widget().deleteLater()
        self._bindings.clear()
        self._icons.clear()
        self._tool_id = tool_id
        if not tool_id:
            self._palette_row.hide()
            return
        if tool_id in ("smart", "same", "spotlight"):
            self._palette_row.hide()
            if tool_id != "spotlight":
                self._redaction_mode()
                self._separator()
            self.notice = self._label({
                "smart": "智能脱敏 · 点击遮罩可单独取消",
                "same": "框选一处文字，打码全部匹配项 · 点击遮罩可取消",
                "spotlight": "框选高亮区域 · 可连续框选多处",
            }[tool_id])
            self.notice.setMinimumHeight(T.GEMINI_METRICS["control"])
            self._sync(tool_id)
            self.show()
            return
        more = []
        split = 0
        if tool_id not in ("mosaic", "eraser"):
            self._palette_row.show()
            if self._palette_current.minimumWidth() != T.GEMINI_METRICS["control"]:
                self._fix_palette_size()
            self._bind("color", self._palette_row, self._refresh_palette)
        else:
            self._palette_row.hide()
        if tool_id in ("rect", "ellipse", "arrow", "line", "polyline", "pencil", "highlight", "magnifier"):
            self._separator()
            self._spin("width", 1, 30, "粗细", "mouse")
            split = self._layout.count()
        if tool_id in ("rect", "ellipse"):
            self._separator()
            if self._canvas.tool_id == tool_id:
                self._geo_shape(tool_id)
            self._fill()
        if tool_id == "rect":
            self._label("圆角")
            self._spin("round_radius", 0, 64, "圆角")
        elif tool_id == "arrow":
            self._separator()
            self._picker("arrow_type", "箭头样式 · 拖圆点调弧度，双击加注释", [
                ("线形箭头", "line"),
                ("线形双向", "line_both"), ("实心箭头", "solid"), ("实心双向", "solid_both"),
                ("尺寸箭头", "dimension"), ("曲线箭头", "curve")], _arrow_preview)
            self._spin("arrow_size", 6, 60, "箭头大小", "arrow-right")
            # 切换箭头类型会自动配好两端，单独改端点属于低频操作。
            heads = [("无", "none"), ("线形", "open"), ("实心", "filled")]
            more += [("arrow_start", "起点样式", heads), ("arrow_end", "终点样式", heads)]
        elif tool_id == "polyline":
            self._separator()
            self._segment("polyline_cap", [("圆头端点", "round", _cap_icon(Qt.RoundCap)),
                                           ("方头端点", "square", _cap_icon(Qt.SquareCap))])
            self._segment("polyline_join", [("圆角拐角", "round", _join_icon(Qt.RoundJoin)),
                                            ("尖角拐角", "miter", _join_icon(Qt.MiterJoin))])
        elif tool_id == "line":
            self._separator()
            self._picker("line_style", "线型", [("实线", "solid"), ("虚线", "dash"), ("点线", "dot"),
                                              ("双线", "double"), ("波浪线", "wavy")], _line_preview)
        elif tool_id == "text":
            self._separator()
            self._font()
            self._spin("font_size", 6, 96, "字号", "type")
            for key, tip, icon_name in (("text_bold", "加粗", "bold"), ("text_italic", "斜体", "italic"),
                                        ("text_underline", "下划线", "underline")):
                self._flag(key, tip, _symbol(icon_name))
            split = self._layout.count()
            self._segment("text_alignment", [("左对齐", "left", _symbol("text-align-start")),
                                             ("居中", "center", _symbol("text-align-center")),
                                             ("右对齐", "right", _symbol("text-align-end"))])
            self._toggle("text_background", "文字背景", _symbol("paint-bucket"), "background_color")
            self._toggle("text_outline", "文字描边", _symbol("square-dashed"), "outline_color")
        elif tool_id == "serial":
            self._separator()
            self._picker("serial_type", "序号样式", [("圆形数字", "circle"), ("描边圆形", "circle_outline"),
                                                ("方形数字", "square"), ("圆形字母", "letter")], _serial_preview)
            self._spin("serial_size", 12, 96, "序号大小", "maximize")
            self._serial_start()
            self._serial_adjust()
            more += [("serial_auto_renumber", "删除后重新编号"), ("serial_global", "跨截图连续编号")]
        elif tool_id == "mosaic":
            self._segment("mosaic_shape", [("画笔涂抹", "brush", _symbol("brush")),
                                           ("矩形框选", "rect", _symbol("square-dashed"))])
            self._separator()
            split = self._layout.count()
            self._redaction_mode()
            start = self._layout.count()
            self._spin("mosaic_strength", 2, 40, "马赛克强度", "sliders")
            self._mosaic_controls = [self._layout.itemAt(i).widget() for i in range(start, self._layout.count())]
            size = self._spin("mosaic_size", 8, 120, "画笔大小", "maximize")
            glyph = self._layout.itemAt(self._layout.count() - 2).widget()
            # 画笔大小只对画笔有用，框选时收起来。
            self._bind("mosaic_shape", glyph,
                       lambda value: (size.setVisible(value == "brush"), glyph.setVisible(value == "brush")))
        elif tool_id == "highlight":
            self._spin("opacity", 5, 100, "不透明度", "opacity").setSuffix("%")
        elif tool_id == "eraser":
            self._spin("eraser_size", 4, 120, "橡皮擦大小", "maximize")
            self._label("整笔擦除")
        more.append(("wheel_enabled", "滚轮调节大小"))
        self._layout.addStretch()
        self._more(more)
        for _ in range(split):
            self._leading.addItem(self._layout.takeAt(0))
        self._sync(tool_id)
        # 选项点击结束后把下一条工具命令还给画布；数值输入仍保留到提交为止。
        for button in self.findChildren(QToolButton):
            if button.parent() is self._palette_row:
                continue
            if button.objectName() in ("Segment", "MoreOptions", "Swatch"):
                button.ensurePolished()
                button.setFixedHeight(T.GEMINI_METRICS["control"])
                if button.toolButtonStyle() == Qt.ToolButtonIconOnly:
                    button.setFixedWidth(T.GEMINI_METRICS["control"])
            if button.menu() is None and button.objectName() != "PickerItem":
                button.clicked.connect(self._canvas.restore_focus)
        self.show()

    # ---- 控件构造 ----

    def _bind(self, key, widget, refresh):
        self._bindings.append((key, widget, refresh))

    def _label(self, text):
        label = QLabel(text)
        self._layout.addWidget(label)
        return label

    def _separator(self):
        sep = QFrame()
        sep.setObjectName("OptionSeparator")
        sep.setFixedHeight(T.TOOL_SEPARATOR_HEIGHT)
        self._layout.addWidget(sep)

    def _row(self):
        row = QWidget()
        row.setObjectName("OptionRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.OVERLAY_SPACING)
        return row

    def _init_palette(self):
        # 调色盘跨工具常驻，切换工具只改显隐和选中态，避免反复销毁重建 7 个色块。
        row = self._row()
        self._palette.addWidget(row, 0, Qt.AlignLeft)
        current = self._color_button("color", row)
        current.setToolTip("当前颜色，点击自定义")
        group = QButtonGroup(row)
        buttons = {}
        for name, color in zip(_COLOR_NAMES, T.ANNOTATION_COLORS):
            button = self._swatch_button(row, name)
            render = lambda c=color: _swatch_icon(c)
            self._palette_icons.append((button, render))
            button.setIcon(render())
            button.clicked.connect(lambda _=False, c=color: self._pick_preset("color", c))
            group.addButton(button)
            buttons[color] = button
        for button in (current, *buttons.values()):
            button.clicked.connect(self._canvas.restore_focus)
        self._palette_row = row
        self._palette_current = current
        self._palette_group = group
        self._palette_buttons = buttons
        self._fix_palette_size()
        row.hide()

    def _fix_palette_size(self):
        # 挂入 FloatPanel 或切换主题时 Qt 会按 QSS 重算 Swatch 最小宽度，统一固定到控件尺寸。
        size = T.GEMINI_METRICS["control"]
        for button in (self._palette_current, *self._palette_buttons.values()):
            button.ensurePolished()
            button.setFixedSize(size, size)

    def _refresh_palette(self, _):
        value, mixed = self._canvas.foreground()
        self._palette_current.setIcon(_swatch_icon(value, current=True))
        self._palette_group.setExclusive(False)
        for color, button in self._palette_buttons.items():
            button.setChecked(not mixed and color == value.name())
        self._palette_group.setExclusive(True)

    def _swatch_button(self, row, tip):
        button = QToolButton()
        button.setObjectName("Swatch")
        button.setCheckable(True)
        button.setToolTip(tip)
        button.setIconSize(_SWATCH_BOX)
        row.layout().addWidget(button)
        return button

    def _color_button(self, key, row=None):
        button = QToolButton()
        button.setObjectName("Swatch")
        button.setToolTip("选择颜色")
        button.setIconSize(_SWATCH_BOX)
        button.clicked.connect(lambda: self._choose_color(key))
        (row.layout() if row is not None else self._layout).addWidget(button)
        render = lambda: _swatch_icon(self._color(key), current=True)
        (self._palette_icons if row is not None else self._icons).append((button, render))
        if row is None:
            self._bind(key, button, lambda value: button.setIcon(_swatch_icon(value, current=True)))
        return button

    def _fill(self):
        button = QToolButton()
        button.setObjectName("Segment")
        button.setCheckable(True)
        button.setIconSize(_ICON)
        modes = {"outline": ("描边", "fill"), "fill": ("填充", "both"), "both": ("描边加填充", "outline")}

        def refresh(value):
            name, following = modes[value]
            button.setChecked(value != "outline")
            button.setToolTip(f"{name} · 点击切换为{modes[following][0]}")
            button.setAccessibleName(name)
            button.setIcon(render())

        def render():
            return _symbol("square" if self._canvas.style.fill_mode == "both" else "paint-bucket")()

        button.clicked.connect(lambda: self._canvas.update_style("fill_mode", modes[self._canvas.style.fill_mode][1]))
        self._icons.append((button, render))
        self._bind("fill_mode", button, refresh)
        self._layout.addWidget(button)

    def _serial_start(self):
        button = QToolButton()
        button.setObjectName("Segment")
        button.setAccessibleName("起始编号")
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        button.setIconSize(_ICON)
        button.setFixedWidth(T.GEMINI_METRICS["buttonMin"])
        self._bind_icon(button, _symbol("list-ordered"))

        def refresh(value):
            button.setText(f"从 {value}")
            button.setToolTip(f"点击从 {1 - value} 开始编号")

        button.clicked.connect(lambda: self._canvas.update_style("serial_start", 1 - self._canvas.style.serial_start))
        self._bind("serial_start", button, refresh)
        self._layout.addWidget(button)

    def _spin(self, key, low, high, tip, glyph=None):
        if glyph:
            self._layout.addWidget(_Glyph(glyph, f"滚轮调节{tip}" if key == "width" else tip))
        spin = QSpinBox()
        spin.setToolTip(tip)
        spin.setRange(low, high)
        spin.setButtonSymbols(QSpinBox.NoButtons)
        spin.setAlignment(Qt.AlignCenter)
        spin.valueChanged.connect(lambda value: self._canvas.update_style(key, value))
        # 失焦也会发 editingFinished；仅回车提交时仍持焦，切换控件时不抢走新焦点。
        spin.editingFinished.connect(lambda: self._canvas.restore_focus() if spin.hasFocus() else None)
        self._layout.addWidget(spin)
        self._bind(key, spin, spin.setValue)
        return spin

    def _redaction_mode(self):
        frame, group, pill = self._segment_frame()
        self._mode_buttons = {}
        for mode, tip, icon_name in (
            ("blur", "模糊", "blur"),
            ("pixel", "像素马赛克", "mosaic-pixel"),
            ("solid", "纯色遮盖（不可还原）", "mosaic-solid"),
        ):
            button = self._segment_button(frame, group, pill, tip, _symbol(icon_name))
            button.setAccessibleName(tip)
            button.setFixedSize(T.GEMINI_METRICS["control"], T.GEMINI_METRICS["control"])
            button.clicked.connect(lambda _=False, value=mode: self._canvas.set_mosaic_mode(value))
            if self._tool_id != "mosaic":
                button.clicked.connect(self._canvas.restore_focus)
            self._mode_buttons[mode] = button

    def _segment_frame(self, *, slide=True):
        frame = QFrame()
        frame.setObjectName("SegmentGroup")
        row = QHBoxLayout(frame)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(T.OVERLAY_SPACING)
        self._layout.addWidget(frame)
        return frame, QButtonGroup(frame), SelectionPill(frame) if slide else None

    def _segment_button(self, frame, group, pill, tip, icon):
        button = QToolButton()
        button.setObjectName("Segment")
        button.setProperty("pill", True)
        button.setToolTip(tip)
        self._bind_icon(button, icon)
        button.setIconSize(_ICON)
        button.setCheckable(True)
        button.toggled.connect(lambda on: on and pill.track(button))
        group.addButton(button)
        frame.layout().addWidget(button)
        return button

    def _segment(self, key, values):
        """values: (提示, 取值, 图标)。选中底块在各段之间滑动。"""
        frame, group, pill = self._segment_frame()
        buttons = {}
        for tip, value, icon in values:
            button = self._segment_button(frame, group, pill, tip, icon)
            button.clicked.connect(lambda _=False, v=value: self._canvas.update_style(key, v))
            buttons[value] = button
        self._bind(key, frame, lambda value: buttons[value].setChecked(True))

    def _geo_shape(self, tool_id):
        # 同 PixPin：矩形和椭圆是同一个几何工具，形状在这里切换；只在画新图形时出现，选中已有图形时不改它的形状。
        frame, group, pill = self._segment_frame()
        for tip, shape, icon_name in (("矩形", "rect", "square"), ("椭圆", "ellipse", "circle")):
            button = self._segment_button(frame, group, pill, f"{tip} (1 循环切换)", _symbol(icon_name))
            button.setChecked(shape == tool_id)
            button.clicked.connect(lambda _=False, s=shape: self._canvas.set_tool_by_id(s))

    def _picker(self, key, tip, values, preview):
        """样式下拉：按钮和列表都画真实图元的效果预览，比“线形双向”这类名称直观。"""
        button = QToolButton()
        button.setObjectName("OptionPicker")
        button.setToolTip(tip)
        button.setIconSize(_PREVIEW)
        button.setPopupMode(QToolButton.InstantPopup)
        menu = round_corners(QMenu(button))
        panel = _PickerPanel()
        panel.setObjectName("PickerPanel")
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(T.OVERLAY_SPACING)
        group = QButtonGroup(panel)
        items = {}

        def render(value, role):
            mode = _theme_mode()
            cache_key = ("picker", preview.__name__, value, role, mode)
            cached = _preview_cache.get(cache_key)
            if cached is not None:
                return cached
            color = QColor(T.THEMES[mode][role])
            icon = painted_icon(_PREVIEW, lambda p, r, c=color, v=value: preview(p, c, r, v))
            _preview_cache[cache_key] = icon
            return icon

        for label, value in values:
            item = QToolButton()
            item.setObjectName("PickerItem")
            item.setCheckable(True)
            item.setFocusPolicy(Qt.StrongFocus)
            item.installEventFilter(panel)
            item.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            item.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            item.setText(label)
            item.setIconSize(_PREVIEW)
            self._bind_icon(item, lambda v=value: render(v, "popover_foreground"))
            item.clicked.connect(lambda _=False, v=value: (menu.close(), self._canvas.update_style(key, v)))
            group.addButton(item)
            column.addWidget(item)
            items[value] = item
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        menu.aboutToShow.connect(lambda: group.checkedButton().setFocus(Qt.PopupFocusReason))
        menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self._canvas, self._canvas.restore_focus))
        button.setMenu(menu)
        self._layout.addWidget(button)
        self._icons.append((button, lambda: render(getattr(self._canvas.style, key), "foreground")))

        def refresh(value):
            items[value].setChecked(True)
            button.setIcon(render(value, "foreground"))

        self._bind(key, button, refresh)

    def _font(self):
        font = AppDropdown()
        font.setAccessibleName("字体")
        font.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        font.setMinimumWidth(T.GEMINI_METRICS["comboMin"])
        font.setMaximumWidth(200)
        families = _font_families()
        font.set_items((name, name) for name in families)
        font.value_changed.connect(lambda name: self._canvas.update_style("font_family", name))
        # 确认原字体也要交还快捷键，等 Qt 完成弹窗收起后再激活画布。
        font.popup_closed.connect(self._canvas.restore_focus, Qt.QueuedConnection)
        self._layout.addWidget(font)

        def refresh(value):
            # 便携配置可能来自另一台电脑，保留原字体名，不能在打开选项时改写标注。
            if value not in font.values:
                font.set_items(((name, name) for name in [value, *families]), current=value)
            font.set_current_value(value)
            font.setToolTip(f"字体：{value}")

        self._bind("font_family", font, refresh)

    def _flag(self, key, tip, icon):
        button = QToolButton()
        button.setObjectName("Segment")
        button.setToolTip(tip)
        self._bind_icon(button, icon)
        button.setIconSize(_ICON)
        button.setCheckable(True)
        button.toggled.connect(lambda value: self._canvas.update_style(key, value))
        self._layout.addWidget(button)
        self._bind(key, button, button.setChecked)
        return button

    def _toggle(self, key, tip, icon, color_key):
        button = QToolButton()
        button.setObjectName("Segment")
        button.setToolTip(tip)
        self._bind_icon(button, icon)
        button.setIconSize(_ICON)
        button.setCheckable(True)
        button.toggled.connect(lambda value: self._canvas.update_style(key, value))
        self._layout.addWidget(button)
        # 颜色块只在开关打开时出现：关着时一块白色色块看起来像个空复选框。
        swatch = self._color_button(color_key)

        def refresh(value):
            button.setChecked(value)
            swatch.setVisible(value)

        self._bind(key, button, refresh)

    def _serial_adjust(self):
        for icon_name, delta in (("minus", -1), ("plus", 1)):
            button = QToolButton()
            button.setObjectName("Segment")
            self._bind_icon(button, lambda name=icon_name: tinted_icon(name, _theme()["foreground"], _SWATCH))
            button.setIconSize(_ICON)
            button.setToolTip(f"选中的序号{'减' if delta < 0 else '加'} 1")
            button.clicked.connect(lambda _=False, d=delta: self._canvas.adjust_serial(d))
            self._bind("serial_type", button, lambda _, b=button: b.setVisible(self._canvas.selection_count > 0))
            self._layout.addWidget(button)

    def _more(self, entries):
        if not entries:
            return
        button = QToolButton()
        button.setToolTip("更多选项")
        self._bind_icon(button, lambda: tinted_icon("settings", _theme()["foreground"], T.ICON_SIZE))
        button.setIconSize(_ICON)
        button.setPopupMode(QToolButton.InstantPopup)
        button.setObjectName("MoreOptions")
        menu = round_corners(QMenu(button))
        menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self._canvas, self._canvas.restore_focus))
        menu.setObjectName("ActionChecks")
        symbols = {"arrow_start": "chevron-left", "arrow_end": "chevron-right",
                   "serial_auto_renumber": "list-ordered", "serial_global": "circle-number",
                   "wheel_enabled": "mouse"}
        for key, title, *choices in entries:
            icon = symbols[key]
            if choices:
                submenu = menu.addMenu(title)
                self._bind_icon(submenu.menuAction(), lambda name=icon: menu_icon(name))
                self._menu_choice(submenu, key, choices[0])
                continue
            action = menu.addAction(title)
            self._bind_icon(action, lambda name=icon: menu_icon(name))
            action.setCheckable(True)
            action.toggled.connect(lambda value, k=key: self._canvas.update_style(k, value))
            self._bind(key, action, action.setChecked)
        button.setMenu(menu)
        self._layout.addWidget(button)

    def _menu_choice(self, menu, key, values):
        menu.setObjectName("ActionChecks")
        actions = {}
        for label, value in values:
            action = menu.addAction(label)
            self._bind_icon(action, lambda v=value: _endpoint_icon(key == "arrow_start", v))
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, v=value: self._canvas.update_style(key, v))
            actions[value] = action

        def refresh(value):
            for option, action in actions.items():
                action.setChecked(option == value)

        self._bind(key, menu, refresh)

    def _color(self, key):
        return self._canvas.foreground()[0] if key == "color" else getattr(self._canvas.style, key)

    def _sync_color(self):
        for key, _, refresh in self._bindings:
            if key == "color":
                refresh(self._canvas.style.color)

    def _pick_preset(self, key, name):
        # 透明度是 Ctrl+滚轮单独调的，换预设色时保留它。
        color = QColor(name)
        color.setAlpha(self._color(key).alpha())
        self._canvas.update_style(key, color)

    def _choose_color(self, key):
        item = self._canvas.editing_text
        if item is not None:
            cursor = item.textCursor()
        # 静态 getColor 不置顶：Windows 上它会落在置顶的截图窗口后面，模态又锁住截图，看起来像打不开。
        dialog = QColorDialog(self._canvas.window())
        dialog.setWindowTitle("选择颜色")
        # 未开启透明度时设置初值，Qt 会把 alpha 重置成不透明。
        dialog.setOption(QColorDialog.ShowAlphaChannel)
        dialog.setCurrentColor(self._color(key))
        dialog.setWindowFlag(Qt.WindowStaysOnTopHint)
        accepted = dialog.exec() == QColorDialog.Accepted
        color = dialog.currentColor()
        dialog.deleteLater()
        if item is not self._canvas.editing_text:
            return
        if item is not None:
            item.setTextCursor(cursor)
        if accepted:
            self._canvas.update_style(key, color)

    def _sync(self, tool_id):
        if tool_id != self._tool_id:
            return
        if tool_id in ("mosaic", "smart", "same"):
            mode = self._canvas.styles["mosaic"].mosaic_mode
            self._mode_buttons[mode].setChecked(True)
            if tool_id == "mosaic":
                solid = mode == "solid"
                for control in self._mosaic_controls:
                    control.setVisible(not solid)
        style = self._canvas.style
        for key, widget, refresh in self._bindings:
            widget.setEnabled(self._canvas.style_key_enabled(key))
            widget.blockSignals(True)
            refresh(getattr(style, key))
            widget.blockSignals(False)
