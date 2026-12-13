"""当前工具的二级配置：单行紧凑条，高频项平铺，开关类收进"更多"菜单。

样式选项一律画成图形（形状、端点、对齐、效果预览），文字只留在提示和下拉列表里。
"""

from PySide6.QtCore import QEvent, Qt, QPointF, QRectF, QSize, QTimer, Slot
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QWidget, QHBoxLayout, QVBoxLayout, QLabel, QSpinBox, QToolButton,
    QButtonGroup, QColorDialog, QFontComboBox, QFrame, QMenu, QSizePolicy, QWidgetAction,
)

from styles import tokens as T
from ui import menu_icon, painted_icon, round_corners, subscribe_theme, tinted_icon
from ui.motion import SelectionPill, fade_in
from .items import ArrowMarkItem, LineMarkItem, MarkStyle, SerialMarkItem, arrow_heads

_COLOR_NAMES = ("红", "黑", "白", "蓝", "绿", "黄")
# 粗细预设覆盖默认值 3，其余值用旁边的数字框或滚轮微调。
_WIDTH_PRESETS = ((3, "细"), (6, "中"), (10, "粗"))
_SWATCH = T.ICON_SIZE


def _theme():
    return T.THEMES[QApplication.instance().property("theme_mode") or "light"]


_ICON = QSize(_SWATCH, _SWATCH)
# 下拉预览要横向展开才看得出箭头头部和线型差别。
_PREVIEW = QSize(36, 16)


# 色块按钮的图标铺满整个按钮，选中环也画在图标里。
_SWATCH_BOX = QSize(T.SWATCH_SIZE, T.SWATCH_SIZE)


def _ringed(draw):
    """选中时外圈加一道描边环。QSS 的圆角边框不抗锯齿，在 125%/150% 缩放下会发毛、变成方圆。"""
    icon = painted_icon(_SWATCH_BOX, draw)

    def ring(p, r):
        draw(p, r)
        p.setPen(QPen(QColor(_theme()["ring"]), 1.5))
        p.setBrush(Qt.NoBrush)
        radius = T.SWATCH_SIZE / 2 - T.OVERLAY_SPACING
        p.drawEllipse(r.center(), radius, radius)

    return painted_icon(_SWATCH_BOX, ring, icon, QIcon.Normal, QIcon.On)


def _swatch_icon(color, current=False):
    # 色块是数据（颜色值）而非图标。圆形是预设色；方形是"当前颜色"，点开自定义取色，
    # 同 PixPin 调色板里那块最大的当前色。白色色块需要描边才能在浅色面板上看见。
    def draw(p, r):
        # 深色主题的 border 与面板几乎同色，黑色色块会消失，描边用专门的 swatch_ring。
        p.setPen(QPen(QColor(_theme()["swatch_ring"]), 1))
        p.setBrush(QColor(color))
        if current:
            p.drawRoundedRect(r.adjusted(2.5, 2.5, -2.5, -2.5), T.RADIUS_SM, T.RADIUS_SM)
        else:
            p.drawEllipse(r.center(), T.SWATCH_FACE / 2, T.SWATCH_FACE / 2)
    return _ringed(draw)


def _width_icon(width):
    def draw(p, r):
        p.setPen(QPen(QColor(_theme()["foreground"]), width, Qt.SolidLine, Qt.FlatCap))
        p.drawLine(QPointF(T.SPACE_2, r.center().y()), QPointF(r.right() - T.SPACE_2, r.center().y()))
    return _ringed(draw)


def _two_state(draw, size=_ICON):
    """未选中用弱化色、选中用前景色，和分段控件里文字的两态一致。"""
    def render():
        t = _theme()
        icon = QIcon()
        for state, key in ((QIcon.Off, "muted_foreground"), (QIcon.On, "foreground")):
            color = QColor(t[key])
            painted_icon(size, lambda p, r, c=color: draw(p, c, r), icon, QIcon.Normal, state)
        return icon
    return render


