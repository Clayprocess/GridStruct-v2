# 图片和文字贴图共用窗口状态；持久化由 pin 模块管理。

from dataclasses import dataclass, replace
from fractions import Fraction
import logging
from math import ceil
from pathlib import Path
from uuid import uuid4
from weakref import WeakSet

from PySide6.QtWidgets import (
    QWidget, QTextEdit, QMenu, QFileDialog,
    QApplication, QGraphicsView, QGraphicsScene,
    QGraphicsTextItem, QGraphicsPixmapItem, QFrame, QSystemTrayIcon,
)
from PySide6.QtGui import QDesktopServices, QPixmap, QGuiApplication, QFont, QPainter, QColor, QPen, QRegion, QTextCursor, QTransform
from PySide6.QtCore import QDateTime, QEvent, QPoint, QPointF, QRect, QRectF, QSize, QStandardPaths, Qt, QTimer, Signal, Slot

from capture import QRActions, scan_qr, web_url
from styles import tokens as T
from ui import (
    AppButton, floating_window_type, MessageDialog, motion, subscribe_theme, menu_icon, save_error_hint, show_message,
    set_topmost, show_toast, zoom_step,
)

from .cells import CellSelection, SummaryBar, hit_table, scan_tables
from .desktop import DpiChanged, ScaledSize, WindowPosChanging, desktop_port
from .geometry import (
    Anchor, Desktop, Edge, PinSpec, Placement, Point, Rect, SizeMode, drag_frame, fit_zoom, layout,
    place, round_px, snap_px,
)
from .layout import grid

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


def _pin_save_path(extension, fallback):
    from settings import get_settings

    directory = get_settings().value("screenshot_dir", "") or QStandardPaths.writableLocation(fallback)
    stamp = QDateTime.currentDateTime().toString("yyyy-MM-dd_HH-mm-ss")
    return str(Path(directory) / f"贴图_{stamp}.{extension}")


class _ConfirmDialog(MessageDialog):
    def __init__(self, title, message, parent=None, *, confirm_text="确认", destructive=False):
        super().__init__(parent, title, message, confirm_text=confirm_text, cancel_text="取消",
                         destructive=destructive, center_on_parent=parent is not None)


def _visible_pins():
    return [w for w in QApplication.topLevelWidgets()
            if isinstance(w, _PinBase) and w.isVisible() and not w.isMinimized()
            and not w._closing and not w._closed]


def _qrect(rect):
    return QRect(rect.x, rect.y, rect.w, rect.h)


def _logical(rect, monitor):
    return QRectF(*map(float, Desktop.to_logical(rect, monitor))).toRect()


@dataclass
class _Drag:
    start: Placement
    grab: Point
    pressed: Point
    moving: bool = False


