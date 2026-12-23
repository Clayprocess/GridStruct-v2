# 标注画布：QGraphicsView + QGraphicsScene。
# 背景为截图（按 DPR 缩放到逻辑坐标），标注图元画在上面。
# 工具状态机：当前工具为 None 时为选择模式（点选后 Delete 或 Backspace 删除）。

from PySide6.QtWidgets import (
    QGraphicsView, QGraphicsPixmapItem, QGraphicsItem, QGraphicsTextItem, QFrame, QMenu, QApplication,
)
from PySide6.QtGui import (
    QPainter, QPixmap, QKeySequence, QUndoStack, QPen, QColor, QCursor, QTextCharFormat, QTextCursor, QTransform, QUndoCommand,
)
from PySide6.QtCore import Qt, QRect, QRectF, QPointF, QSize, Signal, QSignalBlocker
from copy import copy

from .items import (MarkStyle, arrow_heads, SerialMarkItem, TextMarkItem, ArrowMarkItem, LineMarkItem,
                    RectMarkItem, MosaicMarkItem)
from .effects import AnnotationScene
from .tools import TOOL_CLASSES, PrivacyTool, TextTool, create_tool
from .commands import (AddMarkCommand, RemoveMarkCommand, MoveMarksCommand, SerialIndexCommand,
                       ArrowCommentCommand, ArrowCurveCommand, StyleMarksCommand)
from styles import tokens as T
from ui import menu_icon, paint_svg
from settings import get_settings

_TOOL_ONLY_STYLE = ("wheel_enabled", "serial_start", "serial_global", "serial_auto_renumber", "mosaic_mode")
_REMEMBERED_STYLE = ("color", "width", "font_size", "font_family",
                     "serial_start", "serial_global", "serial_auto_renumber", "serial_type", "serial_size",
                     "fill_mode", "round_radius", "arrow_type", "arrow_size", "arrow_start", "arrow_end",
                     "polyline_cap", "polyline_join", "line_style", "text_bold", "text_italic", "text_underline",
                     "text_alignment", "text_background",
                     "text_outline", "background_color", "outline_color", "mosaic_shape", "mosaic_mode",
                     "mosaic_strength", "mosaic_size", "opacity", "eraser_size", "wheel_enabled")


def redo_shortcut(event):
    return (event.key(), event.modifiers()) in (
        (Qt.Key_Y, Qt.ControlModifier),
        (Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier),
    )


def _handles(item):
    if isinstance(item, (ArrowMarkItem, LineMarkItem)):
        return (item.mapToScene(item._p1), item.mapToScene(item._p2))
    rect = item.mapRectToScene(item._rect) if isinstance(item, RectMarkItem) else item.sceneBoundingRect()
    return rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()


class _ResizeMark(QUndoCommand):
    """每帧都从按下时的几何重算，拖回原点和撤销不累计缩放误差。"""

    def __init__(self, item, index, start):
        super().__init__("缩放标注")
        self.item = item
        self.index = index
        self.start = start
        self.delta = QPointF()
        self.points = _handles(item)
        self.transform = item.transform()
        if isinstance(item, ArrowMarkItem):
            self.control = item.control_point

    @staticmethod
    def _axis_delta(span, delta):
        # 裁边后可能已不足 4，允许向外拉，但不能反向扩张或翻过固定点。
        shrink = max(0, abs(span) - 4)
        return min(delta, shrink) if span < 0 else max(delta, -shrink)

    def preview(self, pos):
        delta = pos - self.start
        corner = self.points[self.index]
        if len(self.points) == 2:
            gap = corner + delta - self.points[1 - self.index]
            if gap.x() ** 2 + gap.y() ** 2 < 16:
                return
        else:
            span = corner - self.points[(self.index + 2) % 4]
            delta = QPointF(self._axis_delta(span.x(), delta.x()), self._axis_delta(span.y(), delta.y()))
        self.delta = delta
        self.redo()

    def redo(self):
        self._apply(self.delta)

    def undo(self):
        self._apply(QPointF())

    def _apply(self, delta):
        item = self.item
        if len(self.points) == 2:
            ends = [point - item.pos() for point in self.points]
            ends[self.index] += delta
            item.set_line(*ends)
            if isinstance(item, ArrowMarkItem) and self.control is not None:
                item.set_control_point(self.control + delta / 2)
            return
        fixed = self.points[(self.index + 2) % 4] - item.pos()
        corner = self.points[self.index] - item.pos()
        # 矩形遮罩和直画使用同一对边界。仿射变换下的路径裁剪会漏掉半像素处的固定边。
        if isinstance(item, RectMarkItem) or isinstance(item, MosaicMarkItem) and item.style.mosaic_shape == "rect":
            item.set_rect(QRectF(fixed, corner + delta).normalized())
            return
        # 笔迹、折线和画笔遮罩按原始轮廓伸缩，固定对角不动。
        span = corner - fixed
        scale = QTransform().translate(fixed.x(), fixed.y())
        scale.scale(1 + delta.x() / span.x(), 1 + delta.y() / span.y())
        scale.translate(-fixed.x(), -fixed.y())
        item.setTransform(self.transform * scale)


