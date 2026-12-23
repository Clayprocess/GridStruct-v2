# 每个图元保留自己的样式，默认绘制值与选中编辑互不污染。

import math
from copy import copy
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsTextItem
from PySide6.QtGui import (
    QBrush, QFont, QColor, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen, QPixmap, QPolygonF, QTextCharFormat,
    QTextBlockFormat, QTextCursor,
)
from PySide6.QtCore import Qt, QPoint, QRect, QRectF, QPointF, Signal

from styles import tokens as T


class MarkStyle:
    """共享样式（画布持有，工具引用，图元创建时快照）。"""

    def __init__(self):
        self.color = QColor(T.ANNOTATION_COLORS[0])
        self.width = 3
        self.font_size = 16
        self.fill_mode = "outline"
        self.round_radius = 0
        self.arrow_type = "line"
        self.arrow_size = 16
        self.arrow_start = "none"
        self.arrow_end = "open"
        self.polyline_cap = "round"
        self.polyline_join = "round"
        self.text_alignment = "left"
        self.line_style = "solid"
        self.font_family = "Microsoft YaHei UI"
        self.text_background = False
        self.text_outline = False
        self.text_bold = False
        self.text_italic = False
        self.text_underline = False
        self.background_color = QColor(T.LIGHT["background"])
        self.outline_color = QColor(T.LIGHT["background"])
        self.serial_size = 32
        self.serial_type = "circle"
        self.serial_start = 1
        self.serial_global = False
        self.serial_auto_renumber = True
        self.mosaic_shape = "brush"
        self.mosaic_mode = "blur"
        self.mosaic_strength = 10
        self.mosaic_size = 32
        self.opacity = 32
        self.eraser_size = 24
        self.wheel_enabled = True


def arrow_heads(arrow_type):
    """箭头类型对应的（起点, 终点）样式：线形和尺寸箭头用开放头，双向和尺寸箭头两端都有。"""
    head = "open" if arrow_type.startswith("line") or arrow_type == "dimension" else "filled"
    return (head if arrow_type.endswith("_both") or arrow_type == "dimension" else "none"), head


class _MarkItemBase(QGraphicsItem):
    style_keys = ("color", "width")

    def __init__(self, style: MarkStyle):
        super().__init__()
        self.style = copy(style)
        self._color = QColor(style.color)
        self._width = style.width
        self.setFlags(QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable)

    def set_style(self, style):
        self.prepareGeometryChange()
        self.style = copy(style)
        self._color = QColor(style.color)
        self._width = style.width
        self.update()

    def _pad(self):
        return self._width + 2

    def _stroke_shape(self, path, width=None):
        stroker = QPainterPathStroker()
        stroker.setWidth(max(8, self._width if width is None else width))
        return stroker.createStroke(path)


class RectMarkItem(_MarkItemBase):
    tool_id = "rect"
    style_keys = (*_MarkItemBase.style_keys, "fill_mode", "round_radius")

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self._rect = QRectF()
        self._fill_mode = style.fill_mode
        self._radius = style.round_radius

    def set_style(self, style):
        super().set_style(style)
        self._fill_mode = style.fill_mode
        self._radius = style.round_radius

    def set_rect(self, r: QRectF):
        self.prepareGeometryChange()
        self._rect = r

    def boundingRect(self):
        p = self._pad()
        return self._rect.adjusted(-p, -p, p, p)

    def paint(self, p: QPainter, _opt, _w):
        p.setPen(QPen(self._color, self._width) if self._fill_mode != "fill" else Qt.NoPen)
        p.setBrush(self._color if self._fill_mode != "outline" else Qt.NoBrush)
        p.drawRoundedRect(self._rect, self._radius, self._radius)

    def shape(self):
        path = QPainterPath()
        path.addRoundedRect(self._rect, self._radius, self._radius)
        return path if self._fill_mode != "outline" else self._stroke_shape(path)


class EllipseMarkItem(RectMarkItem):
    tool_id = "ellipse"
    style_keys = (*_MarkItemBase.style_keys, "fill_mode")

    def shape(self):
        path = QPainterPath()
        path.addEllipse(self._rect)
        return path if self._fill_mode != "outline" else self._stroke_shape(path)

    def paint(self, p: QPainter, _opt, _w):
        p.setPen(QPen(self._color, self._width) if self._fill_mode != "fill" else Qt.NoPen)
        p.setBrush(self._color if self._fill_mode != "outline" else Qt.NoBrush)
        p.drawEllipse(self._rect)