def _arrange_pins():
    groups = {}
    for pin in _visible_pins():
        pin._end_drag()
        groups.setdefault(pin._placement.monitor, []).append(pin)
    for monitor, pins in groups.items():
        pins.sort(key=lambda w: (w._placement.frame.y, w._placement.frame.x, w.pin_id))
        minimum_side = 2 * max(pin._placement.layout.content.x for pin in pins) + 1
        sizes = [QSize(*pin._placement.frame.size) for pin in pins]
        for pin, slot in zip(pins, grid(_qrect(monitor.work), sizes, minimum_side)):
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
        self._port = desktop_port()
        self._desktop = self._port.snapshot()
        self._placement: Placement | None = None
        self._applying = False
        self._pending = None
        self._negotiated = None
        self._fit = 1.0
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
        self._drag: _Drag | None = None
        self._guides = Edge(0)
        self._ocr_status = ""
        subscribe_theme(self._refresh_theme, initial=False)

    @Slot(str)
    def _refresh_theme(self, _mode):
        self.update()

    def _plan(self, anchor: Anchor, spec: PinSpec | None = None) -> Placement:
        current = self._placement.monitor if self._placement else None
        return place(spec or self._spec(), self._desktop, anchor, current=current)

    def _commit(self, placement: Placement, *, observed=None):
        previous = self._placement
        if previous == placement and observed is None:
            observed = self._port.frame(self)
        if observed is not None:
            # Qt 整数 DIP 往返可能量化原点。只有实际框偏离两种合法表示才补交。
            write = observed not in (placement.frame, placement.monitor.backing_frame(placement.frame))
            if not write and previous == placement:
                return
        else:
            write = previous is None or previous.frame != placement.frame
        self._placement = placement
        self._pending = self._negotiated = None
        if write:
            self._applying = True
            try:
                self._port.set_frame(self, placement.frame)
            finally:
                self._applying = False
        if previous is None or previous.layout != placement.layout:
            self._apply_layout()
        self.stateChanged.emit()

    def _resize_content(self):
        if self._placement is None:
            area = self._desktop.owner(Rect(*self._port.cursor(), 1, 1)).work
            x, y = area.x + T.SPACE_4, area.y + T.SPACE_4
        else:
            x, y = self._placement.content_origin
        self._commit(self._plan(Anchor(0, 0, x, y)))

    def move_content_to(self, pos: QPoint):
        self._end_drag()
        point = self._desktop.from_legacy_logical(*pos.toTuple())
        self._commit(self._plan(Anchor(0, 0, *point), self._placement.layout.spec))

    def content_position(self):
        return _logical(self._placement.content, self._placement.monitor).topLeft()

    def _visible_rect(self, rect):
        monitor = max(self._desktop.monitors, key=lambda m: (rect.overlap(m.work),
                                                             m == self._placement.monitor))
        visible = _qrect(rect).intersected(_qrect(monitor.work))
        if not visible.isEmpty():
            rect = Rect(*visible.getRect())
        return _logical(rect, monitor), _logical(monitor.work, monitor)

    def anchor_geometry(self):
        return self._visible_rect(self._placement.content)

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
        if self.isActiveWindow() or self._drag is not None:
            return "active"
        return "hover" if self.underMouse() else "inactive"

    def paintEvent(self, _event):
        state = self._edge_state()
        edge = QColor(T.PIN_STATE_COLORS[state])
        pad = self._padding
        plan = self._placement.layout
        r = plan.content
        d = float(plan.dpr)
        card = QRectF(r.x / d, r.y / d, r.w / d, r.h / d).adjusted(-pad, -pad, pad, pad)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            if not self._radius:
                # 内部不透明图像区完全盖住底色，阴影段按物理像素外环裁剪避免 6 层整图混合。
                p.save()
                p.scale(1 / d, 1 / d)
                inner = _qrect(r)
                outer = inner.adjusted(-_SHADOW - 1, -_SHADOW - 1, _SHADOW + 1, _SHADOW + 1)
                p.setClipRegion(QRegion(outer) - QRegion(inner))
                for inset, alpha in enumerate(T.PIN_SHADOW_ALPHAS):
                    spread = _SHADOW - inset
                    p.setBrush(QColor(*T.CAPTURE_BACKGROUND, alpha))
                    p.drawRoundedRect(QRectF(inner.adjusted(-spread, -spread, spread, spread)), spread, spread)
                p.restore()
            else:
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
                    (Edge.LEFT, line.topLeft(), line.bottomLeft()),
                    (Edge.RIGHT, line.topRight(), line.bottomRight()),
                    (Edge.TOP, line.topLeft(), line.topRight()),
                    (Edge.BOTTOM, line.bottomLeft(), line.bottomRight()),
                ):
                    if self._guides & side:
                        p.drawLine(start, end)
                p.restore()
            if not self._radius:
                p.scale(1 / d, 1 / d)
                p.setRenderHint(QPainter.Antialiasing, False)
                inner = _qrect(r)
                width = T.PIN_ACTIVE_WIDTH if state == "active" else T.HAIRLINE
                outer = inner.adjusted(-width, -width, width, width)
                p.setClipRegion(QRegion(outer) - QRegion(inner))
                p.fillRect(outer, edge)
                return
            p.setBrush(QColor(_theme()["popover"]))
            p.setPen(QPen(edge, T.HAIRLINE))
            p.drawRoundedRect(card, self._radius, self._radius)

    def _fit_slot(self, slot):
        plan = self._placement.layout
        spec = plan.spec
        if plan.window[0] > slot.width() or plan.window[1] > slot.height():
            if spec.mode is SizeMode.PHYSICAL:
                zoom = fit_zoom(spec, self._desktop, slot.size().toTuple())
                self._scale = max(_MIN_SCALE, zoom)
                # 低于用户缩放下限的部分只影响这次排布，不改变导出和会话缩放。
                self._fit = zoom / self._scale
                spec = self._spec()
            else:
                limit = slot.size() - QSize(plan.content.x, plan.content.y) * 2
                if self.kind == "text":
                    ratio = min(limit.width() / plan.content.w, limit.height() / plan.content.h)
                    self._scale = max(_MIN_SCALE, self._scale * ratio)
                    spec = self._spec()
                limit = tuple(max(1, int(n / plan.dpr) - 2 * spec.chrome_dip) for n in slot.size().toTuple())
                spec = replace(spec, content_dip=tuple(map(min, spec.content_dip, limit)))
        pad = layout(spec, plan.dpr).content.x
        self._commit(self._plan(Anchor(0, 0, slot.x() + pad, slot.y() + pad), spec))

    def _center_anchor(self):
        r = self._placement.content
        return Anchor(.5, .5, r.x + round_px(r.w / 2), r.y + round_px(r.h / 2))

    def zoom(self, factor: float, anchor: QPoint | None = None):
        self._end_drag()
        target = self._center_anchor()
        if anchor is not None:
            plan = self._placement.layout
            r, frame = plan.content, self._placement.frame
            x, y = (round_px(n * plan.dpr) for n in anchor.toTuple())
            target = Anchor((x - r.x) / r.w, (y - r.y) / r.h, frame.x + x, frame.y + y)
        self._scale = min(_MAX_SCALE, max(_MIN_SCALE, self._scale * factor))
        self._fit = 1.0
        self._commit(self._plan(target))
        self._show_hud(f"{self._scale:.0%}")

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
                self._end_drag()
                x, y = self._placement.content_origin
                dx, dy = arrows[key]
                self._commit(self._plan(Anchor(0, 0, x + dx, y + dy), self._placement.layout.spec))
        elif key == Qt.Key_T and not modifiers:
            self.set_topmost(not self._is_topmost())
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

    def _is_topmost(self):
        # 工作台打开期间，菜单和快捷键操作实际层级，会话仍保存用户偏好。
        return bool(self.windowFlags() & Qt.WindowStaysOnTopHint)

    def _apply_topmost(self, enabled):
        set_topmost(self, enabled)

    def set_topmost(self, enabled: bool):
        if self._closing:
            return
        self._topmost = enabled
        self._apply_topmost(enabled)
        if self.isVisible():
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
        self._pending = self._negotiated = None
        self._commit(self._placement)
        # 改窗口 flag 会重新发送 showEvent，只在首次显示时做入场动画。
        if not self._entered:
            self._entered = True
            self.setWindowOpacity(0)
            self._animate_opacity(self._shown_opacity())

    def _fade_finished(self):
        if self._closing:
            self._close_ready = True
            self.close()

    def _begin_drag(self):
        if not self._locked:
            cursor = self._port.cursor()
            frame = self._port.frame(self)
            grab = cursor[0] - frame.x, cursor[1] - frame.y
            self._drag = _Drag(self._placement, grab, cursor)
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._begin_drag()
        elif event.button() == Qt.MiddleButton:
            self.toggle_original(self.mapFromGlobal(event.globalPosition().toPoint()))

    def _drag_to(self, modifiers):
        drag = self._drag
        cursor = self._port.cursor()
        frozen = drag.start.layout
        if not drag.moving:
            distance = sum(abs(a - b) for a, b in zip(cursor, drag.pressed))
            if distance < QApplication.startDragDistance() * frozen.dpr:
                return
            drag.moving = True
        frame = drag_frame(drag.grab, cursor, frozen.window)
        guides = Edge(0)
        if not modifiers & Qt.AltModifier:
            screen = self._desktop.owner(frame)
            others = [w._placement.frame for w in _visible_pins()
                      if w is not self and w._placement.frame.overlap(screen.bounds)]
            frame, guides = snap_px(frame, screen.work, others, round_px(T.SPACE_2 * screen.dpr))
        if self._guides != guides:
            self._guides = guides
            self.update()
        owner = self._desktop.owner(frame)
        self._commit(Placement(owner, frame, replace(frozen, dpr=owner.dpr)))

    def mouseMoveEvent(self, event):
        if self._drag and event.buttons() & Qt.LeftButton:
            self._drag_to(event.modifiers())

    def mouseReleaseEvent(self, event):
        if self._drag and event.button() == Qt.LeftButton:
            if self._drag.moving:
                self._drag_to(event.modifiers())
            self._end_drag()

    def _end_drag(self):
        drag, self._drag = self._drag, None
        if drag is None:
            return
        self._guides = Edge(0)
        self.update()
        if not drag.moving:
            return
        if drag.start.layout.spec.mode is SizeMode.LOGICAL:
            r = drag.start.layout.content
            x, y = drag.grab
            frame = self._placement.frame
            # 保留吸附后的抓点，打断时不再采样已离开窗口的鼠标。
            anchor = Anchor((x - r.x) / r.w, (y - r.y) / r.h, frame.x + x, frame.y + y)
            target = self._plan(anchor)
            if target != self._placement:
                self._commit(target)
                return
        self.stateChanged.emit()

    def nativeEvent(self, kind, message):
        msg = self._port.decode(kind, message)
        if msg is not None and self._placement is not None:
            return self.handle_geometry_message(msg)
        return super().nativeEvent(kind, message)

    def handle_geometry_message(self, msg):
        if isinstance(msg, ScaledSize):
            self._negotiated = msg.hwnd, msg.dpi
            # Windows 可以仅询价而不切屏，不能把答复沿用到下一轮 DPI 事务。
            QTimer.singleShot(0, self, self._expire_negotiation)
            # SetWindowPos 内同步询价时，目标框已包含工作区裁高、跨屏补边或拖动冻结。
            if self._applying or self._drag:
                return msg.write_size(self._placement.frame.size)
            return msg.write_size(layout(self._placement.layout.spec, Fraction(msg.dpi, 96)).window)
        if isinstance(msg, DpiChanged):
            # 建议 RECT 只读，Qt 必须继续处理本条消息以重建 backing store。
            negotiated = self._negotiated == (msg.hwnd, msg.dpi)
            self._negotiated = None
            target = self._placement
            if not self._applying and not self._drag:
                self._desktop = self._port.snapshot()
                spec = target.layout.spec
                pad = layout(spec, Fraction(msg.dpi, 96)).content.x
                target = self._plan(Anchor(0, 0, msg.suggested.x + pad, msg.suggested.y + pad), spec)
            self._pending = msg, target, negotiated
            QTimer.singleShot(0, self, self._settle_dpi)
        elif isinstance(msg, WindowPosChanging) and self._pending:
            change, target, negotiated = self._pending
            if not negotiated and msg.hwnd == change.hwnd:
                msg.correct(change, target.frame, self._desktop, current=self._port.frame(self),
                            negotiated=False)
        elif msg.kind in ("display_change", "setting_change"):
            QTimer.singleShot(0, self, self._refresh_desktop)
        return False, 0

    def _expire_negotiation(self):
        self._negotiated = None

    def _settle_dpi(self):
        if self._pending is None:
            return
        _, target, _ = self._pending
        self._pending = None
        # Qt 处理完建议框后回读实际帧，同计划也可能被系统改过。
        unchanged = target == self._placement
        self._commit(target, observed=self._port.frame(self))
        if unchanged and self.kind == "image" and self._qr_text:
            self._sync_qr()

    def _refresh_desktop(self):
        self._end_drag()
        self._desktop = self._port.snapshot()
        self._restore_position({"px": self._placement.content_origin, "monitor": self._placement.monitor.key})

    def event(self, event):
        # 弹窗或切换窗口后，松开鼠标的事件可能发给另一个窗口。
        if event.type() in (QEvent.WindowDeactivate, QEvent.WindowBlocked, QEvent.Hide):
            self._end_drag()
        result = super().event(event)
        if event.type() == QEvent.DevicePixelRatioChange and self._placement:
            self._apply_layout()
        return result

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
        top.setChecked(self._is_topmost())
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
        placement = self._drag.start if self._drag else self._placement
        if self.kind == "image" and self._expanded_pos is not None:
            placement = self._expanded_pos
        origin = _logical(placement.content, placement.monitor).topLeft()
        return {
            "id": self.pin_id, "kind": self.kind,
            "x": origin.x(), "y": origin.y(), "scale": self._scale,
            "px": list(placement.content_origin), "monitor": placement.monitor.key,
            "opacity": self._opacity, "topmost": self._topmost,
            "click_through": self._click_through, "locked": self._locked,
        }

    def _restore_position(self, state):
        point = state.get("px")
        if point is None:
            point = self._desktop.from_legacy_logical(state["x"], state["y"])
        monitor = next((m for m in self._desktop.monitors if m.key == state.get("monitor")), None)
        spec = self._spec()
        target = place(spec, self._desktop, Anchor(0, 0, *point), current=monitor)
        if not any(target.content.overlap(m.work) for m in self._desktop.monitors):
            area = self._desktop.owner(Rect(0, 0, 1, 1)).work
            target = self._plan(Anchor(0, 0, area.x, area.y), spec)
        self._commit(target)

    def restore_state(self, state):
        self.pin_id = state["id"]
        self._scale = state["scale"]
        self._restore_position(state)
        # 恢复时先一次性准备窗口属性，由模块注册后统一显示，避免中途重复淡入。
        self._opacity = state["opacity"]
        self._topmost = state["topmost"]
        self._click_through = state["click_through"]
        # 旧会话没有锁定字段。
        self._locked = state.get("locked", False)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self._topmost)
        self.setWindowFlag(Qt.WindowTransparentForInput, self._click_through)
        self.setWindowOpacity(self._shown_opacity())


