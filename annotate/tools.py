# 标注工具统一在此注册。
#
# 实现新工具的模式：
#   1. 子类化 MarkTool，实现 on_press / on_move / on_release；
#   2. on_press 建图元（items.py）并 scene.addItem（拖拽时可见）；
#   3. on_release 收尾：合法则 undo.push(AddMarkCommand)，非法则 scene.removeItem；
#   4. 在 TOOL_CLASSES 注册 id，并加进 annotate/toolbar.py 的 TOOL_GROUPS。

from PySide6.QtCore import QRectF, QPointF, Qt
from PySide6.QtWidgets import QGraphicsScene, QApplication
from PySide6.QtGui import QColor, QPen, QGuiApplication, QPainterPath, QPainterPathStroker, QUndoStack

from styles import tokens as T
from .effects import MagnifierMarkItem, SpotlightMarkItem
from .privacy import RedactionItem
from .items import (
    ArrowMarkItem, EllipseMarkItem, HighlightMarkItem, LineMarkItem,
    MarkStyle, MosaicMarkItem, PencilMarkItem,
    PolylineMarkItem, RectMarkItem, SerialMarkItem, TextMarkItem,
)
from .commands import AddMarkCommand, AddSerialCommand, RemoveMarkCommand, TextEditCommand


class MarkTool:
    """标注工具基类。style 为画布持有的共享 MarkStyle（引用）。"""

    preview_on_hover = False
    finishes_on_escape = False

    def __init__(self, style: MarkStyle):
        self._style = style
        self._scene: QGraphicsScene | None = None
        self._item = None

    def on_press(self, scene: QGraphicsScene, pos: QPointF, undo: QUndoStack):
        raise NotImplementedError

    def on_move(self, pos: QPointF):
        raise NotImplementedError

    def on_release(self, pos: QPointF, undo: QUndoStack):
        raise NotImplementedError

    def on_double_click(self, scene, pos, undo):
        pass

    def on_right_press(self, pos, undo):
        pass

    def finish(self, undo):
        pass


class RectTool(MarkTool):
    item_class = RectMarkItem

    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = self.item_class(self._style)
        self._item.set_rect(QRectF(pos, pos))
        scene.addItem(self._item)

    def on_move(self, pos):
        self._item.set_rect(QRectF(self._start, QPointF(pos)).normalized())

    def on_release(self, pos, undo):
        r = QRectF(self._start, QPointF(pos)).normalized()
        self._item.set_rect(r)
        if r.width() < 4 or r.height() < 4:
            self._scene.removeItem(self._item)
        else:
            undo.push(AddMarkCommand(self._scene, self._item))
        self._item = None


class ArrowTool(MarkTool):
    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = ArrowMarkItem(self._style)
        self._item.set_line(self._start, self._start)
        scene.addItem(self._item)

    def on_move(self, pos):
        self._item.set_line(self._start, QPointF(pos))

    def on_release(self, pos, undo):
        p = QPointF(pos)
        self._item.set_line(self._start, p)
        dx, dy = p.x() - self._start.x(), p.y() - self._start.y()
        if dx * dx + dy * dy < 16:
            self._scene.removeItem(self._item)
        else:
            undo.push(AddMarkCommand(self._scene, self._item))
        self._item = None


class TextTool(MarkTool):
    finishes_on_escape = True

    def __init__(self, style):
        super().__init__(style)
        self._before = None

    def on_press(self, scene, pos, undo):
        self.finish(undo)
        # 上一条提交时会被选中；不清掉的话，改样式会落到上一条并结束这次输入。
        scene.clearSelection()
        self._scene = scene
        self._item = TextMarkItem(self._style)
        self._item.selectionChanged.connect(scene.parent().textColorChanged)
        self._item.setPos(pos)
        scene.addItem(self._item)
        self._item.setFocus()

    def edit(self, item, scene, undo):
        self.finish(undo)
        self._scene, self._item = scene, item
        self._before = item.toHtml()
        # 上次提交已经归画布撤销栈，不能再从文档内越过会话边界。
        item.document().clearUndoRedoStacks()
        item.setTextInteractionFlags(Qt.TextEditorInteraction)
        item.setFocus()

    def on_move(self, pos):
        pass

    def on_release(self, pos, undo):
        pass

    def restyle(self, key):
        # 新建文字还没进撤销栈，样式直接写进图元，随 AddMarkCommand 一起撤销。
        if self._item is not None and self._before is None:
            self._item.set_style(self._style, key)

    def finish(self, undo):
        if self._item is not None:
            # 仅清图元选择不会清掉 Qt 绘入成图的字符选区高亮。
            cursor = self._item.textCursor()
            cursor.clearSelection()
            self._item.setTextCursor(cursor)
            self._item.clearFocus()
            self._item.setTextInteractionFlags(Qt.NoTextInteraction)
            if self._before is not None:
                after = self._item.toHtml()
                if after != self._before:
                    undo.beginMacro("编辑文字")
                    undo.push(TextEditCommand(self._item, self._before, after))
                    if not self._item.toPlainText():
                        undo.push(RemoveMarkCommand(self._scene, [self._item]))
                    undo.endMacro()
            elif self._item.toPlainText():
                undo.push(AddMarkCommand(self._scene, self._item))
            else:
                self._scene.removeItem(self._item)
            self._item = None
            self._before = None