def _symbol(name):
    def render():
        theme = _theme()
        icon = tinted_icon(name, theme["muted_foreground"], icon=QIcon())
        return tinted_icon(name, theme["foreground"], icon=icon, state=QIcon.On)
    return render


def _fill_icon(mode):
    def draw(p, c, r):
        soft = QColor(c)
        soft.setAlphaF(0.45)
        p.setPen(QPen(c, 1.5) if mode != "fill" else Qt.NoPen)
        p.setBrush(soft if mode != "outline" else Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(2.5, 3.5, -2.5, -3.5), 2, 2)
    return _two_state(draw)


def _cap_icon(cap):
    def draw(p, c, r):
        p.setPen(QPen(c, 6, Qt.SolidLine, cap))
        p.drawLine(QPointF(5, r.center().y()), QPointF(r.right() - 5, r.center().y()))
    return _two_state(draw)


def _join_icon(join):
    def draw(p, c, r):
        p.setPen(QPen(c, 4, Qt.SolidLine, Qt.FlatCap, join))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline([QPointF(2.5, 13), QPointF(8, 5), QPointF(13.5, 13)])
    return _two_state(draw)


def _blur_icon():
    def draw(p, c, r):
        gradient = QRadialGradient(r.center(), 7)
        gradient.setColorAt(0, c)
        edge = QColor(c)
        edge.setAlpha(0)
        gradient.setColorAt(1, edge)
        p.setPen(Qt.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(r.center(), 7, 7)
    return _two_state(draw)


def _letter_path(r):
    font = QFont()
    font.setPixelSize(13)
    font.setBold(True)
    path = QPainterPath()
    path.addText(0, 0, font, "A")
    box = path.boundingRect()
    return path.translated(r.center() - box.center())


def _text_background_icon():
    def draw(p, c, r):
        # 字母从色块里镂空，明暗主题下都不用另配字色。
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 3, 3)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.drawPath(_letter_path(r))
    return _two_state(draw)