class _DeleteMenu(QMenu):
    # 弹出菜单会接管鼠标。取消后只有确实在菜单里松开的手势才需要补收笔。
    left_released = False

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.left_released = True
        super().mouseReleaseEvent(event)


class AnnotationCanvas(QGraphicsView):
    matchRequested = Signal(QRectF)
    toolChanged = Signal(str)
    optionsChanged = Signal(str)
    textColorChanged = Signal()

    def __init__(self, pixmap: QPixmap):
        super().__init__()
        self._dpr = pixmap.devicePixelRatio() or 1.0
        self._bg_pixmap = pixmap
        self.styles = {name: MarkStyle() for name in TOOL_CLASSES}
        self.styles["highlight"].color = QColor(T.ANNOTATION_COLORS[-1])
        self._settings = get_settings()
        for name, style in self.styles.items():
            for key in _REMEMBERED_STYLE:
                default = getattr(style, key)
                stored_key = f"annotation/{name}/{key}"
                if isinstance(default, QColor):
                    value = QColor(self._settings.value(stored_key, default.name(QColor.HexArgb)))
                else:
                    value = self._settings.value(stored_key, default, type=type(default))
                setattr(style, key, value)
        self._style = self.styles["rect"]
        self._tool_id = ""
        self._moving = None
        self._move_start = None
        self._selection_style = None
        self._fresh_mark = None
        self._stroke_pos = None
        self._brush_pos = None
        self._comment_edit = None
        self._curve_drag = None
        self._resize_drag = None
        self._handle_click = None
        self._tool = None
        self._undo = QUndoStack(self)

        self._scene = AnnotationScene(self)
        # 兼容旧版独立布尔键，用户切换模式后会被统一写入 mosaic_mode。
        if self._settings.value("annotation/mosaic/solid", False, type=bool):
            self.styles["mosaic"].mosaic_mode = "solid"
        self.setScene(self._scene)
        self._scene.selectionChanged.connect(self._selection_changed)
        self._undo.indexChanged.connect(self._undo_index_changed)

        bg = QGraphicsPixmapItem(pixmap)
        # QGraphicsPixmapItem 已按 pixmap 的 DPR 使用逻辑尺寸。
        self._scene.addItem(bg)
        lw, lh = pixmap.deviceIndependentSize().width(), pixmap.deviceIndependentSize().height()
        self._scene.setSceneRect(QRectF(0, 0, lw, lh))

        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.Antialiasing)
        self.setMouseTracking(True)

    # ---------- 工具 ----------

    def set_tool_by_id(self, tool_id: str) -> bool:
        """返回 False 表示该工具未实现（调用方打日志）。"""
        if tool_id not in self.styles:
            return False
        self._clear_brush_preview()
        self._finish_tool()
        self._style = self.styles[tool_id]
        tool = create_tool(tool_id, self._style)
        if tool is None:
            return False
        self._tool = tool
        self._tool_id = tool_id
        if tool_id == "pencil":
            self._pencil_cursor = self._make_pencil_cursor()
        self._scene.setProperty("serial_auto_renumber", self.styles["serial"].serial_auto_renumber)
        self._scene.clearSelection()
        self.viewport().setCursor(self._tool_cursor())
        if self._brush_radius() is not None and self.viewport().underMouse():
            self._brush_pos = self.viewport().mapFromGlobal(QCursor.pos())
            self.viewport().update(self._brush_preview_rect())
        self.toolChanged.emit(tool_id)
        self.optionsChanged.emit(self.options_tool_id)
        return True

    def clear_tool(self):
        self._finish_tool()
        self._clear_brush_preview()
        self._tool = None
        self._tool_id = ""
        self.viewport().setCursor(Qt.ArrowCursor)
        self.toolChanged.emit("")
        self.optionsChanged.emit(self.options_tool_id)

    def scene_background(self) -> QPixmap:
        return self._bg_pixmap

    @property
    def selection_count(self):
        return len(self._selected_marks())

    def restore_focus(self):
        # 浮动工具条是独立窗口，仅 setFocus 不会把键盘从工具条还给画布。
        self.window().activateWindow()
        self.setFocus()

    def _continuous_drawing(self):
        return (self._tool_id in ("pencil", "highlight", "eraser", "same", "smart")
                or self._tool_id == "mosaic" and self._style.mosaic_shape == "brush")

    @property
    def style(self) -> MarkStyle:
        return self._selection_style or self._style

    @property
    def options_tool_id(self):
        selected = self._selected_marks()
        return selected[0].tool_id if selected else self._tool_id

    def select_all_marks(self):
        self._finish_tool()
        with QSignalBlocker(self._scene):
            for item in self._scene.items():
                if hasattr(item, "style_keys") and item.flags() & QGraphicsItem.ItemIsSelectable:
                    item.setSelected(True)
        self._selection_changed()

    def _selected_marks(self):
        return [item for item in self._scene.selectedItems() if hasattr(item, "style_keys")]

    def _undo_index_changed(self, index):
        command = self._undo.command(index - 1) if index > 0 else None
        if isinstance(command, AddMarkCommand) and command.fresh:
            command.fresh = False
            self._fresh_mark = command._item
        self._selection_changed()

    def _selection_changed(self, *args):
        # 控制柄绘制在视图前景，超出图元自身的刷新范围。
        self.viewport().update()
        selected = self._selected_marks()
        if selected != [self._fresh_mark]:
            self._fresh_mark = None
        self._selection_style = copy(selected[0].style) if selected else None
        if selected:
            defaults = self.styles[selected[0].tool_id]
            for key in _TOOL_ONLY_STYLE:
                setattr(self._selection_style, key, getattr(defaults, key))
        self.optionsChanged.emit(self.options_tool_id)

    def style_key_enabled(self, key):
        selected = self._selected_marks()
        if not selected:
            return True
        # 混选只开放共同属性，避免某些图形悄悄保持原值。
        if key in _TOOL_ONLY_STYLE:
            return True
        return all(key in item.style_keys for item in selected)

    @property
    def tool_id(self):
        return self._tool_id

    def redactions(self):
        return [item for item in self._scene.items() if isinstance(item, MosaicMarkItem)]

    def set_mosaic_mode(self, mode):
        self._remember_style("mosaic", "mosaic_mode", mode)
        self._settings.remove("annotation/mosaic/solid")
        self._selection_changed()

    @property
    def editing_text(self):
        # 浮动工具条会短暂接管焦点，编辑会话仍归文字工具。
        return self._tool._item if isinstance(self._tool, TextTool) else None

    def foreground(self):
        item = self.editing_text
        if item is not None:
            return item.foreground(item.textCursor())
        return self.style.color, False

    def update_style(self, key, value):
        if key == "color" and (item := self.editing_text) is not None:
            cursor = item.textCursor()
            if cursor.hasSelection():
                fmt = QTextCharFormat()
                fmt.setForeground(value)
                cursor.mergeCharFormat(fmt)
                item.setTextCursor(cursor)
                return
        if key == "mosaic_mode":
            self.set_mosaic_mode(value)
            return
        selected = self._selected_marks()
        old_preview = self._brush_preview_rect() if key in ("eraser_size", "mosaic_size", "mosaic_shape", "width") else None
        if selected and key not in _TOOL_ONLY_STYLE:
            fresh = self._fresh_mark
            changes = {}
            for item in selected:
                if key not in item.style_keys:
                    continue
                if getattr(item.style, key) == value and not (
                        key == "color" and isinstance(item, TextMarkItem) and item.has_other_colors()):
                    continue
                style = copy(item.style)
                setattr(style, key, value)
                if key == "arrow_type":
                    style.arrow_start, style.arrow_end = arrow_heads(value)
                changes[item] = style
            if changes:
                self._finish_tool()
                self._undo.push(StyleMarksCommand(changes, key))
            # 刚画完的标注会自动选中，这时改样式是在调手里这支笔：同时记成工具的当前样式，
            # 否则下一笔或换工具会跳回旧颜色。Ctrl 点选的旧标注仍只改它自己。
            if fresh is not None and selected == [fresh] and key in fresh.style_keys:
                self._remember_style(fresh.tool_id, key, value)
        else:
            tool_id = self.options_tool_id
            style = self.styles[tool_id] if selected else self._style
            self._remember_style(tool_id, key, value, style)
            if key == "serial_start":
                self._scene.setProperty("serial_next", value)
                if style.serial_global:
                    QApplication.instance().setProperty("serial_counter", value)
            elif key == "serial_auto_renumber":
                self._scene.setProperty("serial_auto_renumber", value)
            if isinstance(self._tool, TextTool):
                self._tool.restyle(key)
        if key == "mosaic_shape":
            self.viewport().setCursor(self._tool_cursor())
            if self.viewport().underMouse():
                self._brush_pos = self.viewport().mapFromGlobal(QCursor.pos())
        if old_preview is not None:
            self.viewport().update(old_preview.united(self._brush_preview_rect()))
        self._selection_changed()

    def _remember_style(self, tool_id, key, value, style=None):
        """改工具的默认样式（下一笔用的样式）并写入配置；tool_id 为空时只改内存。"""
        style = style or self.styles[tool_id]
        setattr(style, key, value)
        if key == "arrow_type":
            style.arrow_start, style.arrow_end = arrow_heads(value)
        if key in _REMEMBERED_STYLE and tool_id:
            for name in ((key, "arrow_start", "arrow_end") if key == "arrow_type" else (key,)):
                stored = getattr(style, name)
                if isinstance(stored, QColor):
                    stored = stored.name(QColor.HexArgb)
                self._settings.setValue(f"annotation/{tool_id}/{name}", stored)
        # 同 PixPin：默认所有工具共用一个颜色，高亮单独记色，因为它要的是浅色。
        if (key == "color" and tool_id != "highlight"
                and self._settings.value("same_tool_color", True, type=bool)):
            for name, other in self.styles.items():
                if name == "highlight":
                    continue
                other.color = QColor(value)
                self._settings.setValue(f"annotation/{name}/color", value.name(QColor.HexArgb))

    def adjust_serial(self, delta):
        for item in self._scene.selectedItems():
            if isinstance(item, SerialMarkItem):
                self._undo.push(SerialIndexCommand(item, item.index + delta))

    def finish_editing(self):
        if self._finish_drag():
            return True
        if self._drawing:
            # 按住鼠标时按 Esc/Enter：正在画的这一笔先提交，退出确认才知道有未保存的标注。
            self._finish_tool()
            return True
        if self._comment_edit is not None:
            self._finish_comment()
            return True
        if self._tool is not None and self._tool.finishes_on_escape and self._tool._item is not None:
            self._finish_tool()
            return True
        return False

    # ---------- undo ----------

    def undo(self):
        index = self._undo.index()
        held = self._finish_tool()
        # 未松手时只撤当前手势，无效落笔不能把上一块打码撤走。
        if not held or self._undo.index() > index:
            self._undo.undo()

    def redo(self):
        held = self._finish_tool()
        if not held:
            self._undo.redo()

    def _restore_mark(self, item, *, select=None):
        # Qt 离场后仍保留选中位。连续工具只保留一直在场的主动选择，入场后再清会误发选中信号。
        continuous = self._continuous_drawing()
        if continuous:
            item.setSelected(False)
        self._scene.addItem(item)
        if not continuous and select is not None:
            self._scene.clearSelection()
            item.setSelected(select)

    def minimumSizeHint(self):
        # QAbstractScrollArea 默认最小 64×64：选区比这还矮（窄）时截图窗口被撑大，截图居中，
        # 上下（左右）露出视图底色的白边，截图内容也跟着偏离原位（Clay 2026-11-05 实测）。
        return QSize(1, 1)

    # ---------- 导出 ----------

    def render_to_pixmap(self) -> QPixmap:
        self._finish_tool()
        rect = self._scene.sceneRect()
        from capture import ScreenManager
        pm = QPixmap(ScreenManager.image_rect_to_physical(rect, self._bg_pixmap).size())
        pm.setDevicePixelRatio(self._dpr)
        pm.fill(Qt.transparent)
        selected = self._scene.selectedItems()
        self._scene.clearSelection()
        with QPainter(pm) as p:
            self._scene.render(p, rect, rect)
        for item in selected:
            item.setSelected(True)
        return pm

    @property
    def _drawing(self):
        return self._stroke_pos is not None

    def _end_stroke(self):
        # 按键或菜单中断时以画布最后收到的坐标收笔，系统光标可能已经移到别处。
        position, self._stroke_pos = self._stroke_pos, None
        self._tool.on_release(position, self._undo)

    def _finish_tool(self):
        held = self._drawing
        if held:
            if isinstance(self._tool, PrivacyTool):
                # 打码只认真实松手，快捷键中断不能发起识别或误撤遮罩。
                self._stroke_pos = None
            else:
                self._end_stroke()
        dragged = self._finish_drag()
        self._finish_comment()
        if self._tool is not None:
            # 折线在两次点击之间仍有未提交的图元。
            held = held or self._tool._item is not None
            self._tool.finish(self._undo)
        return held or dragged

    def _finish_comment(self):
        if self._comment_edit is None:
            return
        arrow, before = self._comment_edit
        after = arrow.comment_item.toPlainText()
        self._comment_edit = None
        arrow.comment_item.clearFocus()
        arrow.comment_item.setTextInteractionFlags(Qt.NoTextInteraction)
        if before != after:
            self._undo.push(ArrowCommentCommand(arrow, before, after))
        else:
            arrow.set_comment(after)

    def _edit_comment(self, arrow):
        self._finish_tool()
        self._comment_edit = (arrow, arrow.comment_item.toPlainText())
        arrow.comment_item.show()
        arrow.comment_item.setTextInteractionFlags(Qt.TextEditorInteraction)
        arrow.comment_item.setFocus()
        self._scene.clearSelection()
        arrow.setSelected(True)
        cursor = arrow.comment_item.textCursor()
        cursor.select(QTextCursor.Document)
        arrow.comment_item.setTextCursor(cursor)

    # ---------- 事件 ----------

    def _brush_radius(self):
        if self._tool_id == "highlight":
            return max(14, self._style.width * 4) / 2
        if self._tool_id == "eraser":
            return self._style.eraser_size / 2
        if self._tool_id == "mosaic" and self._style.mosaic_shape == "brush":
            return self._style.mosaic_size / 2
        return None

    def _brush_preview_rect(self):
        radius = self._brush_radius()
        if self._brush_pos is None or radius is None:
            return QRect()
        center = self.mapToScene(self._brush_pos)
        return self.mapFromScene(QRectF(center.x() - radius, center.y() - radius,
                                       radius * 2, radius * 2)).boundingRect().adjusted(-3, -3, 3, 3)

    def _clear_brush_preview(self):
        old_rect = self._brush_preview_rect()
        self._brush_pos = None
        self.viewport().update(old_rect)

    def leaveEvent(self, event):
        self._clear_brush_preview()
        super().leaveEvent(event)

    def _handle_at(self, pos, modifiers, hit):
        if modifiers & Qt.AltModifier:
            return None
        # Ctrl 要能选中压在柄上的另一件标注。其余情况按屏幕距离竞争，等距时优先命中的图元。
        toggle = (self._continuous_drawing() and modifiers & Qt.ControlModifier
                  and hit is not None and hit.flags() & QGraphicsItem.ItemIsSelectable)
        nearest = None
        best = (float("inf"), True)
        for item in self._selected_marks():
            if toggle and item is not hit:
                continue
            if isinstance(item, TextMarkItem) and item.hasFocus():
                continue
            points = list(enumerate(_handles(item)))
            if isinstance(item, ArrowMarkItem) and item.control_point is not None:
                points.append((None, item.mapToScene(item.control_point)))
            for index, point in points:
                distance = self.mapFromScene(point) - pos
                rank = distance.x() ** 2 + distance.y() ** 2, item is not hit
                if rank[0] <= 49 and rank < best:
                    best = rank
                    nearest = item, index
        return nearest

    def _finish_drag(self):
        self._handle_click = None
        if self._resize_drag is not None:
            command, self._resize_drag = self._resize_drag, None
            if not command.delta.isNull():
                self._undo.push(command)
        elif self._curve_drag is not None:
            arrow, before, _ = self._curve_drag
            self._curve_drag = None
            after = arrow.control_point
            if before != after:
                self._undo.push(ArrowCurveCommand(arrow, before, after))
        elif self._moving is not None:
            changed = {item: before for item, before in self._moving.items() if item.pos() != before}
            self._moving = None
            self._move_start = None
            if changed:
                self._undo.push(MoveMarksCommand(changed, {item: QPointF(item.pos()) for item in changed}))
        else:
            return False
        self.viewport().update()
        return True

    def mousePressEvent(self, e):
        hit = self._selection_hit(e.pos())
        continuous = self._continuous_drawing()
        ctrl = bool(e.modifiers() & Qt.ControlModifier)
        select_existing = not continuous or ctrl and not isinstance(self._tool, PrivacyTool)
        selectable = hit is not None and bool(hit.flags() & QGraphicsItem.ItemIsSelectable)
        if self._comment_edit is not None and hit is not self._comment_edit[0].comment_item:
            self._finish_comment()
        if e.button() == Qt.LeftButton:
            handle = self._handle_at(e.pos(), e.modifiers(), hit)
            if handle:
                self._finish_tool()
                self._clear_brush_preview()
                # 小图形的主体可能完全落在柄内。Ctrl 单击切换选择，拖动只调这个柄。
                self._handle_click = (hit, e.pos()) if continuous and ctrl and selectable else None
                item, index = handle
                start = self.mapToScene(e.pos())
                if index is None:
                    self._curve_drag = (item, item.control_point, item.mapFromScene(start))
                else:
                    self._resize_drag = _ResizeMark(item, index, start)
                return
        if (e.button() == Qt.LeftButton and isinstance(hit, QGraphicsTextItem)
                and isinstance(hit.parentItem(), ArrowMarkItem) and select_existing):
            if self._comment_edit is None:
                self._edit_comment(hit.parentItem())
            super().mousePressEvent(e)
            return
        if (e.button() == Qt.RightButton and isinstance(hit, QGraphicsTextItem)
                and hit.textInteractionFlags() != Qt.NoTextInteraction):
            # OCR 文字层的菜单不能被此前选中的标注抢占。
            super().mousePressEvent(e)
            return
        if e.button() == Qt.LeftButton and isinstance(hit, TextMarkItem) and hit.hasFocus():
            super().mousePressEvent(e)
            return
        if e.button() == Qt.LeftButton and (self._tool_id == "text"):
            self._finish_tool()
        # 连续涂画时仅拖动已用 Ctrl 选中的对象，Alt 仍可强制叠加。
        if (e.button() == Qt.LeftButton and selectable and (select_existing or hit.isSelected())
                and not e.modifiers() & Qt.AltModifier
                and not (self._tool is not None and self._tool.preview_on_hover and self._tool._item is not None)):
            self._finish_tool()
            if ctrl:
                hit.setSelected(not hit.isSelected())
                if continuous and not hit.isSelected():
                    return
            elif not hit.isSelected():
                self._scene.clearSelection()
                hit.setSelected(True)
            self._move_start = self.mapToScene(e.pos())
            self._moving = {item: QPointF(item.pos()) for item in self._scene.selectedItems()
                            if item.flags() & QGraphicsItem.ItemIsMovable}
            self.viewport().setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.LeftButton and self._tool is not None:
            if not self._scene.sceneRect().contains(self.mapToScene(e.pos())):
                return
            self._stroke_pos = self.mapToScene(e.pos())
            self._scene.clearSelection()
            self._tool.on_press(self._scene, self._stroke_pos, self._undo)
        elif e.button() == Qt.RightButton and self._tool is not None and self._tool.preview_on_hover:
            self._tool.on_right_press(self.mapToScene(e.pos()), self._undo)
        elif e.button() == Qt.RightButton:
            targets = self._scene.selectedItems()
            if selectable:
                targets = [hit]
            if targets:
                menu = _DeleteMenu(self)
                label = "删除此标注" if selectable else "删除选中标注\tDelete / Backspace"
                delete = menu.addAction(menu_icon("trash"), label)
                if menu.exec(e.globalPosition().toPoint()) is delete:
                    self._delete_marks(targets)
                elif menu.left_released:
                    if self._drawing:
                        self._end_stroke()
                    self._finish_drag()
                menu.deleteLater()
        else:
            super().mousePressEvent(e)

    def _delete_marks(self, targets):
        # 删除记录依赖当时的上下层顺序，须先提交仍在场的文字或未松手的图元。
        # 收笔也可能丢弃空文字或无效手势，不能把这些临时目标再写入历史。
        self._finish_tool()
        remaining = [item for item in targets if item.scene() is self._scene]
        if remaining:
            self._undo.push(RemoveMarkCommand(self._scene, remaining))

    def mouseDoubleClickEvent(self, e):
        item = self._selection_hit(e.pos())
        if self._continuous_drawing() and not e.modifiers() & Qt.ControlModifier:
            # Qt 用双击事件替代第二次按下；快落第二笔时仍应开始绘制。
            self.mousePressEvent(e)
            return
        if (e.button() == Qt.LeftButton and isinstance(item, QGraphicsTextItem)
                and isinstance(item.parentItem(), ArrowMarkItem)):
            self._moving = None
            self._stroke_pos = None
            self._edit_comment(item.parentItem())
            e.accept()
            return
        if isinstance(item, ArrowMarkItem) and e.button() == Qt.LeftButton:
            self._moving = None
            self._stroke_pos = None
            self._finish_tool()
            before = item.comment_item.toPlainText()
            if before:
                self._undo.push(ArrowCommentCommand(item, before, ""))
            else:
                self._edit_comment(item)
            e.accept()
            return
        if isinstance(item, TextMarkItem) and e.button() == Qt.LeftButton:
            self._moving = None
            self._move_start = None
            self._stroke_pos = None
            self.set_tool_by_id("text")
            self._tool.edit(item, self._scene, self._undo)
            item.setSelected(True)
            super().mouseDoubleClickEvent(e)
            return
        if self._tool is not None and e.button() == Qt.LeftButton:
            self._tool.on_double_click(self._scene, self.mapToScene(e.pos()),
                                       self._undo)
        else:
            super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        if self._handle_click and self._handle_click[1] != e.pos():
            self._handle_click = None
        if self._resize_drag is not None:
            self._resize_drag.preview(self.mapToScene(e.pos()))
            self.viewport().update()
            return
        if self._curve_drag is not None:
            arrow, before, start = self._curve_drag
            delta = arrow.mapFromScene(self.mapToScene(e.pos())) - start
            arrow.set_control_point(before + delta)
            return
        if self._brush_radius() is not None:
            old_rect = self._brush_preview_rect()
            self._brush_pos = e.pos()
            self.viewport().update(old_rect.united(self._brush_preview_rect()))
        if self._moving is not None:
            delta = self.mapToScene(e.pos()) - self._move_start
            for item, before in self._moving.items():
                item.setPos(before + delta)
            self.viewport().update()
            return
        if self._tool is not None and (self._drawing or self._tool.preview_on_hover):
            position = self.mapToScene(e.pos())
            if self._drawing:
                self._stroke_pos = position
            self._tool.on_move(position)
        else:
            self._hover_cursor(e.pos(), e.modifiers())
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and any(drag is not None for drag in (
                self._resize_drag, self._moving, self._curve_drag)):
            self.mouseMoveEvent(e)
            if self._handle_click:
                self._handle_click[0].setSelected(False)
            self._finish_drag()
            self._hover_cursor(e.pos(), e.modifiers())
            return
        if self._tool is not None and e.button() == Qt.LeftButton and self._drawing:
            self._stroke_pos = self.mapToScene(e.pos())
            self._end_stroke()
        else:
            super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            if self.finish_editing():
                e.accept()
                return
            if self._tool is not None:
                self.clear_tool()
                e.accept()
                return
        if self._scene.focusItem() is not None:
            super().keyPressEvent(e)
            return
        if e.modifiers() == Qt.ShiftModifier and Qt.Key_A <= e.key() <= Qt.Key_Z:
            e.ignore()
            return
        if e.matches(QKeySequence.Undo):
            self.undo()
            return
        if redo_shortcut(e):
            self.redo()
            return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not e.modifiers():
            self._finish_drag()
            sel = self._scene.selectedItems()
            if sel:
                self._delete_marks(sel)
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self._wheel_color_alpha(event)
            return
        if self.options_tool_id in ("", "smart", "same", "spotlight") or not self.style.wheel_enabled:
            if self.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded:
                super().wheelEvent(event)
            else:
                event.ignore()
            return
        mosaic = ("mosaic_size", 8, 120) if self.style.mosaic_shape == "brush" else ("mosaic_strength", 2, 40)
        key, lo, hi = {
            "text": ("font_size", 6, 96), "serial": ("serial_size", 12, 96),
            "mosaic": mosaic, "eraser": ("eraser_size", 4, 120),
        }.get(self.options_tool_id, ("width", 1, 30))
        if not self.style_key_enabled(key) or key == "mosaic_strength" and self.style.mosaic_mode == "solid":
            event.ignore()
            return
        step = 1 if event.angleDelta().y() > 0 else -1
        self.update_style(key, max(lo, min(hi, getattr(self.style, key) + step)))
        event.accept()

    def _wheel_color_alpha(self, event):
        # 同 PixPin：Ctrl+滚轮调当前颜色透明度，每格 10%；下限 10%，免得标注画出来却看不见。
        if (self.options_tool_id in ("", "mosaic", "eraser", "smart", "same", "spotlight")
                or not self.style_key_enabled("color")):
            event.ignore()
            return
        color = QColor(self.foreground()[0])
        step = 0.1 if event.angleDelta().y() > 0 else -0.1
        color.setAlphaF(round(max(0.1, min(1.0, color.alphaF() + step)), 1))
        self.update_style("color", color)
        event.accept()

    def _make_pencil_cursor(self):
        # 24px 素材的笔尖在左下 (3, 21)。白边保证深浅截图上都能看清。
        dpr = self.devicePixelRatioF()
        size = round(24 * dpr)
        image = QPixmap(size, size)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)
        with QPainter(image) as painter:
            rect = QRectF(0, 0, 24, 24)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                paint_svg(painter, "pencil", T.GEMINI_METRICS["white"], rect.translated(dx, dy))
            paint_svg(painter, "pencil", T.GEMINI["light"]["text"], rect)
        return QCursor(image, 3, 21)

    def _tool_cursor(self):
        if not self._tool_id:
            return Qt.ArrowCursor
        if self._brush_radius() is not None:
            return Qt.BlankCursor
        if self._tool_id == "text":
            return Qt.IBeamCursor
        if self._tool_id == "pencil":
            return self._pencil_cursor
        return Qt.CrossCursor

    def _hover_cursor(self, pos, modifiers):
        """悬停在能拖动的标注上显示张开的手，告诉用户按下就是移动它，而不是在上面再画一笔。"""
        hit = self._selection_hit(pos)
        handle = self._handle_at(pos, modifiers, hit)
        if handle:
            item, index = handle
            if index is None:
                self.viewport().setCursor(Qt.SizeAllCursor)
                return
            points = _handles(item)
            gap = points[0] - points[1] if len(points) == 2 else points[index] - points[(index + 2) % 4]
            self.viewport().setCursor(Qt.SizeFDiagCursor if gap.x() * gap.y() >= 0 else Qt.SizeBDiagCursor)
            return
        movable = (not modifiers & Qt.AltModifier and hit is not None and hit.flags() & QGraphicsItem.ItemIsMovable
                   and (hit.isSelected() or not self._continuous_drawing() or modifiers & Qt.ControlModifier)
                   and not (isinstance(hit, QGraphicsTextItem) and hit.hasFocus()))
        self.viewport().setCursor(Qt.OpenHandCursor if movable else self._tool_cursor())

    def _selection_hit(self, pos):
        hits = self.items(pos)
        for item in hits:
            if item.flags() & QGraphicsItem.ItemIsSelectable or isinstance(item, QGraphicsTextItem):
                return item
        return hits[0] if hits else None

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        mode = QApplication.instance().property("theme_mode") or "light"
        for item in self._selected_marks():
            if isinstance(item, TextMarkItem) and item.hasFocus():
                continue
            points = _handles(item)
            if len(points) == 4:
                painter.setPen(QPen(QColor(T.THEMES[mode]["muted_foreground"]), 1, Qt.DashLine))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(QRectF(points[0], points[2]))
            painter.setPen(QPen(QColor(T.THEMES[mode]["foreground"]), 1))
            painter.setBrush(QColor(T.THEMES[mode]["background"]))
            for point in points:
                painter.drawEllipse(point, 4, 4)
        radius = self._brush_radius()
        if radius is not None and self._brush_pos is not None:
            # 画在视图前景，既跟随缩放，也不会混入导出的截图。
            center = self.mapToScene(self._brush_pos)
            painter.setBrush(Qt.NoBrush)
            for color, width in ((T.THEMES[mode]["background"], 3),
                                 (T.THEMES[mode]["foreground"], 1)):
                pen = QPen(QColor(color), width)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawEllipse(center, radius, radius)
