"""聚光灯共用一层暗幕，放大镜实时读取原图上的打码范围。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsScene

from styles import tokens as T
from .items import MosaicMarkItem, RectMarkItem


class AnnotationScene(QGraphicsScene):
    def masks_in(self, rect):
        # Qt 按边界框查询会漏掉与查询矩形完全重合的遮罩，放大镜不能依赖该查询。
        return [item for item in self.items(Qt.AscendingOrder) if isinstance(item, MosaicMarkItem)
                and item.isVisible() and item.sceneBoundingRect().intersects(rect)]

    def drawForeground(self, painter, rect):
        # 多个聚光灯叠加时，任意一处高亮区域都不应被另一层压暗。
        holes = QPainterPath()
        holes.setFillRule(Qt.WindingFill)
        for item in self.items():
            if isinstance(item, SpotlightMarkItem) and item.isVisible():
                holes.addRoundedRect(item.mapRectToScene(item._rect), T.RADIUS_SM, T.RADIUS_SM)
        if not holes.isEmpty():
            shade = QPainterPath()
            shade.addRect(rect)
            painter.fillPath(shade.subtracted(holes), QColor(*T.CAPTURE_MASK))
        # 纯色必须盖住后添加的标注和聚光灯暗幕，保持输出像素一致。
        for item in self.masks_in(rect):
            if item.style.mosaic_mode == "solid":
                painter.save()
                painter.setTransform(item.sceneTransform(), True)
                item.paint(painter, None, None)
                painter.restore()


class SpotlightMarkItem(RectMarkItem):
    tool_id = "spotlight"
    style_keys = ()

    def paint(self, painter, option, widget):
        painter.setPen(QPen(QColor(T.GEMINI_METRICS["white"]), 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(self._rect, T.RADIUS_SM, T.RADIUS_SM)


class MagnifierMarkItem(RectMarkItem):
    tool_id = "magnifier"
    style_keys = ("color", "width")

    def __init__(self, style, source):
        super().__init__(style)
        self._source = source

    def lens(self):
        bounds = self.mapRectFromScene(self.scene().sceneRect()).adjusted(3, 3, -3, -3)
        area = self._rect
        width = min(bounds.width(), 2 * area.width())
        height = min(bounds.height(), 2 * area.height())
        target = QRectF(0, 0, width, height)
        target.moveCenter(area.center())
        gap = T.SPACE_4
        if bounds.right() - area.right() >= width + gap:
            target.moveLeft(area.right() + gap)
        elif area.left() - bounds.left() >= width + gap:
            target.moveRight(area.left() - gap)
        elif bounds.bottom() - area.bottom() >= area.top() - bounds.top():
            target.moveTop(area.bottom() + gap)
        else:
            target.moveBottom(area.top() - gap)
        target.moveLeft(max(bounds.left(), min(target.left(), bounds.right() - width)))
        target.moveTop(max(bounds.top(), min(target.top(), bounds.bottom() - height)))
        return target

    def boundingRect(self):
        # 移动越过屏幕中线会自动换边，提前留足两侧刷新范围。
        dx = 2 * self._rect.width() + T.SPACE_4 + self._pad()
        dy = 2 * self._rect.height() + T.SPACE_4 + self._pad()
        return self._rect.adjusted(-dx, -dy, dx, dy)

    def shape(self):
        path = super().shape()
        if self.scene() is not None:
            path.addRect(self.lens())
        return path

    def paint(self, painter, option, widget):
        area = self._rect
        if area.isEmpty():
            return
        target = self.lens()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(self._color, self._width))
        connector = QPainterPath()
        connector.addRect(self.boundingRect())
        connector.addRect(area)
        painter.save()
        painter.setClipPath(connector, Qt.IntersectClip)
        painter.drawLine(area.center(), target.center())
        painter.restore()
        painter.drawRect(area)
        painter.save()
        painter.setClipRect(target, Qt.IntersectClip)
        painter.translate(target.center())
        painter.scale(2, 2)
        painter.translate(-self.mapToScene(area.center()))
        painter.fillRect(self.scene().sceneRect(), QColor(T.GEMINI_METRICS["white"]))
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(QPointF(), self._source)
        # 放大镜和遮罩的添加顺序不固定。每次按当前遮罩重绘，撤销或重做后也不会露出原文。
        masks = self.scene().masks_in(self.mapRectToScene(area))
        # 恢复旧遮罩后两种模式可能重叠，放大镜也必须让纯色盖在最上层。
        for item in sorted(masks, key=lambda mask: mask.style.mosaic_mode == "solid"):
            painter.save()
            painter.setTransform(item.sceneTransform(), True)
            item.paint(painter, option, widget)
            painter.restore()
        painter.restore()
        painter.drawRect(target)
