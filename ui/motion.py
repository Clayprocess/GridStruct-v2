"""界面动效：统一时长与缓动，跟随 Windows“动画效果”开关。"""

import sys

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QTextEdit, QWidget

from styles import tokens as T


def motion_enabled():
    """Windows 设置里关掉“动画效果”的人通常对动效敏感，这时所有过渡直接跳到终态。"""
    if sys.platform != "win32":
        return True
    import ctypes
    enabled = ctypes.c_int(1)
    # SPI_GETCLIENTAREAANIMATION
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def animation(target, prop, duration=T.MOTION_BASE):
    anim = QPropertyAnimation(target, prop, target)
    anim.setDuration(duration if motion_enabled() else 0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    return anim


def tween(parent, duration=T.MOTION_BASE):
    """没有现成属性可绑的过渡（如手绘卡片的矩形），由 valueChanged 自己应用。"""
    anim = QVariantAnimation(parent)
    anim.setDuration(duration if motion_enabled() else 0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    return anim


def enable_menu_effects(app):
    """菜单和提示淡入；Qt 默认按系统设置，这里与本模块的动效开关保持一致。"""
    on = motion_enabled()
    app.setEffectEnabled(Qt.UI_AnimateMenu, on)
    app.setEffectEnabled(Qt.UI_FadeMenu, on)
    app.setEffectEnabled(Qt.UI_AnimateTooltip, on)
    app.setEffectEnabled(Qt.UI_FadeTooltip, on)


def fade_in(widget, duration=T.MOTION_FAST):
    """控件内容整体淡入；结束后拆掉透明效果，避免子控件一直走离屏绘制。"""
    if widget.property("unfold"):
        unfold_result(widget.parentWidget(), duration)
        return
    if not motion_enabled():
        return
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = animation(effect, b"opacity", duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    anim.start(QPropertyAnimation.DeleteWhenStopped)


def unfold_result(area, duration=T.OCR_FADE_MS):
    """只遮罩可见正文；滚动条和底部操作始终保持原样。"""
    if motion_enabled():
        _Unfold(area, duration)


class _Unfold(QGraphicsOpacityEffect):
    def __init__(self, area, duration):
        view = area.viewport()
        super().__init__(view)
        self.view = view
        self.setOpacity(1.)
        self.anim = tween(self, duration)
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.valueChanged.connect(self._paint_mask)
        self.anim.finished.connect(self.finish)
        view.setGraphicsEffect(self)
        for bar in (area.horizontalScrollBar(), area.verticalScrollBar()):
            bar.valueChanged.connect(self.finish)
        editors = [area] if isinstance(area, QTextEdit) else area.findChildren(QTextEdit)
        for editor in editors:
            editor.selectionChanged.connect(self.finish)
            # 只读译文会在铺开期间持续追加文字，不能把模型输出当作手动编辑。
            if not editor.isReadOnly():
                editor.textChanged.connect(self.finish)
        if view.isVisible():
            self._start()
        else:
            view.installEventFilter(self)

    def _start(self):
        self._paint_mask(0.)
        # 文档段落、原图和快捷键都能发起交互。效果卸载时 Qt 同步移除过滤器。
        QApplication.instance().installEventFilter(self)
        self.anim.start()

    def _paint_mask(self, progress):
        # 只取透明度，让卡片本身透出，避免混入另一种底色。
        edge = .42
        bottom = progress * (1 + edge)
        mask = QLinearGradient(0, bottom - edge, 0, bottom)
        mask.setCoordinateMode(QLinearGradient.ObjectBoundingMode)
        mask.setColorAt(0, Qt.black)
        mask.setColorAt(1, Qt.transparent)
        self.setOpacityMask(mask)

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.view and kind == QEvent.Show:
            self.view.removeEventFilter(self)
            self._start()
        elif obj is self.view and kind == QEvent.Hide:
            self.finish()
        elif kind in (
            QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel, QEvent.TouchBegin, QEvent.InputMethod,
        ) and isinstance(obj, QWidget) and obj.window() is self.view.window():
            self.finish()
        return False

    def finish(self):
        self.view.setGraphicsEffect(None)


class SelectionPill(QWidget):
    """选中态底块：在同一排按钮间滑动，代替 QSS :checked 的瞬间跳变。

    被跟踪的按钮要设 pill 属性，让 QSS 去掉它们自己的选中底色（见 styles/theme.py）。
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._target = None
        self._slide = animation(self, b"geometry")
        self.hide()
        # 父控件重新布局时按钮位置会变，直接贴到新位置，不播动画。
        parent.installEventFilter(self)

    def track(self, button):
        self._target = button
        if button is None:
            self._slide.stop()
            self.hide()
            return
        end = self._rect_of(button)
        if self.isHidden() or not motion_enabled():
            self.setGeometry(end)
            self.show()
        elif end != self.geometry():
            self._slide.stop()
            self._slide.setStartValue(self.geometry())
            self._slide.setEndValue(end)
            self._slide.start()
        self.lower()

    def _rect_of(self, button):
        return QRect(button.mapTo(self.parentWidget(), QPoint()), button.size())

    def eventFilter(self, watched, event):
        if self._target is not None and event.type() in (QEvent.LayoutRequest, QEvent.Resize, QEvent.Show):
            if self._slide.state() != QPropertyAnimation.Running:
                self.setGeometry(self._rect_of(self._target))
        return False

    def paintEvent(self, _event):
        g = T.GEMINI[QApplication.instance().property("theme_mode") or "light"]
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(g["selected"]))
            p.drawRoundedRect(self.rect(), T.TOOL_RADIUS, T.TOOL_RADIUS)


class Spinner(QWidget):
    """等待中的细圆弧：用主题弱化色转圈，和图标同一线宽；关掉系统动画时停在一段静止弧。"""

    def __init__(self, parent=None, size=14):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._spin = QVariantAnimation(self)
        self._spin.setStartValue(0)
        self._spin.setEndValue(360)
        self._spin.setDuration(900)
        self._spin.setLoopCount(-1)
        self._spin.valueChanged.connect(self._turn)

    def _turn(self, value):
        self._angle = value
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if motion_enabled():
            self._spin.start()

    def hideEvent(self, event):
        self._spin.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        t = T.THEMES[QApplication.instance().property("theme_mode") or "light"]
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            p.setPen(QPen(QColor(t["border"]), 1.5))
            p.drawEllipse(rect)
            pen = QPen(QColor(t["foreground"]), 1.5)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            # Qt 角度以 1/16 度计、逆时针为正；取负值让弧顺时针转。
            p.drawArc(rect, -self._angle * 16, 100 * 16)