class EllipseTool(RectTool):
    item_class = EllipseMarkItem


class SpotlightTool(RectTool):
    item_class = SpotlightMarkItem

    def on_move(self, pos):
        super().on_move(pos)
        self._scene.update()

    def on_release(self, pos, undo):
        super().on_release(pos, undo)
        self._scene.update()


class MagnifierTool(RectTool):
    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = MagnifierMarkItem(self._style, scene.parent().scene_background())
        self._item.set_rect(QRectF(pos, pos))
        scene.addItem(self._item)


class PrivacyTool(MarkTool):
    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = pos
        if scene.parent().tool_id == "same":
            pen = QPen(QColor(T.LIGHT["foreground"]), 1, Qt.DashLine)
            self._item = scene.addRect(QRectF(pos, pos), pen, QColor(*T.CAPTURE_MASK))
            self._item.setZValue(2)

    def on_move(self, pos):
        if self._item is not None:
            self._item.setRect(QRectF(self._start, pos).normalized())

    def finish(self, undo):
        if self._item is not None:
            self._scene.removeItem(self._item)
            self._item = None

    def on_release(self, pos, undo):
        self.finish(undo)
        area = QRectF(self._start, pos).normalized()
        if max(area.width(), area.height()) < 4:
            for item in self._scene.items(pos):
                if isinstance(item, RedactionItem):
                    undo.push(RemoveMarkCommand(self._scene, [item]))
                    return
        elif self._scene.parent().tool_id == "same" and not area.isEmpty():
            self._scene.parent().matchRequested.emit(area)


class LineTool(ArrowTool):
    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = LineMarkItem(self._style)
        self._item.set_line(self._start, self._start)
        scene.addItem(self._item)


class PolylineTool(MarkTool):
    preview_on_hover = True
    finishes_on_escape = True
    def on_press(self, scene, pos, undo):
        if self._item is None:
            self._scene = scene
            self._item = PolylineMarkItem(self._style)
            scene.addItem(self._item)
        self._item.add_point(pos)

    def on_move(self, pos):
        if self._item is not None:
            self._item.set_preview(pos)

    def on_release(self, pos, undo):
        pass

    def on_double_click(self, scene, pos, undo):
        self._finish(undo)

    def on_right_press(self, pos, undo):
        self._finish(undo)

    def _finish(self, undo):
        if self._item is None:
            return  # 尚未落点或已经通过双击结束。
        self._item.set_preview(None)
        points = self._item.points
        if len(points) > 1:
            delta = points[-1] - points[-2]
            if delta.x() * delta.x() + delta.y() * delta.y() < 16:
                self._item.remove_last_point()
        if len(points) >= 2:
            undo.push(AddMarkCommand(self._scene, self._item))
        else:
            self._scene.removeItem(self._item)
        self._item = None

    def finish(self, undo):
        self._finish(undo)


class PencilTool(MarkTool):
    item_class = PencilMarkItem

    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = self.item_class(self._style)
        self._item.move_to(pos)
        scene.addItem(self._item)

    def on_move(self, pos):
        if self.item_class is PencilMarkItem and QGuiApplication.keyboardModifiers() & Qt.ShiftModifier:
            self._item.set_straight(self._start, pos)
        else:
            self._item.line_to(pos)

    def on_release(self, pos, undo):
        # 原地移动事件不会给 Qt 路径增加线段。
        if self._item._path.isEmpty():
            self._scene.removeItem(self._item)
        else:
            undo.push(AddMarkCommand(self._scene, self._item, select=False))
        self._item = None


class HighlightTool(PencilTool):
    item_class = HighlightMarkItem


