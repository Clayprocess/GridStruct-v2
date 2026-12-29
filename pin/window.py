# 图片和文字贴图共用窗口状态；持久化由 pin 模块管理。

from ctypes import wintypes
import logging
from pathlib import Path
from uuid import uuid4

from math import ceil, floor

from PySide6.QtWidgets import (
    QWidget, QTextEdit, QMenu, QFileDialog,
    QApplication, QGraphicsView, QGraphicsScene,
    QGraphicsTextItem, QGraphicsPixmapItem, QFrame, QSystemTrayIcon,
)
from PySide6.QtGui import QDesktopServices, QPixmap, QGuiApplication, QFont, QPainter, QColor, QPen, QRegion, QTextCursor, QTransform
from PySide6.QtCore import Qt, QEvent, QPoint, QPointF, QRect, QRectF, QSize, Signal, Slot

from capture import QRActions, scan_qr, web_url
from styles import tokens as T
from ui import (
    AppButton, floating_window_type, MessageDialog, motion, subscribe_theme, menu_icon, save_error_hint, show_message,
    show_toast, zoom_step,
)

from .cells import CellSelection, SummaryBar, hit_table, scan_tables
from .layout import grid, snap

_MIN_SCALE = 0.2
_MAX_SCALE = 5.0
_SHADOW = len(T.PIN_SHADOW_ALPHAS)
# 阴影外再留 1px 描边，内容从这里开始；贴图位置、会话坐标都以内容左上角为准。
_FRAME = _SHADOW + 1
_TEXT_PADDING = 12
_TEXT_MIN_WIDTH = 160
_TEXT_MAX_WIDTH = 480
_TEXT_MAX_HEIGHT = 360
_THUMBNAIL = QSize(176, 112)
_RESTORE_MOUSE = "右键点击托盘图标 → 取消所有贴图鼠标穿透"


def _theme():
    return T.THEMES[QApplication.instance().property("theme_mode") or "light"]


class _ConfirmDialog(MessageDialog):
    def __init__(self, title, message, parent=None, *, confirm_text="确认", destructive=False):
        super().__init__(parent, title, message, confirm_text=confirm_text, cancel_text="取消",
                         destructive=destructive, center_on_parent=parent is not None)


def _visible_pins():
    return [w for w in QApplication.topLevelWidgets()
            if isinstance(w, _PinBase) and w.isVisible() and not w.isMinimized()
            and not w._closing and not w._closed]


def _screen_for(rect):
    # QWidget.screen() 的包装对象会跟随窗口销毁，导致截图模块缓存的屏幕失效。
    def overlap(screen):
        visible = screen.geometry().intersected(rect)
        return visible.width() * visible.height()

    return max(QGuiApplication.screens(), key=overlap)


def _arrange_pins():
    groups = {}
    for pin in _visible_pins():
        groups.setdefault(_screen_for(pin.geometry()), []).append(pin)
    for screen, pins in groups.items():
        pins.sort(key=lambda w: (w.y(), w.x(), w.pin_id))
        minimum_side = 2 * max(pin._origin.x() for pin in pins) + 1
        slots = grid(screen.availableGeometry(), [pin.size() for pin in pins], minimum_side)
        for pin, slot in zip(pins, slots):
            pin._fit_slot(slot)


def _add_all_pins(menu):
    if len(_visible_pins()) < 2:
        return
    from settings import get_settings
    from . import hide_pins, pins_hidden
    group = menu.addMenu(menu_icon("pin"), "全部贴图")
    group.addAction(menu_icon("table"), "整齐排列全部贴图", _arrange_pins)
    shortcut = "" if pins_hidden() else get_settings().value("hotkey/toggle_pins", "")
    group.addAction(menu_icon("eye-off"), "隐藏全部贴图" + (f"\t{shortcut}" if shortcut else ""), hide_pins)