class LineMarkItem(_MarkItemBase):
    tool_id = "line"
    style_keys = (*_MarkItemBase.style_keys, "line_style")

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self._p1 = QPointF()
        self._p2 = QPointF()
        self._line_style = style.line_style

    def set_style(self, style):
        super().set_style(style)
        self._line_style = style.line_style

    def set_line(self, p1: QPointF, p2: QPointF):
        self.prepareGeometryChange()
        self._p1, self._p2 = p1, p2

    def boundingRect(self):
        p = self._pad() * 3
        return QRectF(self._p1, self._p2).normalized().adjusted(-p, -p, p, p)

    def shape(self):
        path = QPainterPath(self._p1)
        path.lineTo(self._p2)
        return self._stroke_shape(path, self._width * 3)

    def paint(self, p: QPainter, _opt, _w):
        pen = QPen(self._color, self._width, Qt.SolidLine, Qt.RoundCap)
        if self._line_style in ("dash", "dot"):
            pen.setStyle(Qt.DashLine if self._line_style == "dash" else Qt.DotLine)
        p.setPen(pen)
        delta = self._p2 - self._p1
        length = math.hypot(delta.x(), delta.y())
        if not length:
            return
        normal = QPointF(-delta.y() / length, delta.x() / length)
        if self._line_style == "double":
            offset = normal * self._width
            p.drawLine(self._p1 + offset, self._p2 + offset)
            p.drawLine(self._p1 - offset, self._p2 - offset)
        elif self._line_style == "wavy":
            path = QPainterPath(self._p1)
            steps = max(2, int(length))
            for i in range(1, steps + 1):
                t = i / steps
                path.lineTo(self._p1 + delta * t + normal * (math.sin(t * length / 5) * self._width))
            p.drawPath(path)
        else:
            p.drawLine(self._p1, self._p2)


class PolylineMarkItem(_MarkItemBase):
    tool_id = "polyline"
    style_keys = (*_MarkItemBase.style_keys, "polyline_cap", "polyline_join")

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self.points: list[QPointF] = []
        self._preview: QPointF | None = None
        self._cap = Qt.RoundCap if style.polyline_cap == "round" else Qt.SquareCap
        self._join = Qt.RoundJoin if style.polyline_join == "round" else Qt.MiterJoin

    def set_style(self, style):
        super().set_style(style)
        self._cap = Qt.RoundCap if style.polyline_cap == "round" else Qt.SquareCap
        self._join = Qt.RoundJoin if style.polyline_join == "round" else Qt.MiterJoin

    def add_point(self, point: QPointF):
        self.prepareGeometryChange()
        self.points.append(QPointF(point))
        self._preview = None

    def set_preview(self, point: QPointF | None):
        self.prepareGeometryChange()
        self._preview = QPointF(point) if point is not None else None

    def remove_last_point(self):
        self.prepareGeometryChange()
        self.points.pop()

    def boundingRect(self):
        points = self.points + ([self._preview] if self._preview is not None else [])
        if not points:
            return QRectF()
        path = QPainterPath(points[0])
        for point in points[1:]:
            path.lineTo(point)
        # 尖角的外延取自同一支 stroker，避免固定 padding 截断锐角。
        return self._stroke_shape(path).boundingRect().united(path.boundingRect()).adjusted(-2, -2, 2, 2)

    def _stroke_shape(self, path, width=None):
        stroker = QPainterPathStroker()
        stroker.setWidth(max(8, self._width if width is None else width))
        stroker.setCapStyle(self._cap)
        stroker.setJoinStyle(self._join)
        stroker.setMiterLimit(2)
        return stroker.createStroke(path)

    def paint(self, p: QPainter, _opt, _w):
        points = self.points + ([self._preview] if self._preview is not None else [])
        if len(points) < 2:
            return
        p.setPen(QPen(self._color, self._width, Qt.SolidLine,
                      self._cap, self._join))
        p.drawPolyline(QPolygonF(points))

    def shape(self):
        path = QPainterPath()
        if self.points:
            path.moveTo(self.points[0])
            for point in self.points[1:]:
                path.lineTo(point)
        return self._stroke_shape(path)