class MosaicTool(MarkTool):
    """默认画笔涂抹（同 PixPin），也可以拉矩形打码。"""

    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._start = QPointF(pos)
        self._item = MosaicMarkItem(self._style, scene.views()[0].scene_background())
        if self._item.style.mosaic_shape == "brush":
            self._item.start_brush(pos)
        else:
            self._item.set_rect(self._mask_rect(pos))
        scene.addItem(self._item)

    def _mask_rect(self, pos):
        bounds = self._scene.sceneRect()
        rect = QRectF(self._start, pos).normalized()
        # 先按两轴跨度区分点按和拖框。长条越过原图边界时只裁剪，不能退回末端方块。
        if rect.isEmpty() or max(rect.width(), rect.height()) < 4:
            radius = max(8, self._item.style.mosaic_strength)
            rect = QRectF(pos.x() - radius, pos.y() - radius, 2 * radius, 2 * radius)
        rect = rect.intersected(bounds)
        # 按 Qt 栅格取整，末端不足一个物理像素时预览和历史都不能保留空遮罩。
        if self._item.pixel_rect(rect).isEmpty():
            return QRectF()
        return rect

    def on_move(self, pos):
        if self._item.style.mosaic_shape == "brush":
            self._item.extend_brush(pos)
        else:
            self._item.set_rect(self._mask_rect(pos))

    def on_release(self, pos, undo):
        # 松手可能比最后一次移动更远，画笔和矩形都要用实际终点。
        self.on_move(pos)
        brush = self._item.style.mosaic_shape == "brush"
        if not brush and self._item.boundingRect().isEmpty():
            self._scene.removeItem(self._item)
            self._item = None
            return
        undo.push(AddMarkCommand(self._scene, self._item, select=not brush))
        self._item = None


class EraserTool(MarkTool):
    """擦除碰到的整条标注，不在原图上涂色；松开后一次删除，可撤销。"""

    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._erased = []
        self._last = QPointF(pos)
        self._sweep(QPointF(pos))

    def on_move(self, pos):
        self._sweep(QPointF(pos))

    def _sweep(self, pos):
        # 两次鼠标事件之间按笔宽扫出整段，快速划过也不会漏掉细线。
        segment = QPainterPath(self._last)
        segment.lineTo(pos)
        stroker = QPainterPathStroker()
        stroker.setWidth(self._style.eraser_size)
        stroker.setCapStyle(Qt.RoundCap)
        area = stroker.createStroke(segment)
        radius = self._style.eraser_size / 2
        area.addEllipse(pos, radius, radius)
        self._last = pos
        # 只认标注本身（带 style_keys）：背景截图和 OCR 文字层都不能被擦掉。
        for item in self._scene.items(area.boundingRect()):
            if (hasattr(item, "style_keys") and item.isVisible()
                    and item.collidesWithPath(item.mapFromScene(area))):
                # 拖动过程中先藏起来当预览，松开时再进撤销栈。
                item.hide()
                self._erased.append(item)

    def on_release(self, pos, undo):
        self._sweep(QPointF(pos))
        for item in self._erased:
            item.show()
        if self._erased:
            undo.push(RemoveMarkCommand(self._scene, self._erased))
        self._erased = []


class SerialTool(MarkTool):
    def on_press(self, scene, pos, undo):
        self._scene = scene
        self._before_next = scene.property("serial_next")
        self._item = SerialMarkItem(self._style, _next_serial_index(scene, self._style))
        self._item.setPos(pos)
        scene.addItem(self._item)

    def on_move(self, pos):
        pass

    def on_release(self, pos, undo):
        undo.push(AddSerialCommand(self._scene, self._item, self._before_next))
        self._item = None

    def set_index(self, item, value):
        item.set_index(value)


def _next_serial_index(scene, style) -> int:
    """序号计数器。放 scene 属性上，不随工具实例重建而重置。"""
    start = style.serial_start
    if style.serial_global:
        app = QApplication.instance()
        nxt = app.property("serial_counter")
        if nxt is None:
            nxt = start
        app.setProperty("serial_counter", int(nxt) + 1)
        return int(nxt)
    nxt = scene.property("serial_next")
    if nxt is None:
        nxt = start
    scene.setProperty("serial_next", int(nxt) + 1)
    return int(nxt)


# id -> 工具类。id 必须出现在 toolbar.py 的 TOOL_GROUPS 里。
TOOL_CLASSES: dict[str, type[MarkTool]] = {
    "rect": RectTool,
    "ellipse": EllipseTool,
    "spotlight": SpotlightTool,
    "magnifier": MagnifierTool,
    "smart": PrivacyTool,
    "same": PrivacyTool,
    "arrow": ArrowTool,
    "pencil": PencilTool,
    "line": LineTool,
    "polyline": PolylineTool,
    "text": TextTool,
    "serial": SerialTool,
    "mosaic": MosaicTool,
    "highlight": HighlightTool,
    "eraser": EraserTool,
}


def create_tool(tool_id: str, style: MarkStyle) -> MarkTool | None:
    cls = TOOL_CLASSES.get(tool_id)
    return cls(style) if cls else None