class _PinBase(QWidget):
    stateChanged = Signal()
    closed = Signal(object)
    kind = ""
    _padding = 0
    _radius = 0

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self.setAttribute(Qt.WA_DeleteOnClose)
        # 阴影需要半透明窗口；卡片和阴影都由 paintEvent 画。
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setContentsMargins(_FRAME, _FRAME, _FRAME, _FRAME)
        self.pin_id = uuid4().hex
        self._scale = 1.0
        self._opacity = 1.0
        self._topmost = True
        self._locked = False
        # 中键在原始大小和上一次缩放/透明度之间切换，记住切换前的值。
        self._before_reset = None
        self._click_through = False
        self._allow_close = False
        self._closed = False
        self._closing = False
        self._close_ready = False
        self._entered = False
        self._fade = motion.animation(self, b"windowOpacity", T.MOTION_FAST)
        self._fade.finished.connect(self._fade_finished)
        self._drag_off = None
        self._drag_px = None
        self._drag_mode = None
        self._dpr = None
        self._guides = Qt.Edges()
        self._ocr_status = ""
        subscribe_theme(self._refresh_theme, initial=False)

    @Slot(str)
    def _refresh_theme(self, _mode):
        self.update()

    @property
    def _origin(self):
        return QPoint(_FRAME + self._padding, _FRAME + self._padding)

    def move_content_to(self, pos: QPoint):
        """让贴图内容（而不是阴影边缘）落在截图原位置。"""
        self.move(pos - self._origin)

    def _show_hud(self, text, duration=None):
        if self._click_through and _RESTORE_MOUSE not in text:
            text += "\n" + _RESTORE_MOUSE
        return show_toast(text, anchor=self, duration=duration)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange:
            self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def _edge_state(self):
        if self._click_through:
            return "click_through"
        if self._locked:
            return "locked"
        if self.isActiveWindow() or self._drag_off is not None:
            return "active"
        return "hover" if self.underMouse() else "inactive"

    def paintEvent(self, _event):
        state = self._edge_state()
        edge = QColor(T.PIN_STATE_COLORS[state])
        pad = self._padding
        card = QRectF(self._content.geometry()).adjusted(-pad, -pad, pad, pad)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            for inset, alpha in enumerate(T.PIN_SHADOW_ALPHAS):
                spread = _SHADOW - inset
                p.setBrush(QColor(*T.CAPTURE_BACKGROUND, alpha))
                p.drawRoundedRect(card.adjusted(-spread, -spread, spread, spread),
                                  self._radius + spread, self._radius + spread)
            if self._guides:
                # 画在阴影留白里，避免覆盖图片、文字和 OCR 选区。
                color = QColor(_theme()["ring"])
                color.setAlphaF(.65)
                p.save()
                p.setPen(QPen(color, 0))
                p.setRenderHint(QPainter.Antialiasing, False)
                line = self.rect().adjusted(2, 2, -2, -2)
                for side, start, end in (
                    (Qt.LeftEdge, line.topLeft(), line.bottomLeft()),
                    (Qt.RightEdge, line.topRight(), line.bottomRight()),
                    (Qt.TopEdge, line.topLeft(), line.topRight()),
                    (Qt.BottomEdge, line.bottomLeft(), line.bottomRight()),
                ):
                    if self._guides & side:
                        p.drawLine(start, end)
                p.restore()
            if not self._radius:
                # 与 Qt 子窗口相同，分别对原点和尺寸取整。外扩物理像素，不改变贴图和 OCR 坐标。
                scale = p.deviceTransform().m11()
                p.scale(1 / scale, 1 / scale)
                p.setRenderHint(QPainter.Antialiasing, False)
                inner = QRect((card.topLeft() * scale).toPoint(), (self._display_size * scale).toSize())
                width = T.PIN_ACTIVE_WIDTH if state == "active" else T.HAIRLINE
                outer = inner.adjusted(-width, -width, width, width)
                p.setClipRegion(QRegion(outer) - QRegion(inner))
                p.fillRect(outer, edge)
                return
            p.setBrush(QColor(_theme()["popover"]))
            p.setPen(QPen(edge, T.HAIRLINE))
            p.drawRoundedRect(card, self._radius, self._radius)

    def _fit_slot(self, slot):
        if self.width() > slot.width() or self.height() > slot.height():
            margin = 2 * (_FRAME + self._padding)
            limit = (slot.size() - QSize(margin, margin)).expandedTo(QSize(1, 1))
            if self.kind == "text" or self._expanded_pos is None:
                current = self._content.size()
                ratio = min(limit.width() / current.width(), limit.height() / current.height())
                self._scale = max(_MIN_SCALE, self._scale * ratio)
            self._resize_content(limit)
            self.stateChanged.emit()
        self.move(slot.topLeft())

    def _window_dpr(self):
        handle = self.windowHandle()
        if handle is not None:
            return handle.devicePixelRatio()
        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        return screen.devicePixelRatio() if screen is not None else 1.0

    def _outer_size_for(self, _dpr):
        return self.size()

    def _on_dpr_changed(self, _dpr):
        # 文字贴图逻辑尺寸与 DPR 无关，仅图片贴图重排视图。
        pass

    def _layout_content(self, limit=None):
        size = self._content_size(limit)
        if limit is not None:
            size = size.boundedTo(limit)
        self._content.setGeometry(self._origin.x(), self._origin.y(), size.width(), size.height())

    def _resize_content(self, limit=None):
        self._layout_content(limit)
        self._sync_frame()

    @Slot()
    def _sync_frame(self):
        dpr = self._window_dpr()
        if dpr != self._dpr:
            old, self._dpr = self._dpr, dpr
            if old is not None:
                self._on_dpr_changed(dpr)
        # 跨屏时 Qt 可能把上一屏的物理宽高当作当前屏的逻辑尺寸。只认视图，不反推缩放。
        margin = 2 * (_FRAME + self._padding)
        size = self._content.size() + QSize(margin, margin)
        if self.minimumSize() != size or self.maximumSize() != size:
            self.setFixedSize(size)
        handle = self.windowHandle()
        if handle is None or self.size() == handle.size() == size:
            return
        rect = QRect(handle.position(), size)
        # 缩回目标尺寸可能把中心推回另一屏，触发反向 DPI 切换。
        if not handle.screen().geometry().contains(rect.center()):
            rect.moveCenter(handle.geometry().center())
        if self.size() != size:
            self.setGeometry(rect)
        elif rect.topLeft() != handle.position():
            handle.setGeometry(rect)
        else:
            # 约束没变时 setFixedSize 会短路，平台窗口可能还在等 Resize 事件。
            handle.resize(size)

    def eventFilter(self, watched, event):
        # 跨屏后的尺寸可能与 Qt 上次上报值相同，只发 Move 或 Expose。
        # 在 QWindow 把几何变化转给 QWidget 前校准，避免在 resizeEvent 里递归改尺寸。
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Expose) and watched is self.windowHandle():
            self._sync_frame()
        return super().eventFilter(watched, event)

    def zoom(self, factor: float, anchor: QPoint | None = None):
        old_scale = self._scale
        self._scale = min(_MAX_SCALE, max(_MIN_SCALE, old_scale * factor))
        if anchor is None:
            anchor = self._content.geometry().center()
        screen_anchor = self.mapToGlobal(anchor)
        ratio = self._scale / old_scale
        offset = anchor - self._origin
        self._resize_content()
        self.move(screen_anchor - self._origin - QPoint(round(offset.x() * ratio), round(offset.y() * ratio)))
        self._show_hud(f"{self._scale:.0%}")
        self.stateChanged.emit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta and not self._locked:
            if event.modifiers() & Qt.ControlModifier:
                self.set_opacity(self._opacity + T.PIN_OPACITY_STEP * delta / 120)
            else:
                self.zoom(1.1 ** (delta / 120), self.mapFromGlobal(event.globalPosition().toPoint()))
        event.accept()

    def toggle_original(self, anchor: QPoint | None = None):
        """中键：回到 100% 大小和不透明度；再按一次恢复之前的值（同 PixPin）。"""
        if self._locked:
            return
        if (self._scale, self._opacity) != (1.0, 1.0):
            self._before_reset = (self._scale, self._opacity)
            target = (1.0, 1.0)
        elif self._before_reset is not None:
            target, self._before_reset = self._before_reset, None
        else:
            return
        self.zoom(target[0] / self._scale, anchor)
        self.set_opacity(target[1])
        self._show_hud(f"{self._scale:.0%} · 不透明度 {self._opacity:.0%}")

    def set_locked(self, enabled: bool):
        self._end_drag()
        self._locked = enabled
        self._show_hud("已锁定" if enabled else "已解锁")
        self.update()
        self.stateChanged.emit()

    def keyPressEvent(self, event):
        key, modifiers = event.key(), event.modifiers()
        arrows = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
        if key == Qt.Key_Escape:
            self.close()
        elif key == Qt.Key_S and modifiers == Qt.ControlModifier:
            self._save()
        elif key in arrows and not modifiers:
            if not self._locked:
                self.move(self.pos() + QPoint(*arrows[key]))
        elif key == Qt.Key_T and not modifiers:
            self.set_topmost(not self._topmost)
        elif key == Qt.Key_L and not modifiers:
            self.set_locked(not self._locked)
        else:
            super().keyPressEvent(event)

    def set_opacity(self, opacity: float):
        if self._closing:
            return
        self._opacity = round(min(1.0, max(0.1, opacity)), 2)
        self._animate_opacity(self._shown_opacity())
        self._show_hud(f"不透明度 {self._opacity:.0%}")
        self.stateChanged.emit()

    def _shown_opacity(self):
        # 同 PixPin：穿透时只把高于上限的不透明度压到上限，本来就更透明的保持不变。
        return min(self._opacity, T.PIN_CLICK_THROUGH_OPACITY) if self._click_through else self._opacity

    def set_topmost(self, enabled: bool):
        if self._closing:
            return
        visible = self.isVisible()
        self._topmost = enabled
        self.setWindowFlag(Qt.WindowStaysOnTopHint, enabled)
        if visible:
            self.show()
            self._show_hud("已置顶" if enabled else "已取消置顶")
        self.stateChanged.emit()

    def set_click_through(self, enabled: bool):
        if self._closing:
            return
        visible = self.isVisible()
        current = self.windowOpacity()
        self._click_through = enabled
        self.setWindowFlag(Qt.WindowTransparentForInput, enabled)
        if visible:
            self.show()
        self.setWindowOpacity(current)
        self._animate_opacity(self._shown_opacity())
        toast = self._show_hud("鼠标穿透已开启" if enabled else "鼠标穿透已关闭", T.PIN_HUD_MS * 2)
        # 贴图占满整屏时没有图外锚点，交给已有托盘提示恢复入口，不移动或遮挡原图。
        if enabled and visible and not toast.isVisible():
            tray = QApplication.instance().findChild(QSystemTrayIcon)
            if tray:
                tray.showMessage("鼠标穿透已开启", _RESTORE_MOUSE, QSystemTrayIcon.NoIcon, T.PIN_HUD_MS * 2)
        self.update()
        self.stateChanged.emit()

    def _animate_opacity(self, target):
        self._fade.stop()
        if not self.isVisible() or not motion.motion_enabled():
            self.setWindowOpacity(target)
            return False
        self._fade.setDuration(T.MOTION_FAST)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(target)
        self._fade.start()
        return True

    def showEvent(self, event):
        super().showEvent(event)
        # 改窗口 flag 会重新发送 showEvent，只在首次显示时做入场动画。
        if not self._entered:
            self.windowHandle().installEventFilter(self)
            self.windowHandle().screenChanged.connect(self._sync_frame)
            self._entered = True
            self.setWindowOpacity(0)
            self._animate_opacity(self._shown_opacity())

    def _fade_finished(self):
        if self._closing:
            self._close_ready = True
            self.close()

    def _begin_drag(self, offset):
        if not self._locked:
            self._drag_off = offset
            self._drag_px = QPointF(offset - self._origin) * self._window_dpr()
            self._drag_mode = None
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._begin_drag(event.position().toPoint())
        elif event.button() == Qt.MiddleButton:
            self.toggle_original(self.mapFromGlobal(event.globalPosition().toPoint()))

    def _snap(self, rect, screen):
        others = [w.geometry() for w in _visible_pins()
                  if w is not self and screen.geometry().intersects(w.geometry())]
        return snap(rect, screen.availableGeometry(), others)

    @staticmethod
    def _physical_point(point, screen):
        origin = QPointF(screen.geometry().topLeft())
        return origin + (point - origin) * screen.devicePixelRatio()

    @staticmethod
    def _logical_point(point, screen):
        origin = QPointF(screen.geometry().topLeft())
        return origin + (point - origin) / screen.devicePixelRatio()

    def _drag_pos(self, pixel, target):
        origin = QPointF(target.geometry().topLeft())
        dpr = target.devicePixelRatio()
        return (origin + (pixel - origin - self._drag_px) / dpr - QPointF(self._origin)).toPoint()

    def _drag_rect(self, cursor):
        screen = QGuiApplication.screenAt(QPoint(floor(cursor.x()), floor(cursor.y())))
        if screen is None:
            rect = QRect(cursor.toPoint() - self._drag_off, self.size())
            return rect, _screen_for(rect)
        drag_px = self._drag_px if self._drag_px is not None else QPointF(self._drag_off - self._origin) * self._window_dpr()
        pixel = self._physical_point(cursor, screen)
        rect = QRect(self._drag_pos(pixel, screen), self._outer_size_for(screen.devicePixelRatio()))
        bounds = screen.geometry()
        if bounds.contains(rect.center()):
            return rect, screen

        # 各屏缩放不同，只有物理像素坐标系连续；按窗口中心所在屏换算回逻辑坐标。
        dpr = screen.devicePixelRatio()
        outer = self._outer_size_for(dpr)
        origin = QPointF(bounds.topLeft())
        center = (pixel - origin - drag_px - QPointF(self._origin) * dpr) + origin + QPointF(
            outer.width() * dpr / 2, outer.height() * dpr / 2)
        for target in screen.virtualSiblings():
            if target == screen:
                continue
            area = target.geometry()
            scale = target.devicePixelRatio()
            candidate = QRect(self._drag_pos(pixel, target), self._outer_size_for(scale))
            if area.contains(candidate.center()):
                return candidate, target
            if QRect(area.topLeft(), area.size() * scale).contains(center.toPoint()):
                # 换屏缩小后中心又会退回原屏。两屏都无法容纳各自的中心时，
                # 只把越界轴停在当前屏边缘，直到另一侧能稳定接住窗口。
                if self.windowHandle().screen() == target:
                    rect, bounds, screen = candidate, area, target
                anchor = rect.center()
                rect.moveCenter(QPoint(max(bounds.left(), min(anchor.x(), bounds.right())),
                                       max(bounds.top(), min(anchor.y(), bounds.bottom()))))
                break
        return rect, screen

    def mouseMoveEvent(self, event):
        if self._drag_off is None or not event.buttons() & Qt.LeftButton or self._drag_mode == "system":
            return
        cursor = event.globalPosition()
        if self._drag_mode is None:
            # 留出单击和双击的抖动范围，系统接管后不再用旧屏的全局坐标挪窗。
            delta = self.mapFromGlobal(cursor).toPoint() - self._drag_off
            if delta.manhattanLength() < QApplication.startDragDistance():
                return
            self._drag_mode = "system"
            if not event.modifiers() & Qt.AltModifier and self.windowHandle().startSystemMove():
                return
            self._drag_mode = "manual"
        rect, screen = self._drag_rect(cursor)
        pos = rect.topLeft()
        self._guides = Qt.Edges()
        if not event.modifiers() & Qt.AltModifier:
            pos, self._guides = self._snap(rect, screen)
        # 跨屏时连同目标逻辑尺寸一次提交，否则 Qt 会按旧尺寸判断窗口中心所属屏幕。
        target = QRect(pos, self._outer_size_for(screen.devicePixelRatio()))
        handle = self.windowHandle()
        if handle is not None:
            handle.setGeometry(target)
        if target != self.geometry():
            self.setGeometry(target)
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._finish_drag(event.modifiers())

    def nativeEvent(self, kind, message):
        # Windows 的移动循环可直接消费松键，WM_EXITSIZEMOVE 才是系统交还窗口的时刻。
        if (self._drag_mode == "system" and kind == b"windows_generic_MSG"
                and wintypes.MSG.from_address(int(message)).message == 0x0232):
            self._finish_drag(QGuiApplication.queryKeyboardModifiers())
            return False, 0
        return super().nativeEvent(kind, message)

    def _finish_drag(self, modifiers):
        if self._drag_mode == "system" and not modifiers & Qt.AltModifier:
            pos, edges = self._snap(self.geometry(), _screen_for(self.geometry()))
            if edges:
                self.move(pos)
        self._end_drag()

    def _end_drag(self):
        self._drag_off = None
        self._drag_px = None
        self._drag_mode = None
        self._guides = Qt.Edges()
        self.update()

    def event(self, event):
        # 弹窗或切换窗口后，松开鼠标的事件可能发给另一个窗口。
        if event.type() in (QEvent.WindowDeactivate, QEvent.WindowBlocked, QEvent.Hide):
            self._end_drag()
        result = super().event(event)
        if event.type() in (QEvent.ScreenChangeInternal, QEvent.DevicePixelRatioChange):
            self._sync_frame()
        return result

    def moveEvent(self, event):
        super().moveEvent(event)
        self.stateChanged.emit()

    def closeEvent(self, event):
        # WA_DeleteOnClose 的删除发生在事件循环后；重复 close 不应再次发送关闭信号。
        if self._closed:
            event.accept()
            return
        if self._closing and not self._close_ready:
            event.ignore()
            return
        if not self._allow_close:
            self._end_drag()
            dialog = _ConfirmDialog("关闭贴图", "关闭后，下次启动不再恢复这张贴图。", self,
                                    confirm_text="关闭贴图", destructive=True)
            accepted = dialog.exec()
            dialog.deleteLater()
            if not accepted:
                event.ignore()
                return
            self._allow_close = True
        # 零时长动画会在 closeEvent 内同步发 finished，重入 close() 无法完成关闭。
        if not self._close_ready and self._animate_opacity(0):
            self._closing = True
            event.ignore()
            return
        self._closed = True
        self.closed.emit(self)
        event.accept()

    def contextMenuEvent(self, event):
        self._show_menu(event.globalPos())

    def _show_menu(self, pos):
        if self._closing or self._closed:
            return
        self._end_drag()
        menu = self._build_menu()
        menu.exec(pos)
        menu.deleteLater()

    def _build_menu(self):
        menu = QMenu(self)
        menu.setObjectName("ActionChecks")
        editing = self.kind == "text" and not self._content.isReadOnly()
        cells = self._content.cells if self.kind == "image" else None
        selected = self._content.selected_text() if self.kind == "image" and not cells else ""
        if cells:
            menu.addAction(menu_icon("copy"), "复制选中单元格（去折行）", "Ctrl+C", cells.copy)
            menu.addAction(menu_icon("table"), "清洗为 Excel 数字并复制", lambda: cells.copy(clean=True))
        menu.addAction(menu_icon("copy"), "复制图片" if self.kind == "image" else "复制全部文字",
                       "Ctrl+C" if self.kind == "image" and not (selected or cells) else "", self.copy)
        if selected:
            menu.addAction(menu_icon("copy"), "复制选中文字", "Ctrl+C",
                           lambda: QApplication.clipboard().setText(selected))
        if self.kind == "image":
            self._add_qr_actions(menu)
        menu.addAction(menu_icon("save-as"), "保存为文件", "Ctrl+S", self._save)
        menu.addSeparator()
        if self.kind == "text":
            if self._content.textCursor().hasSelection():
                menu.addAction(menu_icon("copy"), "复制选中文字", "Ctrl+C", self._content.copy)
            if editing:
                menu.addAction(menu_icon("check"), "完成编辑", "Esc", lambda: self._content.setReadOnly(True))
            else:
                menu.addAction(menu_icon("pencil"), "编辑文字", self._edit_text)
        elif self._expanded_pos is not None:
            self._add_thumbnail_action(menu)
            if self._ocr_controller is not None and self._ocr_controller.running:
                menu.addAction(menu_icon("x"), "取消识别", self._ocr_controller.cancel)
        else:
            self._add_thumbnail_action(menu)
            menu.addAction(menu_icon("pencil"), "标注", "Space", lambda: self.annotateRequested.emit(self))
            counter = menu.addAction(menu_icon("rotate-ccw"), "逆时针旋转 90°", "1", lambda: self._rotate(-90))
            clockwise = menu.addAction(menu_icon("rotate-cw"), "顺时针旋转 90°", "2", lambda: self._rotate(90))
            zoom = menu.addMenu(menu_icon("plus"), "缩放")
            zoom.setEnabled(not self._locked)
            zoom.addAction(menu_icon("plus"), "放大\tCtrl++ / Ctrl+=", lambda: self.zoom(1.1))
            zoom.addAction(menu_icon("minus"), "缩小\tCtrl+-", lambda: self.zoom(1 / 1.1))
            zoom.addAction(menu_icon("undo-2"), "复原大小和方向\tCtrl+0", self._reset_view)
            clockwise.setEnabled(not self._locked)
            counter.setEnabled(not self._locked)
            if self._ocr_controller is not None and self._ocr_controller.running:
                menu.addAction(menu_icon("x"), "取消识别", self._ocr_controller.cancel)
            else:
                menu.addAction(menu_icon("open-wb" if self._document else "scan-text"),
                               "打开识别工作台" if self._document else "文字识别",
                               self._recognize)
            if self._document:
                menu.addAction(menu_icon("scan-text"), "重新识别文字", self._rerun_ocr)
            menu.addAction(menu_icon("table"), "表格识别", self._recognize_table)
        menu.addSeparator()
        _add_all_pins(menu)
        top = menu.addAction(menu_icon("pin"), "窗口置顶")
        top.setShortcut("T")
        top.setCheckable(True)
        top.setChecked(self._topmost)
        top.triggered.connect(self.set_topmost)
        lock = menu.addAction(menu_icon("lock"), "锁定")
        lock.setShortcut("L")
        lock.setCheckable(True)
        lock.setChecked(self._locked)
        lock.triggered.connect(self.set_locked)
        through = menu.addAction(menu_icon("mouse"), "鼠标穿透")
        through.setCheckable(True)
        through.setChecked(self._click_through)
        through.triggered.connect(self.set_click_through)
        opacity = menu.addMenu(menu_icon("opacity"), "不透明度")
        opacity.addAction(menu_icon("plus"), "增加 10%", lambda: self.set_opacity(self._opacity + 0.1))
        opacity.addAction(menu_icon("minus"), "减少 10%", lambda: self.set_opacity(self._opacity - 0.1))
        opacity.addSeparator()
        for percent in range(100, 0, -10):
            action = opacity.addAction(f"{percent}%")
            action.setCheckable(True)
            action.setChecked(round(self._opacity * 100) == percent)
            action.triggered.connect(lambda checked=False, value=percent: self.set_opacity(value / 100))
        menu.addSeparator()
        close_label = "关闭贴图" if editing or cells else "关闭贴图\tEsc"
        menu.addAction(menu_icon("x"), close_label, self.close)
        return menu

    def state(self):
        return {
            "id": self.pin_id, "kind": self.kind,
            "x": self.x() + self._origin.x(), "y": self.y() + self._origin.y(), "scale": self._scale,
            "opacity": self._opacity, "topmost": self._topmost,
            "click_through": self._click_through, "locked": self._locked,
        }

    def restore_state(self, state):
        self.pin_id = state["id"]
        self._scale = state["scale"]
        self._resize_content()
        self.move_content_to(QPoint(state["x"], state["y"]))
        if not any(screen.geometry().intersects(self.geometry()) for screen in QGuiApplication.screens()):
            self.move(QGuiApplication.primaryScreen().availableGeometry().topLeft())
        # 恢复时先一次性准备窗口属性，由模块注册后统一显示，避免中途重复淡入。
        self._opacity = state["opacity"]
        self._topmost = state["topmost"]
        self._click_through = state["click_through"]
        # 旧会话没有锁定字段。
        self._locked = state.get("locked", False)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self._topmost)
        self.setWindowFlag(Qt.WindowTransparentForInput, self._click_through)
        self.setWindowOpacity(self._shown_opacity())