class _PinImageView(QGraphicsView):
    def __init__(self, pixmap, parent):
        super().__init__(parent)
        scene = QGraphicsScene(self)
        self._image_item = QGraphicsPixmapItem(pixmap)
        scene.addItem(self._image_item)
        size = pixmap.deviceIndependentSize()
        scene.setSceneRect(0, 0, size.width(), size.height())
        self.setScene(scene)
        self.setObjectName("PinImageView")
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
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
        inverse, _ = self.viewportTransform().inverted()
        return inverse.map(event.position()) * self.parentWidget()._base.devicePixelRatio()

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
        pin._ensure_scans()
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
                    pin._begin_drag()
                return
            self.scene().setFocusItem(None)
            document = pin._document
            if document is not None:
                document.focus(())
            if self._plain_drag is None:
                pin._begin_drag()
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
        elif self.parentWidget()._drag is not None:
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
        if self.parentWidget()._drag is not None:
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

    def __init__(self, pixmap: QPixmap, document=None, *, defer_scans=False):
        super().__init__()
        self.setWindowTitle("图片贴图")
        self._base = QPixmap(pixmap)
        self._table_scan = None
        self._defer_scans = defer_scans
        self._pending_qr = defer_scans
        self._pending_table_scan = False
        self._summary = None
        self._qr_text = ""
        self._qr_transform = QTransform()
        self._qr_actions = None
        self._expanded_pos = None
        self._rotation = 0
        self._ocr_controller = None
        self._workbenches = WeakSet()
        self._document = None
        self._text_layer = None
        self._content = _PinImageView(self._base, self)
        self._update_hint()
        self._resize_content()
        if document is not None:
            self._ensure_ocr_controller()
            self._ocr_controller.adopt_document(document, self._base)
        self._defer_scans = False
        if not self._pending_qr:
            scan_qr(self._base.toImage(), self._set_qr_text)

    def _ensure_scans(self):
        if self._closing or self._closed:
            return
        if self._pending_qr:
            self._pending_qr = False
            scan_qr(self._base.toImage(), self._set_qr_text)
        if self._pending_table_scan:
            self._pending_table_scan = False
            if self._document is not None and len(self._document) >= 2 and self._document.capture is None:
                self._table_scan = scan_tables(self._document, self._tables_ready)

    def enterEvent(self, event):
        self._ensure_scans()
        super().enterEvent(event)

    def _show_menu(self, pos):
        self._ensure_scans()
        super()._show_menu(pos)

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
        placement = self._placement
        rect = self._qr_transform.mapRect(self._qr_rect)
        if rect.isEmpty():
            bounds = placement.content
        else:
            a = placement.layout.image_to_window(rect.left(), rect.top())
            b = placement.layout.image_to_window(rect.right(), rect.bottom())
            local = QRectF(QPointF(*a), QPointF(*b)).normalized().toAlignedRect()
            bounds = Rect(*local.translated(placement.frame.x, placement.frame.y).getRect())
        self._qr_actions.place(self._visible_rect(bounds)[0])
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
        self._summary.display(numbers, self.anchor_geometry()[1], filled - numbers.count)
        self._place_summary()

    def _place_summary(self):
        if self._summary is not None:
            anchor, area = self.anchor_geometry()
            qr = self._qr_actions.geometry() if self._qr_actions else QRect()
            self._summary.place(area, anchor, qr)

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
        self._ensure_scans()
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

    def _thumbnail_position(self, spec):
        monitor = self._placement.monitor
        area = monitor.work
        plan = layout(spec, monitor.dpr)
        w, h = plan.window
        cards = [w._placement.frame for w in _visible_pins()
                 if isinstance(w, PinWindow) and w is not self and w._expanded_pos is not None]
        x, y = area.x + area.w - w, area.y
        for col in range(area.w // w):
            for row in range(area.h // h):
                slot = Rect(x - col * w, y + row * h, w, h)
                if not any(slot.overlap(card) for card in cards):
                    return Anchor(0, 0, slot.x + plan.content.x, slot.y + plan.content.y)
        return Anchor(0, 0, x + plan.content.x, y + plan.content.y)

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
            self._expanded_pos = self._placement
            self._padding, self._radius = T.SPACE_2, T.OPTION_RADIUS
            view._image_item.setTransformationMode(Qt.SmoothTransformation)
            spec = self._spec()
            self._commit(self._plan(self._thumbnail_position(spec), spec))
            view.centerOn(view.sceneRect().center())
        else:
            pos, self._expanded_pos = self._expanded_pos, None
            self._padding = self._radius = 0
            view._image_item.setTransformationMode(Qt.FastTransformation)
            self._restore_position({"px": pos.content_origin, "monitor": pos.monitor.key})
        self._update_hint()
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

    def _spec(self):
        spec = PinSpec(SizeMode.PHYSICAL, self._base.size().toTuple(), self._base.devicePixelRatio(),
                       zoom=self._scale * self._fit, rotation=self._rotation, chrome_px=_FRAME)
        if self._expanded_pos is None:
            return spec
        d = self._placement.monitor.dpr
        w, h = layout(spec, d).content.size
        factor = min(1., max(_THUMBNAIL.width() * d / w, _THUMBNAIL.height() * d / h))
        size = (min(_THUMBNAIL.width(), ceil(w * factor / d)),
                min(_THUMBNAIL.height(), ceil(h * factor / d)))
        return replace(spec, mode=SizeMode.LOGICAL, content_dip=size, chrome_dip=_FRAME + self._padding)

    def _apply_layout(self):
        view = self._content
        plan = self._placement.layout
        d = float(plan.dpr)
        if plan.spec.mode is SizeMode.PHYSICAL:
            transform = QTransform(*plan.scene_transform())
            viewport = QRect(0, 0, *(round_px(n / plan.dpr) for n in plan.window))
            view.setGeometry(viewport)
            # 场景仍是原图 DIP。把阴影纳入视口，避免整数滚动条抵消设备平移。
            inverse, _ = transform.inverted()
            view.setSceneRect(inverse.mapRect(QRectF(viewport)))
            view.setTransform(transform)
        else:
            r = plan.content
            view.setGeometry(QRectF(r.x / d, r.y / d, r.w / d, r.h / d).toRect())
            view.setSceneRect(view.scene().sceneRect())
            transform = QTransform().rotate(self._rotation)
            bounds = transform.mapRect(view.sceneRect())
            factor = max(view.width() / bounds.width(), view.height() / bounds.height())
            transform.scale(factor, factor)
            bounds = transform.mapRect(view.sceneRect())
            view.setTransform(transform * QTransform.fromTranslate(-bounds.left(), -bounds.top()))
        view.viewport().update()
        self.update()

    def _reset_view(self):
        if not self._locked:
            self._rotation = 0
            self.zoom(1 / self._scale)

    def _rotate(self, degrees):
        if self._locked or self._closing or self._closed:
            return
        self._end_drag()
        self._rotation = (self._rotation + degrees) % 360
        self._commit(self._plan(self._center_anchor()))

    def image(self):
        """输出当前方向的图片，不包含视图缩放和外框。"""
        return self._base.transformed(QTransform().rotate(self._rotation))

    def copy(self):
        QGuiApplication.clipboard().setPixmap(self.image())
        self._show_hud("已复制")

    def _save(self):
        suggested = _pin_save_path("png", QStandardPaths.PicturesLocation)
        path, selected = QFileDialog.getSaveFileName(
            self, "保存贴图", suggested, "PNG (*.png);;JPG (*.jpg);;BMP (*.bmp)")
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
            self._ocr_controller.workbenchCreated.connect(self._watch_workbench)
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
            if not self._pending_qr:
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
            dialog = open_table(self._base, document.raw_results, text_document=document, initial_mode="table")
        else:
            dialog = open_table(self.image(), None, initial_mode="table")
        self._watch_workbench(dialog)

    def _apply_topmost(self, enabled):
        for window in (self, self._qr_actions, self._summary):
            if window is not None:
                set_topmost(window, enabled)

    @Slot(object)
    def _watch_workbench(self, dialog):
        if self._closing or self._closed:
            return
        # 只在首个工作台打开时让位，切换应用和后续开窗都尊重用户手动置顶。
        if not self._workbenches and self._is_topmost():
            self._apply_topmost(False)
            dialog.raise_()
        self._workbenches.add(dialog)
        dialog.finished.connect(self._workbench_finished)

    @Slot()
    def _workbench_finished(self):
        if self._closing or self._closed:
            return
        self._workbenches.discard(self.sender())
        if not self._workbenches and self._topmost and not self._is_topmost():
            self._apply_topmost(True)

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
        self._pending_table_scan = False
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
                scene, document, mode, on_show_results=self._ocr_controller.show_results,
                dpr=self._base.devicePixelRatio(), toast_anchor=self)
            if document.capture is not None:
                self._content.tables = document.capture.tables
            elif len(document) >= 2:
                if self._defer_scans:
                    self._pending_table_scan = True
                else:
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
        # 在测量和恢复缩放前应用全局字号，避免首次显示时覆盖会话字号。
        self._content.ensurePolished()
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

    @Slot(str)
    def _refresh_theme(self, _mode):
        # 换肤重设了编辑器字体，按当前布局还原字号，不移动贴图。
        self._apply_layout()

    def _spec(self):
        font = QFont(self._content.font())
        font.setPixelSize(max(1, round(T.FONT_MD * self._scale)))
        document = self._content.document().clone()
        document.setDefaultFont(font)
        document.setTextWidth(-1)
        width = min(max(document.idealWidth(), _TEXT_MIN_WIDTH * self._scale), _TEXT_MAX_WIDTH * self._scale)
        document.setTextWidth(width)
        height = min(document.size().height(), _TEXT_MAX_HEIGHT * self._scale)
        return PinSpec(SizeMode.LOGICAL, zoom=self._scale, content_dip=(ceil(width) + 1, ceil(height)),
                       chrome_dip=_FRAME + self._padding)

    def _apply_layout(self):
        plan = self._placement.layout
        d = float(plan.dpr)
        r = plan.content
        font = QFont(self._content.font())
        ratio = float(self._drag.start.layout.dpr) / d if self._drag else 1.
        font.setPixelSize(max(1, round(T.FONT_MD * self._scale * ratio)))
        self._content.setFont(font)
        self._content.setGeometry(QRectF(r.x / d, r.y / d, r.w / d, r.h / d).toRect())
        self.update()

    def _edit_text(self):
        self._content.setReadOnly(False)
        self._content.setFocus()

    def copy(self):
        QGuiApplication.clipboard().setText(self._content.toPlainText())
        self._show_hud("已复制")

    def _save(self):
        suggested = _pin_save_path("txt", QStandardPaths.DocumentsLocation)
        path, _ = QFileDialog.getSaveFileName(self, "保存文字贴图", suggested, "文本文件 (*.txt)")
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