class PencilMarkItem(_MarkItemBase):
    tool_id = "pencil"

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self._path = QPainterPath()

    def move_to(self, point: QPointF):
        self.prepareGeometryChange()
        self._path.moveTo(point)

    def line_to(self, point: QPointF):
        self.prepareGeometryChange()
        self._path.lineTo(point)

    def set_straight(self, start: QPointF, end: QPointF):
        self.prepareGeometryChange()
        self._path = QPainterPath(start)
        self._path.lineTo(end)

    def boundingRect(self):
        p = self._pad()
        return self._path.boundingRect().adjusted(-p, -p, p, p)

    def paint(self, p: QPainter, _opt, _w):
        p.setPen(QPen(self._color, self._width, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(self._path)

    def shape(self):
        return self._stroke_shape(self._path)


class HighlightMarkItem(_MarkItemBase):
    tool_id = "highlight"
    style_keys = (*_MarkItemBase.style_keys, "opacity")

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self._path = QPainterPath()
        self._highlight_width = max(14, self._width * 4)
        self._opacity = style.opacity

    def set_style(self, style):
        super().set_style(style)
        self._highlight_width = max(14, style.width * 4)
        self._opacity = style.opacity

    def move_to(self, point: QPointF):
        self.prepareGeometryChange()
        self._path.moveTo(point)

    def line_to(self, point: QPointF):
        self.prepareGeometryChange()
        self._path.lineTo(point)

    def boundingRect(self):
        p = self._highlight_width + 2
        return self._path.boundingRect().adjusted(-p, -p, p, p)

    def paint(self, p: QPainter, _opt, _w):
        color = QColor(self._color)
        color.setAlphaF(self._color.alphaF() * self._opacity / 100)
        p.setPen(QPen(color, self._highlight_width, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(self._path)

    def shape(self):
        return self._stroke_shape(self._path, self._highlight_width)


def _mosaic(source: QPixmap, mode, strength) -> QPixmap:
    """像素化或模糊一块截图（物理像素）。"""
    w, h = source.width(), source.height()
    if mode == "blur":
        import numpy as np
        image = source.toImage().convertToFormat(QImage.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(h, image.bytesPerLine())[:, :w * 4].reshape(h, w, 4)
        padded = np.pad(pixels.astype(np.float64), ((strength, strength), (strength, strength), (0, 0)), mode="edge")
        integral = np.pad(padded, ((1, 0), (1, 0), (0, 0))).cumsum(0).cumsum(1)
        size = strength * 2 + 1
        blurred = ((integral[size:, size:] - integral[:-size, size:] - integral[size:, :-size] + integral[:-size, :-size]) / (size * size)).astype(np.uint8)
        return QPixmap.fromImage(QImage(blurred.data, w, h, w * 4, QImage.Format_RGBA8888).copy())
    small = source.scaled(max(1, w // strength), max(1, h // strength), Qt.IgnoreAspectRatio, Qt.FastTransformation)
    return small.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation)


# 画笔马赛克按 256 物理像素分块、用到哪块算哪块：整张 4K 截图模糊一次要一两秒，按下画笔时会卡住。
_TILE = 256
_tiles: dict = {}


def _mosaic_tile(source: QPixmap, mode, strength, col, row) -> QPixmap:
    key = (source.cacheKey(), mode, strength, col, row)
    if key not in _tiles:
        bounds = QRect(0, 0, source.width(), source.height())
        tile = QRect(col * _TILE, row * _TILE, _TILE, _TILE).intersected(bounds)
        if mode == "blur":
            # 多取一圈原图参与模糊，块与块之间才接得上。
            area = tile.adjusted(-strength, -strength, strength, strength).intersected(bounds)
        else:
            # 格子按整图对齐，相邻块的马赛克格才连成一片。
            left, top = tile.left() // strength * strength, tile.top() // strength * strength
            right = -(-(tile.right() + 1) // strength) * strength - 1
            bottom = -(-(tile.bottom() + 1) // strength) * strength - 1
            area = QRect(QPoint(left, top), QPoint(right, bottom))
        region = source.copy(area.intersected(bounds))
        region.setDevicePixelRatio(1)
        if region.size() != area.size():
            # 边缘半格补满后再缩放，采样位置才不会随最后一块的尺寸偏移。
            image = region.toImage()
            w, h = image.width(), image.height()
            extra_w, extra_h = area.width() - w, area.height() - h
            padded = QImage(area.size(), image.format())
            with QPainter(padded) as painter:
                painter.drawImage(QPoint(), image)
                painter.drawImage(QRect(w, 0, extra_w, h), image, QRect(w - 1, 0, 1, h))
                painter.drawImage(QRect(0, h, w, extra_h), image, QRect(0, h - 1, w, 1))
                painter.drawImage(QRect(w, h, extra_w, extra_h), image, QRect(w - 1, h - 1, 1, 1))
            region = QPixmap.fromImage(padded)
        if len(_tiles) > 512:
            del _tiles[next(iter(_tiles))]
        _tiles[key] = _mosaic(region, mode, strength).copy(tile.translated(-area.topLeft()))
    return _tiles[key]


class MosaicMarkItem(QGraphicsItem):
    """矩形马赛克处理选区那一块；画笔马赛克只露出涂抹轨迹下的部分。"""

    tool_id = "mosaic"
    style_keys = ("mosaic_strength", "mosaic_size")

    def __init__(self, style, source):
        super().__init__()
        self.style = copy(style)
        self._source = source
        self._rect = QRectF()
        self._path = None
        self._stroke = None
        self.setFlags(QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable)

    def start_brush(self, pos):
        self._path = QPainterPath(pos)
        # 起点补一小段，单击也能点出一个圆形马赛克。
        self._path.lineTo(pos + QPointF(0.01, 0))

    def extend_brush(self, pos):
        self.prepareGeometryChange()
        self._path.lineTo(pos)
        self._stroke = None
        self.update()

    def set_style(self, style):
        self.prepareGeometryChange()
        self.style = copy(style)
        self._stroke = None
        self.update()

    def set_rect(self, rect):
        self.prepareGeometryChange()
        self._rect = rect

    def boundingRect(self):
        if self._path is None:
            return self._rect
        r = self.style.mosaic_size / 2
        return self._path.boundingRect().adjusted(-r, -r, r, r)

    def shape(self):
        if self._path is None:
            return super().shape()
        # 鼠标移动只追加点，绘制和命中共用一次描边。非零环绕填充保留来回重叠的涂抹区域。
        if self._stroke is None:
            stroker = QPainterPathStroker()
            stroker.setWidth(self.style.mosaic_size)
            stroker.setCapStyle(Qt.RoundCap)
            stroker.setJoinStyle(Qt.RoundJoin)
            self._stroke = stroker.createStroke(self._path)
            self._stroke.setFillRule(Qt.WindingFill)
        return self._stroke

    def pixel_rect(self, area):
        # 两端分别取整。QRectF.toRect() 会取整宽高，起点落在半像素时可能多出一行。
        dpr = self._source.devicePixelRatio()
        start = (area.topLeft() * dpr).toPoint()
        end = (area.bottomRight() * dpr).toPoint()
        return QRect(start, end - QPoint(1, 1))

    def paint(self, p, _opt, _w):
        # 移动和缩放只改变遮罩。把采样坐标还原到原图，不能把旧位置的像素搬到新位置。
        dpr = self._source.devicePixelRatio()
        area = self.sceneBoundingRect().intersected(QRectF(QPointF(), self._source.deviceIndependentSize()))
        if area.isEmpty():
            return
        if self._path is not None and self.style.mosaic_mode != "solid":
            p.setClipPath(self.shape(), Qt.IntersectClip)
        p.setTransform(self.sceneTransform().inverted()[0], True)
        # 底图贴到最近的设备像素。外框或滚动产生的小数偏移不能参与原图边界取整。
        device = p.deviceTransform()
        if device.m11() == device.m22() == dpr:
            x, y = device.dx(), device.dy()
            p.translate((math.floor(x + 0.5) - x) / dpr, (math.floor(y + 0.5) - y) / dpr)
        if self.style.mosaic_mode == "solid":
            # 先对齐底图原点，再栅格化画笔或向外取整矩形，避免半像素边缘在导出时漏出。
            p.setRenderHint(QPainter.Antialiasing, False)
            color = QColor(T.REDACTION_COLOR)
            if self._path is not None:
                p.fillPath(self.mapToScene(self.shape()), color)
            else:
                p.scale(1 / dpr, 1 / dpr)
                p.fillRect(QRectF(area.topLeft() * dpr, area.size() * dpr).toAlignedRect(), color)
            return
        p.scale(1 / dpr, 1 / dpr)
        if self._path is None:
            p.setClipRect(self.pixel_rect(area), Qt.IntersectClip)
        first_col, first_row = int(area.left() * dpr) // _TILE, int(area.top() * dpr) // _TILE
        last_col, last_row = (math.ceil(area.right() * dpr) - 1) // _TILE, (math.ceil(area.bottom() * dpr) - 1) // _TILE
        for row in range(first_row, last_row + 1):
            for col in range(first_col, last_col + 1):
                tile = _mosaic_tile(self._source, self.style.mosaic_mode, self.style.mosaic_strength, col, row)
                p.drawPixmap(QPoint(col * _TILE, row * _TILE), tile)


class SerialMarkItem(_MarkItemBase):
    tool_id = "serial"
    style_keys = ("color", "serial_size", "serial_type")

    def __init__(self, style: MarkStyle, index: int):
        super().__init__(style)
        self.index = index
        self._font_size = style.font_size
        self._radius = style.serial_size / 2
        self._type = style.serial_type

    def set_style(self, style):
        super().set_style(style)
        self._font_size = style.font_size
        self._radius = style.serial_size / 2
        self._type = style.serial_type

    def set_index(self, index: int):
        self.index = index
        self.update()

    def boundingRect(self):
        r = self._radius
        return QRectF(-r, -r, r * 2, r * 2)

    def _label(self):
        if self._type != "letter" or self.index < 1:
            return str(self.index)
        # 字母没有 0 和负数，微调到 1 以下时退回数字；超过 Z 按 AA、AB 续排。
        label, n = "", self.index
        while n:
            n, rest = divmod(n - 1, 26)
            label = chr(ord("A") + rest) + label
        return label

    def paint(self, p: QPainter, _opt, _w):
        rect = self.boundingRect()
        light = QColor(T.LIGHT["background"])
        text_color = light
        if self._type == "circle_outline":
            # 描边宽度随大小变化，内部填白底保证数字在任意截图背景上可读。
            border = max(2.0, self._radius / 6)
            p.setPen(QPen(self._color, border))
            p.setBrush(QBrush(light))
            p.drawEllipse(rect.adjusted(border / 2, border / 2, -border / 2, -border / 2))
            text_color = self._color
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(self._color))
            if self._type == "square":
                p.drawRoundedRect(rect, self._radius / 4, self._radius / 4)
            else:
                p.drawEllipse(rect)
        font = QFont()
        font.setPixelSize(max(8, int(self._radius * 1.1)))
        p.setFont(font)
        p.setPen(text_color)
        p.drawText(rect, Qt.AlignCenter, self._label())


class ArrowMarkItem(_MarkItemBase):
    tool_id = "arrow"
    style_keys = (*_MarkItemBase.style_keys, "arrow_type", "arrow_size", "arrow_start", "arrow_end")

    def __init__(self, style: MarkStyle):
        super().__init__(style)
        self._p1 = QPointF()
        self._p2 = QPointF()
        self._arrow_type = style.arrow_type
        self._head = style.arrow_size
        self._start_head = style.arrow_start
        self._end_head = style.arrow_end
        self._control = None
        self.comment_item = QGraphicsTextItem(self)
        self.comment_item.setFont(QFont(style.font_family, style.font_size))
        self.comment_item.setDefaultTextColor(self._color)
        self.comment_item.setTextInteractionFlags(Qt.NoTextInteraction)
        self.comment_item.document().contentsChanged.connect(self._position_comment)
        self.comment_item.hide()

    def set_style(self, style):
        super().set_style(style)
        self._arrow_type = style.arrow_type
        self._head = style.arrow_size
        self._start_head = style.arrow_start
        self._end_head = style.arrow_end
        if style.arrow_type == "curve":
            if self._control is None:
                delta = self._p2 - self._p1
                self._control = (self._p1 + self._p2) / 2 + QPointF(-delta.y(), delta.x()) / 4
        else:
            self._control = None
        self.comment_item.setDefaultTextColor(self._color)
        self._position_comment()

    def set_line(self, p1: QPointF, p2: QPointF):
        self.prepareGeometryChange()
        self._p1, self._p2 = QPointF(p1), QPointF(p2)
        if self._arrow_type == "curve":
            delta = p2 - p1
            self._control = (p1 + p2) / 2 + QPointF(-delta.y(), delta.x()) / 4
        self._position_comment()

    @property
    def control_point(self):
        return QPointF(self._control) if self._control is not None else None

    def set_control_point(self, point):
        self.prepareGeometryChange()
        self._control = QPointF(point) if point is not None else None
        self._position_comment()
        self.update()

    def set_comment(self, text):
        self.comment_item.setPlainText(text)
        self.comment_item.setVisible(bool(text))
        self.comment_item.setTextInteractionFlags(Qt.NoTextInteraction)
        self._position_comment()

    def _path(self):
        path = QPainterPath(self._p1)
        if self._control is not None:
            path.quadTo(self._control, self._p2)
        else:
            path.lineTo(self._p2)
        return path

    def _position_comment(self):
        center = self._path().pointAtPercent(0.5)
        rect = self.comment_item.boundingRect()
        self.comment_item.setPos(center + QPointF(-rect.width() / 2, -rect.height() - 4))

    def boundingRect(self):
        rect = self._path().boundingRect()
        if self._control is not None:
            rect = rect.united(QRectF(self._control.x() - 6, self._control.y() - 6, 12, 12))
        pad = self._pad() + self._head
        return rect.adjusted(-pad, -pad, pad, pad)

    def shape(self):
        path = self._stroke_shape(self._path(), max(self._head, self._width))
        if self.isSelected() and self._control is not None:
            path.addEllipse(self._control, 7, 7)
        return path

    def paint(self, painter: QPainter, _opt, _w):
        if self._p1 == self._p2:
            return
        solid = self._arrow_type.startswith("solid")
        if solid:
            delta = self._p2 - self._p1
            length = math.hypot(delta.x(), delta.y())
            direction = delta / length
            normal = QPointF(-direction.y(), direction.x())
            head = min(self._head, length / 3)
            start_filled = self._start_head == "filled"
            end_filled = self._end_head == "filled"
            start = self._p1 + direction * head if start_filled else self._p1
            end = self._p2 - direction * head if end_filled else self._p2
            half = self._width / 2
            points = [start - normal * half, end - normal * half]
            if end_filled:
                points += [end - normal * head / 2, self._p2, end + normal * head / 2]
            points += [end + normal * half, start + normal * half]
            if start_filled:
                points += [start + normal * head / 2, self._p1, start - normal * head / 2]
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._color)
            painter.drawPolygon(QPolygonF(points))
        else:
            painter.setPen(QPen(self._color, self._width, Qt.SolidLine, Qt.RoundCap))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(self._path())
        painter.setPen(QPen(self._color, self._width, Qt.SolidLine, Qt.RoundCap))
        start_other = self._control if self._control is not None else self._p2
        end_other = self._control if self._control is not None else self._p1
        if start_other == self._p1:
            start_other = self._p2
        if end_other == self._p2:
            end_other = self._p1
        for tip, other, style in ((self._p1, start_other, self._start_head),
                                  (self._p2, end_other, self._end_head)):
            if style == "none":
                continue
            if solid and style == "filled":
                continue
            delta = tip - other
            length = math.hypot(delta.x(), delta.y())
            if not length:
                continue
            direction = delta / length
            normal = QPointF(-direction.y(), direction.x())
            head = min(self._head, length / 3)
            left = tip - direction * head + normal * head / 2
            right = tip - direction * head - normal * head / 2
            if style == "open":
                painter.setBrush(Qt.NoBrush)
                painter.drawPolyline(QPolygonF([left, tip, right]))
            else:
                painter.setBrush(self._color)
                painter.drawPolygon(QPolygonF([tip, left, right]))
            if self._arrow_type == "dimension":
                painter.drawLine(tip - normal * head, tip + normal * head)
        if self.isSelected() and self._control is not None:
            # 控制点只在选中时显示，导出清除选中态后不会落入图片。
            mode = QApplication.instance().property("theme_mode") or "light"
            painter.setBrush(QColor(T.THEMES[mode]["background"]))
            painter.setPen(QPen(self._color, 1))
            painter.drawEllipse(self._control, 5, 5)


def _text_font(style):
    # 加粗、斜体、下划线作用于整段文字，和字号、字体一样是这条标注的样式，可整体撤销。
    font = QFont(style.font_family)
    font.setPointSize(style.font_size)
    font.setBold(style.text_bold)
    font.setItalic(style.text_italic)
    font.setUnderline(style.text_underline)
    return font


class TextMarkItem(QGraphicsTextItem):
    selectionChanged = Signal()
    tool_id = "text"
    style_keys = ("color", "font_size", "font_family", "text_bold", "text_italic", "text_underline",
                  "text_alignment", "text_background", "background_color", "text_outline", "outline_color")

    def __init__(self, style: MarkStyle):
        super().__init__()
        self.style = copy(style)
        self.setFont(_text_font(style))
        self.setDefaultTextColor(QColor(style.color))
        option = self.document().defaultTextOption()
        option.setAlignment({"left": Qt.AlignLeft, "center": Qt.AlignHCenter,
                             "right": Qt.AlignRight}[style.text_alignment])
        self.document().setDefaultTextOption(option)
        # Qt 的默认块格式覆盖 QTextOption，须设置首块让后续换行继承。
        block = QTextBlockFormat()
        block.setAlignment(option.alignment())
        cursor = self.textCursor()
        cursor.setBlockFormat(block)
        self.setTextCursor(cursor)
        self._background = QColor(style.background_color) if style.text_background else None
        self.document().setDocumentMargin(5)
        if style.text_outline:
            fmt = QTextCharFormat()
            fmt.setTextOutline(QPen(style.outline_color, 1))
            cursor = self.textCursor()
            cursor.setCharFormat(fmt)
            self.setTextCursor(cursor)
        self.setTextInteractionFlags(Qt.TextEditorInteraction)
        self.setFlags(self.flags() | QGraphicsTextItem.ItemIsSelectable | QGraphicsTextItem.ItemIsMovable)
        self.document().contentsChanged.connect(self._resize_text)

    def setTextCursor(self, cursor):
        super().setTextCursor(cursor)
        self.selectionChanged.emit()

    def sceneEvent(self, event):
        # Qt 内部键鼠操作不经过 Python 的 setTextCursor，也不公开字符选区变化信号。
        cursor = self.textCursor()
        before = (cursor.selectionStart(), cursor.selectionEnd()) if cursor.hasSelection() else None
        handled = super().sceneEvent(event)
        cursor = self.textCursor()
        after = (cursor.selectionStart(), cursor.selectionEnd()) if cursor.hasSelection() else None
        if before != after:
            self.selectionChanged.emit()
        return handled

    def _foregrounds(self, cursor):
        # 按 Qt 片段位置比较，不拆分代理对；段落分隔符本身不决定颜色。
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        block = self.document().findBlock(start)
        while block.isValid() and block.position() < end:
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.position() >= end:
                    break
                if fragment.position() + fragment.length() > start:
                    brush = fragment.charFormat().foreground()
                    yield self.defaultTextColor() if brush.style() == Qt.NoBrush else brush.color()
                it += 1
            block = block.next()

    def foreground(self, cursor):
        if not cursor.hasSelection():
            return self.style.color, False
        colors = self._foregrounds(cursor)
        first = next(colors, self.style.color)
        return first, any(color != first for color in colors)

    def color_selection(self, color):
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return False
        if self.foreground(cursor) != (color, False):
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            cursor.mergeCharFormat(fmt)
            self.setTextCursor(cursor)
        return True

    def has_other_colors(self):
        cursor = self.textCursor()
        cursor.select(QTextCursor.Document)
        return any(color != self.style.color for color in self._foregrounds(cursor))

    def set_style(self, style, key):
        self.prepareGeometryChange()
        self.style = copy(style)
        cursor = self.textCursor()
        cursor.select(QTextCursor.Document)
        fmt = QTextCharFormat()
        if key == "color":
            self.setDefaultTextColor(style.color)
            fmt.setForeground(style.color)
            cursor.mergeCharFormat(fmt)
            return
        font = _text_font(style)
        self.setFont(font)
        fmt.setFont(font)
        fmt.setTextOutline(QPen(style.outline_color, 1) if style.text_outline else QPen(Qt.NoPen))
        cursor.mergeCharFormat(fmt)
        alignment = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight}[style.text_alignment]
        option = self.document().defaultTextOption()
        option.setAlignment(alignment)
        self.document().setDefaultTextOption(option)
        block = QTextBlockFormat()
        block.setAlignment(alignment)
        cursor.mergeBlockFormat(block)
        self._background = QColor(style.background_color) if style.text_background else None
        self._resize_text()
        self.update()

    def _resize_text(self):
        # 多行共享自然宽度才有对齐空间；每次输入后重算，避免固定宽度造成换行。
        self.setTextWidth(-1)
        self.setTextWidth(self.document().idealWidth())

    def paint(self, painter, option, widget):
        if self._background is not None:
            painter.fillRect(self.boundingRect(), self._background)
        super().paint(painter, option, widget)