class _PinImageItem(QGraphicsPixmapItem):
    def paint(self, painter, option, widget=None):
        # 半物理像素原点在反向绘制时会向另一侧取整，统一把贴图原点对齐到物理像素。
        world = painter.worldTransform()
        device = painter.deviceTransform()
        scale = painter.device().devicePixelRatioF()
        offset = device.map(QPointF())
        delta = (offset.toPoint().toPointF() - offset) / scale
        painter.setWorldTransform(world * QTransform.fromTranslate(delta.x(), delta.y()))
        super().paint(painter, option, widget)


class _PinImageView(QGraphicsView):
    def __init__(self, pixmap, parent):
        super().__init__(parent)
        scene = QGraphicsScene(self)
        self._image_item = _PinImageItem(pixmap)
        scene.addItem(self._image_item)
        size = pixmap.deviceIndependentSize()
        scene.setSceneRect(0, 0, size.width(), size.height())
        self.setScene(scene)
        self.setObjectName("PinImageView")
        self.setFrameShape(QFrame.NoFrame)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self._press_on_text = False
        self._anchor = None
        self._plain_drag = None
        self.tables = ()
        self.cells = None
        self.word_popup = None

    def word_hit(self, pos):
        item = self.itemAt(pos)
        if self.parentWidget()._expanded_pos is not None or not isinstance(item, QGraphicsTextItem):
            return
        point = item.mapFromScene(self.mapToScene(pos))
        doc = item.document()
        offset = doc.documentLayout().hitTest(point, Qt.ExactHit)
        rect = self.mapFromScene(item.sceneBoundingRect()).boundingRect()
        rect.setLeft(pos.x())
        return doc, offset, rect

    def _on_text(self, pos):
        return isinstance(self.itemAt(pos), QGraphicsTextItem)

    def _rows(self):
        layer = self.parentWidget()._text_layer
        return layer.childItems() if layer is not None else []

    def selected_text(self):
        # 以原图文字层的阅读顺序复制。全文可能已被人工修改，不能拿它的字符位置切片。
        rows = self._rows()
        if not rows:
            return ""
        parts = []
        previous = None
        for item, result in zip(rows, self.parentWidget()._document.results):
            cursor = item.textCursor()
            if not cursor.hasSelection():
                continue
            line = result.paragraph, result.line
            if parts:
                parts.append(" " if previous == line else "\n")
            parts.append(cursor.selectedText().replace("\u2029", "\n"))
            previous = line
        return "".join(parts)

    def _clear_selection(self):
        for item in self._rows():
            cursor = item.textCursor()
            if cursor.hasSelection():
                cursor.clearSelection()
                item.setTextCursor(cursor)

    def _select_to(self, pos):
        rows = self._rows()
        point = self.mapToScene(pos)
        target = self.itemAt(pos)
        if not isinstance(target, QGraphicsTextItem):
            # 行间留白、短行末尾也能继续滑选。先找最近的行，再找同行内最近的框。
            def distance(item):
                box = item.sceneBoundingRect()
                return (max(0, box.top() - point.y(), point.y() - box.bottom()),
                        max(0, box.left() - point.x(), point.x() - box.right()))
            target = min(rows, key=distance)
        local = target.mapFromScene(point)
        local.setY(target.boundingRect().center().y())
        offset = target.document().documentLayout().hitTest(local, Qt.FuzzyHit)
        start, end = sorted((self._anchor, (rows.index(target), offset)))
        for i, item in enumerate(rows):
            cursor = item.textCursor()
            if start[0] <= i <= end[0]:
                cursor.setPosition(start[1] if i == start[0] else 0)
                last = end[1] if i == end[0] else item.document().characterCount() - 1
                cursor.setPosition(last, QTextCursor.KeepAnchor)
            elif cursor.hasSelection():
                cursor.clearSelection()
            else:
                continue
            item.setTextCursor(cursor)

    def drawForeground(self, painter, rect):
        if self.cells:
            self.cells.paint(painter, self.parentWidget()._base.devicePixelRatio(), _theme())

    def clear_cells(self):
        if self.cells:
            self.cells = None
            self._cells_changed()

    def _cells_changed(self):
        self.viewport().update()
        self.parentWidget()._update_summary()

    def _pixel(self, event):
        return self.mapToScene(event.position().toPoint()) * self.parentWidget()._base.devicePixelRatio()

    def _begin_cells(self, event):
        self._plain_drag = None
        if not self.tables or self.parentWidget()._expanded_pos is not None:
            return False
        point = self._pixel(event)
        block = hit_table(self.tables, point)
        if block is None:
            return False
        if event.modifiers() == Qt.NoModifier:
            self._plain_drag = CellSelection(block)
            self._plain_drag.begin(point, False)
            return False
        if event.modifiers() not in (Qt.ShiftModifier, Qt.ControlModifier):
            return False
        self._anchor = None
        self._press_on_text = False
        self.scene().setFocusItem(None)
        self.parentWidget()._document.focus(())
        if self.cells is None or self.cells.block is not block:
            self.cells = CellSelection(block)
        self.cells.begin(point, event.modifiers() == Qt.ControlModifier)
        if not self.cells.selected:
            self.cells = None
        self._cells_changed()
        return True

    def mousePressEvent(self, event):
        pin = self.parentWidget()
        if event.button() == Qt.MiddleButton:
            pin.mousePressEvent(event)
        elif event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            self._clear_selection()
            if self._begin_cells(event):
                return
            self.clear_cells()
            target = self.itemAt(pos)
            self._press_on_text = isinstance(target, QGraphicsTextItem)
            if self._press_on_text:
                super().mousePressEvent(event)
                if pin._expanded_pos is None:
                    self._anchor = self._rows().index(target), target.textCursor().position()
                else:
                    pin._begin_drag(self.viewport().mapTo(pin, pos))
                return
            self.scene().setFocusItem(None)
            document = pin._document
            if document is not None:
                document.focus(())
            if self._plain_drag is None:
                pin._begin_drag(self.viewport().mapTo(pin, pos))
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._plain_drag = None
        if event.button() == Qt.LeftButton and event.modifiers() == Qt.ShiftModifier:
            self.parentWidget()._toggle_thumbnail()
            event.accept()
        # 快速 Ctrl 连点同一格时，Qt 把第二次按下改发为双击，不能当空白关闭。
        elif event.button() == Qt.LeftButton and event.modifiers() == Qt.ControlModifier and self._begin_cells(event):
            event.accept()
        elif self._on_text(event.position().toPoint()):
            self._anchor = None
            self._clear_selection()
            super().mouseDoubleClickEvent(event)
        elif event.button() == Qt.LeftButton:
            pin = self.parentWidget()
            if not pin._locked and not self._press_on_text:
                pin._allow_close = True
                pin.close()
            event.accept()

    def keyPressEvent(self, event):
        item = self.scene().focusItem()
        key, modifiers = event.key(), event.modifiers()
        pin_shortcut = (key == Qt.Key_Escape
                        or key in (Qt.Key_1, Qt.Key_2, Qt.Key_Space, Qt.Key_T, Qt.Key_L) and not modifiers
                        or key in (Qt.Key_C, Qt.Key_S, Qt.Key_0, Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus)
                        and modifiers & Qt.ControlModifier)
        if isinstance(item, QGraphicsTextItem) and not pin_shortcut:
            super().keyPressEvent(event)
        else:
            self.parentWidget().keyPressEvent(event)

    def _cross_cells(self, event):
        cells = self._plain_drag
        # grid.cell_at 将落点夹到起始表边缘，快速拖出时可能只有按下和松开事件。
        changed = cells.drag(self._pixel(event))
        if len(cells.selected) == 1:
            self.clear_cells()
            return
        if self.cells is None:
            # 保留文字起点，划回原格时恢复逐字选择。释放图元抓取，避免松手重复选字。
            if item := self.scene().mouseGrabberItem():
                item.ungrabMouse()
            self._clear_selection()
            self.scene().setFocusItem(None)
            self.parentWidget()._document.focus(())
            self.cells = cells
            self._cells_changed()
        elif changed:
            self._cells_changed()

    def mouseMoveEvent(self, event):
        if not event.buttons() and self.tables:
            self.parentWidget()._update_hint(hit_table(self.tables, self._pixel(event)) is not None)
        if self._plain_drag is not None:
            self._cross_cells(event)
            if self.cells:
                return
        if self.cells and self.cells.press is not None:
            if self.cells.drag(self._pixel(event)):
                self._cells_changed()
        elif self._anchor is not None:
            self._select_to(event.position().toPoint())
        elif self.parentWidget()._drag_off is not None:
            self.parentWidget().mouseMoveEvent(event)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._plain_drag is not None:
            self._cross_cells(event)
            self._plain_drag = None
            if self.cells:
                self._anchor = None
                self.cells.press = None
                return
        if self.cells and event.button() == Qt.LeftButton:
            if self.cells.press is not None:
                self.mouseMoveEvent(event)
                self.cells.press = None
            return
        if self.parentWidget()._drag_off is not None:
            self.parentWidget().mouseReleaseEvent(event)
            if not self._press_on_text:
                return
        super().mouseReleaseEvent(event)
        if self._anchor is not None and event.button() == Qt.LeftButton:
            self._select_to(event.position().toPoint())
            self._anchor = None

    def wheelEvent(self, event):
        self.parentWidget().wheelEvent(event)

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        pin = self.parentWidget()
        if not self.cells and isinstance(item, QGraphicsTextItem) and pin._expanded_pos is None:
            selected = self.selected_text()
            if selected == item.textCursor().selectedText():
                row = pin._document.results[self._rows().index(item)]
                pin._document.focus((row.item_id,))
            menu = QMenu(self)
            copy = menu.addAction(menu_icon("copy"), "复制选中文字\tCtrl+C",
                                  lambda: QApplication.clipboard().setText(selected))
            copy.setEnabled(bool(selected))
            text = item.toPlainText()
            menu.addAction(menu_icon("mode-text"), "复制这一行", lambda: QApplication.clipboard().setText(text))
            menu.addAction(menu_icon("open-wb"), "打开识别工作台", pin._ocr_controller.show_results)
            menu.addAction(menu_icon("table"), "表格识别", pin._recognize_table)
            pin._add_qr_actions(menu)
            pin._add_thumbnail_action(menu)
            _add_all_pins(menu)
            menu.exec(event.globalPos())
            menu.deleteLater()
        else:
            pin._show_menu(event.globalPos())