def _text_outline_icon():
    def draw(p, c, r):
        p.setPen(QPen(c, 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(_letter_path(r))
    return _two_state(draw)


def _number_icon(number):
    def draw(p, c, r):
        p.setPen(QPen(c, 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(r.center(), 6.5, 6.5)
        font = QFont()
        font.setPixelSize(9)
        font.setBold(True)
        p.setFont(font)
        p.drawText(r, Qt.AlignCenter, str(number))
    return _two_state(draw)


# ---- 数字框前的图形标签（参考 PixPin：用图形说明数字调的是什么，提示里再给文字） ----

def _radius_glyph(p, c, r):
    # 虚线方框，右上角一段实线圆角：调的就是这个角。
    dashed = QPen(c, 1.25)
    dashed.setDashPattern([1.6, 1.6])
    p.setPen(dashed)
    p.setBrush(Qt.NoBrush)
    p.drawPolyline([QPointF(13.5, 10), QPointF(13.5, 13.5), QPointF(2.5, 13.5),
                    QPointF(2.5, 2.5), QPointF(6, 2.5)])
    corner = QPainterPath(QPointF(6, 2.5))
    corner.lineTo(8, 2.5)
    corner.arcTo(QRectF(2.5, 2.5, 11, 11), 90, -90)
    corner.lineTo(13.5, 10)
    p.setPen(QPen(c, 1.6, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(corner)


def _arrow_head_glyph(p, c, r):
    # 和默认的线形箭头同形，箭头张得比线宽大得多：强调调的是头部。
    p.setPen(QPen(c, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(1.5, 8), QPointF(14, 8))
    p.drawPolyline([QPointF(8.5, 2.5), QPointF(14, 8), QPointF(8.5, 13.5)])


def _size_glyph(p, c, r):
    # 底边对齐的一小一大两个圆，分开画，叠在一起会像放大镜。
    p.setPen(QPen(c, 1.25))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(3, 11.5), 2, 2)
    p.drawEllipse(QPointF(10.5, 9), 4.5, 4.5)


def _strength_glyph(p, c, r):
    # 一细一粗两块棋盘格：强度就是马赛克格子的大小。
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    for x, y, cell in ((1, 10, 2), (7, 1, 4)):
        p.drawRect(QRectF(x, y, cell, cell))
        p.drawRect(QRectF(x + cell, y + cell, cell, cell))
    p.setPen(QPen(c, 1))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(1.5, 10.5, 3, 3))
    p.drawRect(QRectF(7.5, 1.5, 7, 7))


def _opacity_glyph(p, c, r):
    # 圆里从实到虚的渐变。
    gradient = QLinearGradient(QPointF(2, 8), QPointF(14, 8))
    gradient.setColorAt(0, c)
    clear = QColor(c)
    clear.setAlpha(0)
    gradient.setColorAt(1, clear)
    p.setPen(QPen(c, 1.25))
    p.setBrush(gradient)
    p.drawEllipse(r.center(), 6, 6)


def _font_size_glyph(p, c, r):
    # 小 T 加大 T，同 PixPin 的字号标签。
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    for left, top, width, height, stem in ((1, 7, 6, 7, 1.5), (6, 2, 9, 12, 2)):
        p.drawRect(QRectF(left, top, width, stem))
        p.drawRect(QRectF(left + (width - stem) / 2, top, stem, height))


def _endpoint_icon(start, head):
    color = QColor(_theme()["foreground"])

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

    return painted_icon(_ICON, draw)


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

    def __init__(self, draw, tip):
        super().__init__()
        self._draw = draw
        self.setFixedSize(_ICON + QSize(4, 0))
        self.setToolTip(tip)

    def paintEvent(self, _event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.translate(2, (self.height() - _SWATCH) / 2)
            self._draw(p, QColor(_theme()["foreground"]), QRectF(0, 0, _SWATCH, _SWATCH))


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
        self._tool_id = ""
        canvas.optionsChanged.connect(self.sync_tool)
        self.setVisible(False)
        subscribe_theme(self._refresh_icons, initial=False)

    def _bind_icon(self, button, render):
        self._icons.append((button, render))
        button.setIcon(render())

    @Slot(str)
    def _refresh_icons(self, _mode):
        # 不重放数值与字体绑定，保留尚未提交的输入及焦点。
        for button, render in self._icons:
            button.setIcon(render())

    def sync_tool(self, tool_id):
        if tool_id != self._tool_id:
            self.set_tool(tool_id)
        else:
            self._sync(tool_id)

    def fit_width(self, available):
        # 背景、描边会动态增加色块。每次按当前控件重新量宽，不重建正在输入的控件。
        frame = self.layout()
        frame.setDirection(QHBoxLayout.LeftToRight)
        self._controls.setDirection(QHBoxLayout.LeftToRight)
        if self._palette.count():
            first = self._leading if self._leading.count() else self._layout
            separator = first.itemAt(0).widget()
            separator.show()
            if frame.sizeHint().width() > available:
                separator.hide()
                frame.setDirection(QHBoxLayout.TopToBottom)
        if frame.sizeHint().width() > available:
            self._controls.setDirection(QHBoxLayout.TopToBottom)

    def set_tool(self, tool_id):
        for layout in (self._palette, self._leading, self._layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
        self._bindings.clear()
        self._icons.clear()
        self._tool_id = tool_id
        self.setVisible(bool(tool_id))
        if not tool_id:
            return
        more = []
        split = 0
        if tool_id not in ("mosaic", "eraser"):
            self._colors("color")
        if tool_id in ("rect", "ellipse", "arrow", "line", "polyline", "pencil", "highlight"):
            self._separator()
            self._width()
            split = self._layout.count()
        if tool_id in ("rect", "ellipse"):
            self._separator()
            if self._canvas.tool_id == tool_id:
                self._geo_shape(tool_id)
            self._segment("fill_mode", [("描边", "outline", _fill_icon("outline")),
                                        ("填充", "fill", _fill_icon("fill")),
                                        ("描边加填充", "both", _fill_icon("both"))])
        if tool_id == "rect":
            self._spin("round_radius", 0, 64, "圆角", _radius_glyph)
        elif tool_id == "arrow":
            self._separator()
            self._picker("arrow_type", "箭头样式（曲线箭头可拖圆点调弧度，双击箭头可加注释）", [
                ("线形箭头", "line"),
                ("线形双向", "line_both"), ("实心箭头", "solid"), ("实心双向", "solid_both"),
                ("尺寸箭头", "dimension"), ("曲线箭头", "curve")], _arrow_preview)
            self._spin("arrow_size", 6, 60, "箭头大小", _arrow_head_glyph)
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
            self._spin("font_size", 6, 96, "字号", _font_size_glyph)
            for key, tip, icon_name in (("text_bold", "加粗", "bold"), ("text_italic", "斜体", "italic"),
                                        ("text_underline", "下划线", "underline")):
                self._flag(key, tip, _symbol(icon_name))
            split = self._layout.count()
            self._segment("text_alignment", [("左对齐", "left", _symbol("text-align-start")),
                                             ("居中", "center", _symbol("text-align-center")),
                                             ("右对齐", "right", _symbol("text-align-end"))])
            self._toggle("text_background", "文字背景", _text_background_icon(), "background_color")
            self._toggle("text_outline", "文字描边", _text_outline_icon(), "outline_color")
        elif tool_id == "serial":
            self._separator()
            self._picker("serial_type", "序号样式", [("圆形数字", "circle"), ("描边圆形", "circle_outline"),
                                                ("方形数字", "square"), ("圆形字母", "letter")], _serial_preview)
            self._spin("serial_size", 12, 96, "序号大小", _size_glyph)
            self._segment("serial_start", [("从 0 开始编号", 0, _number_icon(0)),
                                           ("从 1 开始编号", 1, _number_icon(1))])
            self._serial_adjust()
            more += [("serial_auto_renumber", "删除后重新编号"), ("serial_global", "跨截图连续编号")]
        elif tool_id == "mosaic":
            self._segment("mosaic_shape", [("画笔涂抹", "brush", _symbol("brush")),
                                           ("矩形框选", "rect", _symbol("square-dashed"))])
            self._separator()
            split = self._layout.count()
            self._segment("mosaic_mode", [("像素化", "pixel", _symbol("checkerboard")),
                                          ("模糊", "blur", _blur_icon())])
            self._spin("mosaic_strength", 2, 40, "马赛克强度", _strength_glyph)
            size = self._spin("mosaic_size", 8, 120, "画笔大小", _size_glyph)
            glyph = self._layout.itemAt(self._layout.count() - 2).widget()
            # 画笔大小只对画笔有用，框选时收起来。
            self._bind("mosaic_shape", glyph,
                       lambda value: (size.setVisible(value == "brush"), glyph.setVisible(value == "brush")))
        elif tool_id == "highlight":
            self._spin("opacity", 5, 100, "不透明度", _opacity_glyph).setSuffix("%")
        elif tool_id == "eraser":
            self._spin("eraser_size", 4, 120, "橡皮擦大小", _size_glyph)
            self._label("划过即可整条擦除标注，不影响原图")
        more.append(("wheel_enabled", "滚轮调节大小"))
        self._layout.addStretch()
        self._more(more)
        for _ in range(split):
            self._leading.addItem(self._layout.takeAt(0))
        self._sync(tool_id)
        self.adjustSize()
        fade_in(self)
        # 选项点击结束后把下一条工具命令还给画布；数值输入仍保留到提交为止。
        for button in self.findChildren(QToolButton):
            if button.menu() is None and button.objectName() != "PickerItem":
                button.clicked.connect(self._canvas.restore_focus)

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

    def _colors(self, key):
        row = self._row()
        self._palette.addWidget(row, 0, Qt.AlignLeft)
        current = self._color_button(key, row)
        current.setToolTip("当前颜色，点击自定义")
        group = QButtonGroup(row)
        buttons = {}
        for name, color in zip(_COLOR_NAMES, T.ANNOTATION_COLORS):
            button = self._swatch_button(row, name)
            self._bind_icon(button, lambda c=color: _swatch_icon(c))
            button.clicked.connect(lambda _=False, c=color: self._pick_preset(key, c))
            group.addButton(button)
            buttons[color] = button

        def refresh(value):
            # 自定义色不在预设里时，预设都不选中，只看左侧当前色。
            group.setExclusive(False)
            for color, button in buttons.items():
                button.setChecked(color == value.name())
            group.setExclusive(True)

        self._bind(key, row, refresh)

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
        self._icons.append((button, lambda: _swatch_icon(getattr(self._canvas.style, key), current=True)))
        self._bind(key, button, lambda value: button.setIcon(_swatch_icon(value, current=True)))
        return button

    def _width(self):
        row = self._row()
        self._layout.addWidget(row)
        group = QButtonGroup(row)
        presets = {}
        for value, name in _WIDTH_PRESETS:
            button = QToolButton()
            button.setObjectName("Swatch")
            button.setCheckable(True)
            button.setToolTip(f"{name}（{value}）")
            button.setIconSize(_SWATCH_BOX)
            self._bind_icon(button, lambda v=value: _width_icon(v))
            button.clicked.connect(lambda _=False, v=value: self._canvas.update_style("width", v))
            group.addButton(button)
            presets[value] = button
            row.layout().addWidget(button)
        self._spin("width", 1, 30, "粗细")

        def refresh(value):
            # 非预设值时三个预设都不选中，数字框显示真实值。
            group.setExclusive(False)
            for preset, button in presets.items():
                button.setChecked(preset == value)
            group.setExclusive(True)

        self._bind("width", row, refresh)

    def _spin(self, key, low, high, tip, glyph=None):
        if glyph:
            self._layout.addWidget(_Glyph(glyph, tip))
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

    def _segment_frame(self):
        frame = QFrame()
        frame.setObjectName("SegmentGroup")
        row = QHBoxLayout(frame)
        row.setContentsMargins(1, 1, 1, 1)
        row.setSpacing(T.OVERLAY_SPACING)
        self._layout.addWidget(frame)
        return frame, QButtonGroup(frame), SelectionPill(frame)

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
            button = self._segment_button(frame, group, pill, f"{tip} (Shift+1 循环切换)", _symbol(icon_name))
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
            color = QColor(_theme()[role])
            return painted_icon(_PREVIEW, lambda p, r: preview(p, color, r, value))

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
        font = QFontComboBox()
        font.lineEdit().setFrame(False)
        font.setMaximumWidth(120)
        font.setToolTip("字体")
        font.currentFontChanged.connect(lambda value: self._canvas.update_style("font_family", value.family()))
        font.activated.connect(self._canvas.restore_focus)
        self._layout.addWidget(font)

        def refresh(value):
            font.setCurrentFont(QFont(value, self._canvas.style.font_size))
            font.lineEdit().setCursorPosition(0)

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

    def _pick_preset(self, key, name):
        # 透明度是 Ctrl+滚轮单独调的，换预设色时保留它。
        color = QColor(name)
        color.setAlpha(getattr(self._canvas.style, key).alpha())
        self._canvas.update_style(key, color)

    def _choose_color(self, key):
        # 静态 getColor 不置顶：Windows 上它会落在置顶的截图窗口后面，模态又锁住截图，看起来像打不开。
        dialog = QColorDialog(getattr(self._canvas.style, key), self._canvas.window())
        dialog.setWindowTitle("选择颜色")
        dialog.setOption(QColorDialog.ShowAlphaChannel)
        dialog.setWindowFlag(Qt.WindowStaysOnTopHint)
        accepted = dialog.exec() == QColorDialog.Accepted
        color = dialog.currentColor()
        dialog.deleteLater()
        if accepted:
            self._canvas.update_style(key, color)

    def _sync(self, tool_id):
        if tool_id != self._tool_id:
            return
        style = self._canvas.style
        for key, widget, refresh in self._bindings:
            widget.setEnabled(self._canvas.style_key_enabled(key))
            widget.blockSignals(True)
            refresh(getattr(style, key))
            widget.blockSignals(False)