class PinWindow(_PinBase):
    kind = "image"
    _HINT = "逆时针旋转 90° (1) · 顺时针旋转 90° (2)"
    annotateRequested = Signal(object)

    def __init__(self, pixmap: QPixmap, document=None):
        super().__init__()
        self.setWindowTitle("图片贴图")
        self._base = QPixmap(pixmap)
        self._table_scan = None
        self._summary = None
        self._qr_text = ""
        self._qr_transform = QTransform()
        self._qr_actions = None
        self._expanded_pos = None
        self._rotation = 0
        self._ocr_controller = None
        self._document = None
        self._text_layer = None
        self._content = _PinImageView(self._base, self)
        self._update_hint()
        self._resize_content()
        if document is not None:
            self._ensure_ocr_controller()
            self._ocr_controller.adopt_document(document, self._base)

        scan_qr(self._base.toImage(), self._set_qr_text)

    @Slot(int, str, QRect)
    def _set_qr_text(self, _revision, text, bounds):
        if not text or self._closing or self._closed:
            return
        self._qr_text = text
        self._qr_rect = QRectF(bounds)
        self.stateChanged.connect(self._sync_qr)
        self._sync_qr()

    def _sync_qr(self):
        if (not self.isVisible() or self._closing or self._closed or self._click_through
                or self._expanded_pos is not None):
            self._remove_qr()
            return
        if self._qr_actions is None:
            self._qr_actions = QRActions(self, self._qr_text)
            button = self._qr_actions.findChild(AppButton)
            link = web_url(self._qr_text)
            hint = "点击打开 · 右键复制" if link else "点击复制"
            button.setToolTip(button.toolTip().removesuffix("</qt>") + f"<br>{hint}</qt>")
            if link:
                button.setContextMenuPolicy(Qt.CustomContextMenu)
                button.customContextMenuRequested.connect(lambda: QApplication.clipboard().setText(self._qr_text))
        view = self._content
        ratio = 1 / self._base.devicePixelRatio()
        rect = (self._qr_transform * QTransform.fromScale(ratio, ratio)).mapRect(self._qr_rect)
        if rect.isEmpty():
            rect = view.sceneRect()
        anchor = view.viewportTransform().mapRect(rect).toAlignedRect()
        self._qr_actions.place(anchor.translated(view.viewport().mapToGlobal(QPoint())))
        self._qr_actions.show()
        self._place_summary()

    def _update_summary(self):
        from table import summarize_selection
        cells = self._content.cells
        numbers = summarize_selection(cells.block.document, cells.selected) if cells else None
        if numbers is None:
            self._remove_summary()
            return
        # 公开接口只返回参与计算的计数。与工作台一样，空白格不算排除项。
        filled = sum(1 for pos in cells.selected if cells.block.document.cell(*pos).text.strip())
        if self._summary is None:
            self._summary = SummaryBar(self)
            self.stateChanged.connect(self._place_summary)
        self._summary.display(numbers, _screen_for(self.geometry()).availableGeometry(), filled - numbers.count)
        self._place_summary()

    def _place_summary(self):
        if self._summary is not None:
            area = _screen_for(self.geometry()).availableGeometry()
            qr = self._qr_actions.geometry() if self._qr_actions else QRect()
            self._summary.place(area, self.geometry(), qr)

    def _remove_summary(self):
        if self._summary is not None:
            self.stateChanged.disconnect(self._place_summary)
            self._summary.hide()
            self._summary.deleteLater()
            self._summary = None

    def _remove_qr(self):
        if self._qr_actions is not None:
            self._qr_actions.hide()
            self._qr_actions.deleteLater()
            self._qr_actions = None

    def showEvent(self, event):
        super().showEvent(event)
        if self._qr_text:
            self._sync_qr()
        if self._content.cells and not self._click_through:
            self._update_summary()

    def hideEvent(self, event):
        self._remove_summary()
        self._remove_qr()
        super().hideEvent(event)

    def _add_qr_actions(self, menu):
        if not self._qr_text:
            return
        menu.addAction(menu_icon("copy"), "复制二维码内容",
                       lambda: QApplication.clipboard().setText(self._qr_text))
        url = web_url(self._qr_text)
        if url:
            menu.addAction(menu_icon("open-wb"), "打开二维码链接", lambda: QDesktopServices.openUrl(url))

    def _end_drag(self):
        super()._end_drag()
        self._content._plain_drag = None
        self._content._anchor = None
        if self._content.cells:
            self._content.cells.press = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._content.clear_cells()
        super().mousePressEvent(event)

    def _update_hint(self, over_table=False):
        if self._expanded_pos is not None:
            hint = "展开原图 (Shift+双击) · 平移 (Shift+滚轮)"
        elif over_table:
            hint = "跨格拖选 · Shift 拖选格 · Ctrl 点选增减 · Ctrl+C 复制到 Excel"
        else:
            hint = "滑选文字 · Ctrl+C 复制" if self._text_layer is not None else self._ocr_status or self._HINT
            hint += " · 折叠为缩略图 (Shift+双击)"
        self._content.setToolTip(hint)

    def _add_thumbnail_action(self, menu):
        icon, label = ("collapse", "折叠为缩略图") if self._expanded_pos is None else ("maximize", "展开原图")
        action = menu.addAction(menu_icon(icon), f"{label}\tShift+双击", self._toggle_thumbnail)
        action.setEnabled(not self._locked)

    def _thumbnail_position(self, area):
        cards = [w.geometry() for w in QApplication.topLevelWidgets()
                 if isinstance(w, PinWindow) and w is not self and w.isVisible() and w._expanded_pos is not None]
        corner = area.topRight() - self.rect().topRight()
        for column in range(area.width() // self.width()):
            for row in range(area.height() // self.height()):
                slot = self.rect().translated(corner + QPoint(-column * self.width(), row * self.height()))
                if not any(slot.intersects(card) for card in cards):
                    return slot.topLeft()
        return corner

    def _toggle_thumbnail(self):
        if self._locked or self._closing or self._closed:
            return
        view = self._content
        self._end_drag()
        view._anchor = None
        view._press_on_text = False
        view._clear_selection()
        view.clear_cells()
        if self._expanded_pos is None:
            screen = _screen_for(self.geometry())
            self._expanded_pos = self.pos()
            self._padding, self._radius = T.SPACE_2, T.OPTION_RADIUS
            view._image_item.setTransformationMode(Qt.SmoothTransformation)
            self._resize_content()
            view.centerOn(view.sceneRect().center())
            self.move(self._thumbnail_position(screen.availableGeometry()))
        else:
            pos, self._expanded_pos = self._expanded_pos, None
            self._padding = self._radius = 0
            view._image_item.setTransformationMode(Qt.FastTransformation)
            self._resize_content()
            self.move(pos)
        self._update_hint()
        if self._qr_text:
            self._sync_qr()
        if motion.motion_enabled():
            self.setWindowOpacity(self._shown_opacity() * .65)
            self._animate_opacity(self._shown_opacity())
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and event.modifiers() == Qt.ShiftModifier:
            self._toggle_thumbnail()
        else:
            super().mouseDoubleClickEvent(event)

    def toggle_original(self, anchor=None):
        if self._expanded_pos is None:
            super().toggle_original(anchor)

    def wheelEvent(self, event):
        if self._expanded_pos is None or event.modifiers() == Qt.ControlModifier:
            super().wheelEvent(event)
            return
        if not self._locked and event.modifiers() == Qt.ShiftModifier:
            view = self._content
            bar = view.verticalScrollBar()
            if not bar.maximum():
                bar = view.horizontalScrollBar()
            delta = event.angleDelta().y() or event.angleDelta().x()
            bar.setValue(bar.value() - round(delta / 120 * bar.pageStep() / 4))
        event.accept()

    def keyPressEvent(self, event):
        key, modifiers = event.key(), event.modifiers() & ~Qt.KeypadModifier
        if key == Qt.Key_Escape and self._content.cells:
            self._end_drag()
            self._content.clear_cells()
        elif key == Qt.Key_C and modifiers == Qt.ControlModifier:
            if self._content.cells:
                self._content.cells.copy()
                return
            selected = self._content.selected_text()
            if selected:
                QGuiApplication.clipboard().setText(selected)
            else:
                self.copy()
        elif self._expanded_pos is not None:
            super().keyPressEvent(event)
        elif key in (Qt.Key_1, Qt.Key_2) and not event.modifiers():
            if not event.isAutoRepeat():
                self._rotate(-90 if key == Qt.Key_1 else 90)
        elif key == Qt.Key_0 and modifiers == Qt.ControlModifier:
            self._reset_view()
        elif step := zoom_step(event):
            if not self._locked:
                self.zoom(1.1 ** step)
        elif event.key() == Qt.Key_Space and not event.modifiers():
            if self._closing or self._closed:
                return
            self.annotateRequested.emit(self)
        else:
            super().keyPressEvent(event)

    def _view_transform(self, dpr, limit=None):
        # 视图按图像物理像素放大/缩小，换屏只改变 DPR 与逻辑尺寸，不重采样原图。
        scale = self._scale * self._base.devicePixelRatio() / dpr
        transform = QTransform().rotate(self._rotation).scale(scale, scale)
        bounds = transform.mapRect(self._content.sceneRect())
        if self._expanded_pos is not None:
            # 短边铺满卡片，长边交给视口滚动，文字命中和图片始终共用同一变换。
            factor = min(1.0, max(_THUMBNAIL.width() / bounds.width(), _THUMBNAIL.height() / bounds.height()))
            transform.scale(factor, factor)
            bounds = transform.mapRect(self._content.sceneRect())
        elif limit is not None:
            # 超长截图即使缩到手动下限也可能放不下，仅本次排布临时缩小视图。
            factor = min(1.0, limit.width() / bounds.width(), limit.height() / bounds.height())
            transform.scale(factor, factor)
            bounds = transform.mapRect(self._content.sceneRect())
        return transform, bounds

    def _content_size_for(self, dpr, limit=None):
        _, bounds = self._view_transform(dpr, limit)
        size = QSize(ceil(bounds.width()), ceil(bounds.height()))
        return size.boundedTo(_THUMBNAIL) if self._expanded_pos is not None else size

    def _outer_size_for(self, dpr, limit=None):
        margin = 2 * (_FRAME + self._padding)
        return self._content_size_for(dpr, limit) + QSize(margin, margin)

    def _content_size(self, limit=None):
        dpr = self._window_dpr()
        self._dpr = dpr
        transform, bounds = self._view_transform(dpr, limit)
        self._content.setTransform(transform * QTransform.fromTranslate(-bounds.left(), -bounds.top()))
        # 视口必须容纳末列，描边则紧贴实际图像。多出的不足一逻辑像素保持透明。
        self._display_size = bounds.size()
        size = QSize(ceil(bounds.width()), ceil(bounds.height()))
        return size.boundedTo(_THUMBNAIL) if self._expanded_pos is not None else size

    def _on_dpr_changed(self, dpr):
        if self._drag_px is not None:
            self._drag_off = self._origin + QPoint(round(self._drag_px.x() / dpr),
                                                   round(self._drag_px.y() / dpr))
        self._layout_content()

    def _reset_view(self):
        if not self._locked:
            self._rotate(-self._rotation)
            self.zoom(1 / self._scale)

    def _rotate(self, degrees):
        if self._locked or self._closing or self._closed:
            return
        center = self.mapToGlobal(self._content.geometry().center())
        self._rotation = (self._rotation + degrees) % 360
        # 图像与 OCR 共用视图变换，进行中的原图识别结果也不会落回旧方向。
        self._resize_content()
        self.move(center - self._content.geometry().center())
        self.stateChanged.emit()

    def image(self):
        """输出当前方向的图片，不包含视图缩放和外框。"""
        return self._base.transformed(QTransform().rotate(self._rotation))

    def copy(self):
        QGuiApplication.clipboard().setPixmap(self.image())
        self._show_hud("已复制")

    def _save(self):
        path, selected = QFileDialog.getSaveFileName(
            self, "保存贴图", "贴图.png", "PNG (*.png);;JPG (*.jpg);;BMP (*.bmp)")
        if path:
            suffix = {"PNG (*.png)": ".png", "JPG (*.jpg)": ".jpg", "BMP (*.bmp)": ".bmp"}[selected]
            if not Path(path).suffix:
                path += suffix
            if self.image().save(path):
                self._show_hud("已保存")
            else:
                show_message(self, "保存失败", f"请检查文件夹权限或更换保存位置。\n{path}")

    def _ensure_ocr_controller(self):
        from ocr import OCRController
        if self._ocr_controller is None:
            self._ocr_controller = OCRController(self, layer_first=True)
            self._ocr_controller.recognized.connect(self._show_text_layer)
            self._ocr_controller.statusChanged.connect(self._show_ocr_status)

    def _recognize(self):
        self._ensure_ocr_controller()
        if self._document:
            self._ocr_controller.show_results()
        else:
            self._start_manual_ocr()

    def _start_manual_ocr(self):
        if self._rotation:
            # 扫码始终返回初始底图的像素坐标，累计底图变换也适用于尚未返回的结果。
            self._qr_transform *= QPixmap.trueMatrix(
                QTransform().rotate(self._rotation), self._base.width(), self._base.height())
            self._base = self.image()
            self._rotation = 0
            # 会话只为新 ID 写 PNG，旧图保留到新会话成功提交。
            self.pin_id = uuid4().hex
            self._content._image_item.setPixmap(self._base)
            self._content.scene().setSceneRect(self._content._image_item.boundingRect())
            self._resize_content()
        # start 同步发出空结果，清除旧方向的文档和文字层并触发会话保存。
        self._ocr_controller.start(self._base)

    def recognize_in_background(self):
        """贴图后自动识字：先显示贴图，识别失败只在提示里说明，不影响贴图本身。"""
        if self._document is not None or self._closing or self._closed:
            return
        self._ensure_ocr_controller()
        self._ocr_controller.start(self._base, automatic=True)

    def _recognize_table(self):
        from table import open_table
        document = self._document
        if not self._rotation and document is not None and document.matches(self._base):
            open_table(self._base, document.raw_results, text_document=document, initial_mode="table")
        else:
            open_table(self.image(), None, initial_mode="table")

    def _rerun_ocr(self):
        dialog = _ConfirmDialog("重新识别", "重新识别会覆盖当前结果和修改。", self,
                                confirm_text="重新识别", destructive=True)
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted:
            self._start_manual_ocr()

    def _show_ocr_status(self, message, has_results):
        if self._closing or self._closed:
            return
        self._ocr_status = message + (" · 原图可滑选" if has_results else "")
        self._update_hint()
        # OCR 进行中提示常驻，结束后按较长时长淡出，方便读完结果说明。
        running = self._ocr_controller is not None and self._ocr_controller.state.waiting
        self._show_hud(self._ocr_status, 0 if running else T.PIN_HUD_MS * 3)

    def _set_document(self, document):
        if self._document is not None:
            self._document.changed.disconnect(self.stateChanged)
        self._document = document
        if document is not None:
            # 工作台可能比贴图活得久。直接连接 Qt 信号，贴图销毁时自动断开。
            document.changed.connect(self.stateChanged)

    @Slot(object, object)
    def _tables_ready(self, cancelled, blocks):
        if cancelled is self._table_scan:
            self._table_scan = None
            self._content.tables = blocks

    def _reset_tables(self):
        if self._table_scan is not None:
            self._table_scan.set()
            self._table_scan = None
        self._content.tables = ()
        self._content._plain_drag = None
        self._content.clear_cells()

    def _show_text_layer(self, document):
        if self._closing or self._closed:
            return
        from ocr import OCRDocument, add_text_layer
        document = document if isinstance(document, OCRDocument) else None
        self._reset_tables()
        self._set_document(document)
        scene = self._content.scene()
        if self._text_layer is not None:
            self._content.word_popup.dismiss()
            self._content._anchor = None
            scene.removeItem(self._text_layer)
            self._text_layer.deleteLater()
            self._text_layer = None
        if document is not None and document.results:
            if self._content.word_popup is None:
                from annotate import WordPopup
                self._content.word_popup = WordPopup(self._content, hit_test=self._content.word_hit)
            mode = QApplication.instance().property("theme_mode") or "light"
            self._text_layer = add_text_layer(
                scene, document, mode, on_show_results=self._ocr_controller.show_results, toast_anchor=self)
            if document.capture is not None:
                self._content.tables = document.capture.tables
            elif len(document) >= 2:
                self._table_scan = scan_tables(document, self._tables_ready)
        self._content.setFocus()
        self.stateChanged.emit()

    def closeEvent(self, event):
        was_closed = self._closed
        super().closeEvent(event)
        if not was_closed and (self._closing or self._closed):
            self._remove_qr()
            self._reset_tables()
            if self._ocr_controller is not None:
                self._ocr_controller.cancel()

    def state(self):
        state = {**super().state(), "dpr": self._base.devicePixelRatio(), "rotation": self._rotation}
        if self._expanded_pos is not None:
            # 会话只保存原图位置，不能把大图恢复到角落卡片的坐标。
            state.update(x=self._expanded_pos.x() + _FRAME, y=self._expanded_pos.y() + _FRAME)
        if self._document is not None:
            state["ocr"] = self._document.to_payload()
        return state

    def restore_state(self, state):
        self._rotation = state.get("rotation", 0)
        super().restore_state(state)


class _PinTextEdit(QTextEdit):
    # 只读时中键、快捷键交给贴图窗口，行为与图片贴图一致；编辑中保留文本框原生操作。
    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self.parentWidget().mousePressEvent(event)
        else:
            super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if not self.isReadOnly() and event.key() == Qt.Key_Escape:
            self.setReadOnly(True)
        elif self.isReadOnly() and not (event.modifiers() & Qt.ControlModifier and event.key() in (Qt.Key_C, Qt.Key_A)):
            self.parentWidget().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self.setReadOnly(True)
        super().focusOutEvent(event)

    def wheelEvent(self, event):
        self.parentWidget().wheelEvent(event)

    def contextMenuEvent(self, event):
        self.parentWidget()._show_menu(event.globalPos())


class PinTextWindow(_PinBase):
    kind = "text"
    # 文字区之外的内边距就是拖动把手，文字本身留给滑选和编辑。
    _padding = _TEXT_PADDING
    _radius = T.OPTION_RADIUS

    def __init__(self, text: str):
        super().__init__()
        self.setWindowTitle("文字贴图")
        self._content = _PinTextEdit(self)
        self._content.setObjectName("PinText")
        self._content.setFrameShape(QFrame.NoFrame)
        self._content.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content.document().setDocumentMargin(0)
        self._content.setAcceptRichText(False)
        self._content.setPlainText(text)
        self._content.setReadOnly(True)
        self._content.setToolTip("全选 (Ctrl+A) · 复制选中文字 (Ctrl+C) · 右键编辑")
        self._content.textChanged.connect(self.stateChanged.emit)
        # 编辑时贴图随内容伸缩，左上角不动。
        self._content.textChanged.connect(self._resize_content)
        self._resize_content()

    def _content_size(self, limit=None):
        font = QFont(self._content.font())
        font.setPixelSize(max(1, round(T.FONT_MD * self._scale)))
        self._content.setFont(font)
        document = self._content.document().clone()
        document.setDefaultFont(font)
        document.setTextWidth(-1)
        width = min(max(document.idealWidth(), _TEXT_MIN_WIDTH * self._scale), _TEXT_MAX_WIDTH * self._scale)
        document.setTextWidth(width)
        height = min(document.size().height(), _TEXT_MAX_HEIGHT * self._scale)
        return QSize(ceil(width) + 1, ceil(height))

    def _edit_text(self):
        self._content.setReadOnly(False)
        self._content.setFocus()

    def copy(self):
        QGuiApplication.clipboard().setText(self._content.toPlainText())
        self._show_hud("已复制")

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存文字贴图", "贴图.txt", "文本文件 (*.txt)")
        if path:
            if not Path(path).suffix:
                path += ".txt"
            try:
                Path(path).write_text(self._content.toPlainText(), encoding="utf-8")
            except OSError as exc:
                logging.exception("保存文字贴图失败")
                show_message(self, "无法保存文字", save_error_hint(exc))
            else:
                self._show_hud("已保存")

    def state(self):
        return {**super().state(), "text": self._content.toPlainText()}
