# 长截图：选区 + 滚轮滚动拼接。
#
# 流程：框选区域 -> 浮动控制条 -> 用户在目标窗口滚轮滚动，
# 全局鼠标钩子（Windows WH_MOUSE_LL）捕获滚轮 -> 截取选区 ->
# 与已拼接图做重叠匹配 -> 完成/取消。
#
# 拼接优先用唯一且逐像素一致的重叠；找不到时退回容差定位（参考成熟截图工具的位移评分，
# 仍要求最优位移唯一）。失配后回滚定位保留整个已确认结果。

import logging
import sys
from time import monotonic
from typing import NamedTuple
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QLabel, QApplication,
    QBoxLayout, QSizePolicy, QStyle, QStyleOptionButton,
)
from PySide6.QtGui import QIcon, QPixmap, QTransform, QPainter, QColor, QPen, QCursor, QRegion
from PySide6.QtCore import Qt, QEvent, QRect, QRectF, QPoint, QPointF, QSize, Signal, QObject, QTimer
from styles import tokens as T
from ui import floating_window_type, show_message, subscribe_theme, tinted_icon
from .screen import ScreenManager, capture_virtual_desktop
from .longshot_matching import (
    Motion, context_agrees, context_matches, find_overlap, find_shift, find_viewport_end as _find_viewport_end, history_agrees,
)

_IS_WIN = sys.platform == "win32"
MAX_STITCH_LENGTH = 29000


def _exclude_window(window):
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    return bool(user32.SetWindowDisplayAffinity(int(window.winId()), 0x11))


class _LongShotMask(QWidget):
    def __init__(self, screen, region):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.winId()
        self.windowHandle().setScreen(screen)
        self.setGeometry(screen.geometry())
        self._region = region.translated(-screen.geometry().topLeft())

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setClipRegion(QRegion(self.rect()) - QRegion(self._region))
            dim = QColor(T.DARK["background"])
            dim.setAlpha(90)
            painter.fillRect(self.rect(), dim)
            painter.setClipping(False)
            painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), 2))
            painter.drawRect(self._region.adjusted(1, 1, -1, -1))


class _Pill(QPushButton):
    """保留原生按钮交互，图文间距不随平台样式变化。"""

    def __init__(self, parent, text, primary=False):
        super().__init__(text, parent)
        self.setProperty("class", "primary" if primary else "secondary")
        self.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.setCursor(Qt.PointingHandCursor)
        self.ensurePolished()
        m = T.GEMINI_METRICS
        width = self.fontMetrics().horizontalAdvance(text) + m["iconSize"] + m["iconGap"] + 2 * m["buttonPadding"]
        self.setFixedSize(width if text else m["control"], m["control"])

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.icon, option.text = QIcon(), ""
        with QPainter(self) as painter:
            self.style().drawControl(QStyle.CE_PushButton, option, painter, self)
            m = T.GEMINI_METRICS
            size = m["iconSize"]
            inset = (self.height() - size) // 2
            icon = QRect(m["buttonPadding"] if self.text() else inset, inset, size, size)
            if not self.text() and not self.isChecked():
                # 同一枚方向箭头在纵向时朝下。
                painter.translate(self.width(), 0)
                painter.rotate(90)
            self.icon().paint(painter, icon, Qt.AlignCenter, QIcon.Normal if self.isEnabled() else QIcon.Disabled)
            if self.text():
                label = self.rect().adjusted(icon.right() + 1 + m["iconGap"], 0, -m["buttonPadding"], 0)
                painter.setPen(option.palette.buttonText().color())
                painter.drawText(label, Qt.AlignCenter, self.text())


class LongShotBar(QWidget):
    """选区旁的拼接预览和控制卡。"""
    finished = Signal()
    cancelled = Signal()
    toggled = Signal()

    def __init__(self):
        super().__init__(
            None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("长截图")
        self.setObjectName("LongShotBar")
        layout = QVBoxLayout(self)
        margin = T.SPACE_4 + T.SPACE_1
        layout.setContentsMargins(margin, margin - T.SHADOW_OFFSET, margin, margin + T.SHADOW_OFFSET)
        layout.setSpacing(T.SPACE_3)
        self._preview = QLabel()
        self._preview.setObjectName("LongShotPreview")
        self._preview.setAlignment(Qt.AlignCenter)
        self._preview.setFixedHeight(T.LONGSHOT_PREVIEW_HEIGHT)
        self._preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        layout.addWidget(self._preview)
        status = QHBoxLayout()
        self._status = QLabel("向下滚动开始拼接")
        self._size = QLabel()
        self._size.setObjectName("LongShotSize")
        self._size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        status.addWidget(self._status, 1)
        status.addWidget(self._size)
        layout.addLayout(status)

        self.direction = _Pill(self, "")
        self.direction.setCheckable(True)
        self.direction.toggled.connect(self._update_direction)
        self.mode = _Pill(self, "自动滚动")
        self.mode.setCheckable(True)
        self.mode.toggled.connect(self._update_mode)
        self._toggle = _Pill(self, "暂停")
        self._toggle.clicked.connect(self.toggled.emit)
        self._cancel = _Pill(self, "取消")
        self._cancel.setToolTip("取消 (Esc)")
        self._cancel.clicked.connect(self.cancelled.emit)
        self._finish_button = _Pill(self, "完成", primary=True)
        self._finish_button.setToolTip("完成 (Enter)")
        self._finish_button.clicked.connect(self.finished.emit)
        self._finish_button.setEnabled(False)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(T.SPACE_2)
        for group in ((self.direction, self.mode, self._toggle), (self._cancel, self._finish_button)):
            row = QHBoxLayout()
            row.setSpacing(T.SPACE_2)
            for button in group:
                row.addWidget(button)
            self._actions.addLayout(row)
        layout.addLayout(self._actions)
        self._wide_width = self._actions.sizeHint().width() + 2 * margin
        self._compact_width = self._actions.itemAt(0).sizeHint().width() + 2 * margin
        self.setFixedWidth(self._wide_width)
        self._update_direction(False)
        self._toggle.setToolTip("暂停 (Space)")
        self._toggle_icon = "stop"
        subscribe_theme(self._refresh_icons)
        QApplication.instance().installEventFilter(self)

    def _refresh_icons(self, mode):
        self._theme = mode
        self._ink = T.GEMINI[mode]["text"]
        self.direction.setIcon(tinted_icon("arrow-right", self._ink))
        self._update_mode(self.mode.isChecked())
        self._toggle.setIcon(tinted_icon(self._toggle_icon, self._ink))
        self._cancel.setIcon(tinted_icon("x", self._ink))
        self._finish_button.setIcon(tinted_icon("check", T.GEMINI_METRICS["white"]))
        self.update()

    def _update_mode(self, automatic):
        self.mode.setText("手动滚动" if automatic else "自动滚动")
        self.mode.setToolTip("切换为手动滚动" if automatic else "开启自动滚动")
        self.mode.setIcon(tinted_icon("mouse" if automatic else "longshot", self._ink))

    def _update_direction(self, horizontal):
        self.direction.setAccessibleName("横向" if horizontal else "纵向")
        self.direction.setToolTip("横向，点击切换为纵向" if horizontal else "纵向，点击切换为横向")

    def paintEvent(self, event):
        rect = QRectF(self.rect()).adjusted(T.SPACE_1, T.SPACE_1, -T.SPACE_1, -T.SPACE_1)
        radius = T.OVERLAY_RADIUS
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            layers = T.FLOAT_PANEL_SHADOW_ALPHAS[self._theme]
            for i, alpha in enumerate(layers):
                spread = len(layers) - i
                painter.setBrush(QColor(*T.CAPTURE_BACKGROUND, alpha))
                painter.drawRoundedRect(rect.adjusted(-spread, -spread, spread, spread),
                                        radius + spread, radius + spread)
            painter.setBrush(QColor(T.GEMINI[self._theme]["canvas"]))
            painter.drawRoundedRect(rect.translated(0, -T.SHADOW_OFFSET), radius, radius)

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.KeyPress or not isinstance(watched, QWidget)
                or watched.window() is not self or QApplication.activePopupWidget() is not None):
            return False
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
        elif event.modifiers() & ~Qt.KeypadModifier:
            return False
        elif event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                button = self._toggle if event.key() == Qt.Key_Space else self._finish_button
                button.click()
        else:
            return False
        return True

    def place_near(self, region, available):
        """优先放在采集区外；空间不足时选遮挡面积最小的位置。"""
        gap = T.SPACE_3
        side = max(region.left() - available.left(), available.right() - region.right()) - gap
        vertical = max(region.top() - available.top(), available.bottom() - region.bottom()) - gap
        width = min(self._wide_width, available.width())
        # 两侧只剩窄缝时，分行可避免遮住正文和滚轮目标。
        if self._compact_width <= side < width and vertical < self.height():
            width = side
        narrow = width < self._wide_width
        self._actions.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
        self._size.setVisible(not narrow)
        layout = self.layout()
        tight = width < self._compact_width
        self._actions.itemAt(0).setSpacing(T.SPACE_1 if tight else T.SPACE_2)
        margin = (T.OVERLAY_PAD if tight else T.SPACE_4) + T.SPACE_1
        margins = layout.contentsMargins()
        layout.setContentsMargins(margin, margins.top(), margin, margins.bottom())
        # 换行后 Qt 会延迟更新最小高度。先排好按钮和状态行，只让预览让出不足的高度。
        layout.activate()
        controls = layout.sizeHint().height() - self._preview.height()
        self._preview.setFixedHeight(min(T.LONGSHOT_PREVIEW_HEIGHT, max(0, available.height() - controls)))
        self.setFixedSize(width, controls + self._preview.height())
        layout.activate()
        w, h = self.width(), self.height()
        candidates = (
            QPoint(region.right() + gap, region.center().y() - h // 2),
            QPoint(region.left() - w - gap, region.center().y() - h // 2),
            QPoint(region.center().x() - w // 2, region.top() - h - gap),
            QPoint(region.center().x() - w // 2, region.bottom() + gap),
        )
        positions = [QPoint(max(available.left(), min(point.x(), available.right() - w + 1)),
                            max(available.top(), min(point.y(), available.bottom() - h + 1)))
                     for point in candidates]
        def overlap(point):
            rect = QRect(point, self.size()).intersected(region)
            return rect.width() * rect.height()
        self.move(min(positions, key=overlap))

    def exclude_from_capture(self) -> bool:
        """让控制条保持可点击，同时从桌面截图中排除（Windows 10 2004+）。"""
        return _exclude_window(self)

    def set_status(self, text: str):
        self._status.setText(text)
        self._status.setToolTip("")

    def show_recovery(self):
        automatic = self.mode.isChecked()
        text = "待对齐，往回慢滚后自动续滚" if automatic else "待对齐，已保留当前内容。往回慢滚"
        if not automatic and self._status.fontMetrics().horizontalAdvance(text) > self._status.width():
            text = "待对齐，已保留。请往回慢滚"
        self._status.setText(text)
        hint = "当前内容已保留。请往回慢滚或拖动滚动条退回已采集处。"
        if automatic:
            hint += "对齐后，鼠标仍在原选区且窗口未变时会自动续滚。"
        self._status.setToolTip(hint + "对齐后可用滚轮小步滚动，仍无法拼接请扩大选区重截。")

    def set_running(self, running, started=True):
        text = "暂停" if running else ("继续" if started else "开始")
        self._toggle.setText(text)
        self._toggle.setToolTip(f"{text} (Space)")
        self._toggle_icon = "stop" if running else "arrow-right"
        self._toggle.setIcon(tinted_icon(self._toggle_icon, self._ink))
        self._finish_button.setEnabled(started)

    def lock_capture(self, message):
        self.set_status(message)
        self._toggle.setText("已停")
        self._toggle.setToolTip(message)
        self._toggle_icon = "stop"
        self._toggle.setIcon(tinted_icon(self._toggle_icon, self._ink))
        self._finish_button.setEnabled(True)
        for button in (self._toggle, self.mode, self.direction):
            button.setEnabled(False)

    def set_finalizing(self):
        self.set_status("正在生成长截图…")
        self.setEnabled(False)

    def set_preview(self, pixmap, viewport, horizontal=False, viewport_start=None):
        self._size.setText(f"{pixmap.width()} × {pixmap.height()} px")
        self._preview.setToolTip(self._size.text())
        self.layout().activate()
        length = pixmap.width() if horizontal else pixmap.height()
        span = min(length, viewport.width() if horizontal else viewport.height())
        start = length - span if viewport_start is None else viewport_start
        # 先快速缩至目标的两倍，限制平滑采样的开销，避免每次遍历整张长图。
        dpr = self._preview.devicePixelRatioF()
        target = self._preview.size() * dpr
        if pixmap.width() > 2 * target.width() or pixmap.height() > 2 * target.height():
            pixmap = pixmap.scaled(target * 2, Qt.KeepAspectRatio, Qt.FastTransformation)
        preview = pixmap.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        preview.setDevicePixelRatio(dpr)
        with QPainter(preview) as painter:
            painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), 1))
            rect = QRectF(QPointF(), preview.deviceIndependentSize())
            if horizontal:
                rect.setLeft(start * rect.width() / length)
                rect.setWidth(span * preview.width() / (length * dpr))
            else:
                rect.setTop(start * rect.height() / length)
                rect.setHeight(span * preview.height() / (length * dpr))
            painter.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        self._preview.setPixmap(preview)

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.cancelled.emit()
        super().closeEvent(event)


def _reference_bands(capture, region, physical_rect):
    # 只在同一屏的原生像素中扩展，跨屏选区仍沿用原有的逐屏拼接。
    parts = capture._parts(region, physical_rect)
    bands = {}
    if len(parts) == 1:
        screen, local, _ = parts[0]
        for horizontal, span in ((False, local.height()), (True, local.width())):
            if span > 512:
                continue
            margin = min(span, 216)
            x, y = (margin, 0) if horizontal else (0, margin)
            area = local.adjusted(-x, -y, x, y).intersected(screen.pixmap.rect())
            if area != local:
                bands[horizontal] = (area.translated(screen.physical_origin),
                                     local.translated(-area.topLeft()), screen.pixmap.copy(area))
    return bands


class ImageStitcher:
    """增量拼接器。feed(QPixmap) -> 是否成功拼接。"""

    def __init__(self, horizontal=False):
        self._stitched: QPixmap | None = None
        self._last_input: QPixmap | None = None
        self._horizontal = horizontal
        self._preserve_tail = False
        self._viewport_end = 0
        self._header = self._footer = 0

    def history_position(self, sample, inner, motion=None):
        """两份参考都无法定位时，只查远处历史，并核对选区两侧已保存的正文。"""
        height = inner.width() if self._horizontal else inner.height()
        if max(self.viewport_start, self.height - height - self.viewport_start) < height:
            return None
        top = inner.x() if self._horizontal else inner.y()
        if self._horizontal:
            sample = sample.transformed(QTransform().rotate(90))
        pm = sample.copy(0, top, sample.width(), height)
        end = _find_viewport_end(self._stitched, pm, header=self._header, footer=self._footer)
        if not end:
            return None
        start = end - height
        if abs(start - self.viewport_start) < height:
            return None
        lo, hi = motion.bounds if motion else (0, sample.height())
        before = min(top - lo, max(0, start - self._header))
        after = min(hi - top - height, max(0, self.height - end - self._footer))
        for y, row, n in ((start - before, top - before, before), (end, top + height, after)):
            if n and self._stitched.copy(0, y, pm.width(), n).toImage() != sample.copy(0, row, pm.width(), n).toImage():
                return None
        return start, self._header, self._footer

    def relocate(self, pm: QPixmap) -> bool:
        """恢复定位只移动视口，绝不执行普通反向滚动的裁尾。"""
        return self.feed(pm, recover=True)

    @property
    def viewport_start(self):
        return max(0, self._viewport_end - self._last_input.height())

    def feed(self, pm: QPixmap, reverse=False, *, shift=None, position=None, recover=False) -> bool:
        if self._horizontal:
            pm = pm.transformed(QTransform().rotate(90))
        if self._stitched is None:
            self._stitched = pm.copy(0, 0, pm.width(), min(pm.height(), MAX_STITCH_LENGTH))
            self._last_input = QPixmap(pm)
            self._viewport_end = self._stitched.height()
            return True
        if pm.width() != self._stitched.width() or pm.devicePixelRatio() != self._stitched.devicePixelRatio():
            return False
        exact_history = shift is not None or self._preserve_tail or recover or reverse
        check_history = position is not None or exact_history
        header, footer = self._header, self._footer
        if shift is not None:
            if not 0 < shift <= pm.height() - header - footer:
                return False
            position = self.viewport_start + shift, header, footer
        if position is None:
            if not recover and pm.toImage() == self._last_input.toImage():
                return False
            if reverse or recover or self._preserve_tail:
                end = _find_viewport_end(self._stitched, pm, header=header, footer=footer)
                if end:
                    position = end - pm.height(), header, footer
                elif reverse or recover:
                    return False
        if position is None:
            # 保尾时，历史末端不一定是最近的视口。
            source = self._last_input if self._preserve_tail else self._stitched
            cut = find_overlap(source, pm, header=header, footer=footer)
            if cut <= 0 and not self._preserve_tail:
                cut, header, footer = find_shift(self._last_input, pm)
            if cut <= header or cut >= pm.height() - footer:
                return False
            position = self._viewport_end - footer - cut, header, footer
        start, header, footer = position
        end = start + pm.height()
        rows = pm.height() - header - footer
        saved = self.height - header - footer
        if start < 0 or start > saved:
            return False
        # 已定位帧必须与历史交集相符。未越过历史末尾时只更新视口，普通反向才裁尾。
        overlap = min(rows, saved - start)
        if overlap and check_history:
            history = self._stitched.copy(0, start + header, pm.width(), overlap)
            current = pm.copy(0, header, pm.width(), overlap)
            if history.toImage() != current.toImage():
                if exact_history or end <= self.height or not history_agrees(history, current):
                    return False
        if end <= self.height:
            if reverse and not (self._preserve_tail or recover):
                if end >= self.height:
                    return False
                self._stitched = self._stitched.copy(0, 0, pm.width(), end)
                if footer:
                    strip = pm.copy(0, pm.height() - footer, pm.width(), footer)
                    with QPainter(self._stitched) as painter:
                        painter.drawPixmap(QPointF(0, (end - footer) / pm.devicePixelRatio()), strip)
            self._viewport_end = end
            self._last_input = QPixmap(pm)
            self._preserve_tail |= recover or end < self.height
            return True
        cut = header + overlap
        dpr = pm.devicePixelRatio() or 1.0
        bottom = pm.copy(0, cut, pm.width(), pm.height() - cut)
        w = self._stitched.width()
        # 底栏在每帧同一位置：先去掉结果末尾的旧底栏，再接上新内容和新底栏。
        kept = self._stitched.height() - footer
        remaining = MAX_STITCH_LENGTH - kept
        if remaining <= 0:
            return False
        bottom = bottom.copy(0, 0, w, min(bottom.height(), remaining))
        h = kept + bottom.height()
        out = QPixmap(w, h)
        if out.isNull():
            return False
        out.setDevicePixelRatio(dpr)
        with QPainter(out) as p:
            p.drawPixmap(QPointF(0, 0), self._stitched, QRect(0, 0, w, kept))
            p.drawPixmap(QPointF(0, kept / dpr), bottom)
        self._stitched = out
        self._header, self._footer = header, footer
        self._last_input = QPixmap(pm)
        self._viewport_end = h
        self._preserve_tail = False
        return True

    @property
    def result(self) -> QPixmap | None:
        if self._stitched is not None and self._horizontal:
            return self._stitched.transformed(QTransform().rotate(-90))
        return self._stitched

    @property
    def height(self) -> int:
        return self._stitched.height() if self._stitched else 0


class _Witness(NamedTuple):
    """只保留一个不同位置。未证实的中间帧不能直接当成已知坐标。"""

    sample: QPixmap
    position: int | None
    motion: Motion | None = None


class _Ambiguity(NamedTuple):
    sample: QPixmap
    positions: tuple[int, ...]
    motion: Motion


class LongShotFlow(QObject):
    """框选、人工/自动采集、暂停与结果交付由同一会话持有。"""
    controlsShown = Signal()
    closed = Signal()

    def __init__(self, app: QApplication, on_done):
        super().__init__(app)
        self._app = app
        self._on_done = on_done
        self._win = None
        self._bar = None
        self._masks = []
        self._manager = ScreenManager.instance()
        self._manager.changed.connect(self._screens_changed)
        self._layout_changed = False
        self._hook = None
        self._stitcher = ImageStitcher()
        self._region = QRect()
        self.region_pixels = None
        self._screen_region = QRect()
        self._shot = None
        self._last_frame = None
        self._bands = {}
        self._reference = None
        self._ambiguity = self._witness = None
        self._running = False
        self._recovering = False
        self._started = False
        self._horizontal = False
        self._reverse = False
        self._accum = 0
        self._samples = 0
        self._matched = False
        self._saw_change = False
        self._candidate = None
        self._attempted_frame = None
        self._sample_deadline = 0.0
        self._scroll_target = 0
        self._auto_multiplier = 1
        self._auto_pending = False
        self._auto_corrected = False
        self._preparing_base = False
        self._has_increment = False
        self._sample_timer = QTimer(self)
        self._sample_timer.setInterval(50)
        self._sample_timer.timeout.connect(self._sample_frame)
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(650)
        self._auto_timer.timeout.connect(self._auto_tick)
        self._ack_timer = QTimer(self)
        self._ack_timer.setSingleShot(True)
        self._ack_timer.setInterval(1000)
        self._ack_timer.timeout.connect(self._injection_timeout)

    @property
    def is_active(self):
        return self._win is not None or self._bar is not None

    @property
    def region(self):
        return QRect(self._region)

    def start(self):
        if self._win is not None or self._bar is not None:
            return
        self._reset_session()
        from .overlay import ScreenShotWindow
        try:
            self._shot = capture_virtual_desktop()
        except (OSError, RuntimeError) as exc:
            logging.exception("长截图启动失败")
            show_message(None, "无法开始长截图", "无法读取屏幕，请检查显示设置后重试。" if isinstance(exc, OSError) else str(exc))
            return
        self._win = ScreenShotWindow(self._shot)
        self._win.regionSelected.connect(self._on_region)
        self._win.cancelled.connect(self._cleanup)
        self._win.show()

    def start_region(self, capture, rect, physical_rect=None):
        """沿用截图会话已确认的选区和原始快照。"""
        if self._win is not None or self._bar is not None:
            return
        self._reset_session()
        self._begin_region(capture, rect, physical_rect)

    def _reset_session(self):
        self._stitcher = ImageStitcher()
        self._accum = 0
        self._started = False
        self._running = False
        self._recovering = False
        self._scroll_target = 0
        self._auto_multiplier = 1
        self._auto_pending = False
        self._auto_corrected = False
        self._has_increment = False
        self._layout_changed = False

    def _on_region(self, rect):
        window, self._win = self._win, None
        capture = window.capture
        physical_rect = window.selection_pixels
        window.close()
        self._begin_region(capture, rect, physical_rect)

    def _begin_region(self, capture, rect, physical_rect):
        self._region = QRect(rect)
        self._screen_region = QRect(rect)
        self.region_pixels = physical_rect
        # 首帧沿用框选前快照，避免桌面合成器尚未移除覆盖层。
        self._last_frame = capture.crop(self._region, self.region_pixels)
        self._bands = _reference_bands(capture, rect, physical_rect)
        self._shot = None
        self._bar = LongShotBar()
        self._bar.direction.setEnabled(False)
        self._bar.finished.connect(self._finish)
        self._bar.cancelled.connect(self._cleanup)
        self._bar.toggled.connect(self._toggle_capture)
        self._bar.mode.clicked.connect(self._switch_mode)
        self._bar.direction.clicked.connect(self._switch_direction)
        self._masks = [_LongShotMask(screen, self._region) for screen in self._manager.screens]
        for mask in self._masks:
            mask.show()
        self._bar.show()
        if (_IS_WIN and QApplication.platformName() == "windows"
                and (not self._bar.exclude_from_capture()
                     or not all(_exclude_window(mask) for mask in self._masks))):
            show_message(self._bar, "无法开始长截图", "无法隐藏长截图控制条，请检查系统版本是否支持长截图。")
            self._cleanup()
            return
        self._position_bar()
        from .wheelhook import WheelHook
        self._hook = WheelHook()
        if not self._hook.start():
            show_message(self._bar, "无法开始长截图", "无法响应鼠标滚轮，请重新开始长截图。")
            self._cleanup()
            return
        self._hook.wheel.connect(self._on_wheel, Qt.QueuedConnection)
        self._hook.horizontalWheel.connect(self._on_horizontal_wheel, Qt.QueuedConnection)
        self._hook.injectedWheel.connect(self._on_injected_wheel, Qt.QueuedConnection)
        # 交回事件循环，让框选窗口完成关闭后再开放首帧交付。
        QTimer.singleShot(0, self._bar, lambda bar=self._bar: self._start_manual(bar))
        self.controlsShown.emit()

    def _start_manual(self, bar):
        if self._bar is bar and not self._started:
            self._resume()

    def _seed(self, horizontal):
        self._ambiguity = self._witness = None
        self._candidate = self._attempted_frame = None
        self._horizontal = horizontal
        self._accum = 0
        self._reverse = False
        self._stitcher = ImageStitcher(horizontal)
        self._sample_area, self._inner, self._reference = self._bands.get(horizontal, (None, None, None))
        self._sample_timer.setInterval(16 if self._reference is not None else 50)
        self._stitcher.feed(self._last_frame)
        self._bar.set_preview(self._stitcher.result, self._last_frame, horizontal)
        self._started = True

    def _switch_direction(self, horizontal):
        self._seed(horizontal)
        if self._stitcher.height >= MAX_STITCH_LENGTH:
            self._stop_at_limit()
        elif self._running:
            self._show_manual_hint()

    def _show_manual_hint(self):
        action = "继续拼接" if self._has_increment else "开始拼接"
        direction = "向右" if self._horizontal else "向下"
        self._bar.set_status(f"{direction}滚动{action}")

    def _switch_mode(self, automatic):
        if self._running and not automatic:
            self._pause("已暂停")
        self._resume()

    def _toggle_capture(self):
        if self._running:
            self._pause("已暂停")
        else:
            self._resume()

    def _resume(self):
        if self._layout_changed or (self._started and self._stitcher.height >= MAX_STITCH_LENGTH):
            return
        if not self._started:
            self._seed(self._bar.direction.isChecked())
        self._running = True
        self._bar.set_running(True)
        self._bar.direction.setEnabled(not (self._bar.mode.isChecked() or self._has_increment or self._recovering))
        if self._stitcher.height >= MAX_STITCH_LENGTH:
            self._stop_at_limit()
            return
        if self._recovering:
            self._candidate = None
            self._attempted_frame = None
            self._sample_deadline = monotonic() + 1.0
            self._bar.show_recovery()
            self._sample_timer.start()
            return
        if self._bar.mode.isChecked():
            self._start_auto()
        else:
            self._show_manual_hint()

    def _start_auto(self):
        # 只把鼠标移入选区一次；用户移出选区即暂停，避免滚动其他窗口。
        candidates = [self._screen_region.center(), self._screen_region.bottomLeft() + QPointF(12, -12).toPoint(),
                      self._screen_region.topLeft() + QPointF(12, 12).toPoint()]
        target = next((point for point in candidates if self._screen_region.contains(point)
                       and not self._bar.geometry().contains(point)), None)
        if target is None:
            self._pause("请重新选择更大的区域")
            return
        QCursor.setPos(target)
        for mask in self._masks:
            mask.hide()
        try:
            self._scroll_target = _focus_scroll_target(self._mask_hwnd(), self._scroll_target)
        except OSError:
            logging.exception("无法激活滚动窗口")
            self._pause("无法激活窗口，请手动滚动")
            return
        finally:
            for mask in self._masks:
                mask.show()
            self._bar.raise_()
        if not self._has_increment and not self._sample_timer.isActive():
            # 激活窗口后等画面稳定，再和框选首帧比较。暂停会停止采样，不能据此判定页面未滚动。
            self._preparing_base = True
            self._candidate = None
            self._samples = 0
            self._sample_deadline = monotonic() + 1.0
            self._bar.set_status("正在准备截取…")
            self._sample_timer.start()
        else:
            self._bar.set_status("正在自动滚动")
            self._auto_timer.start()

    def _stop_sampling(self):
        self._running = False
        self._auto_pending = False
        self._auto_corrected = False
        self._accum = 0
        self._hook.cancel_scroll()
        self._ack_timer.stop()
        self._preparing_base = False
        self._sample_timer.stop()
        self._auto_timer.stop()

    def _pause(self, message):
        self._stop_sampling()
        self._bar.set_running(False)
        if not message.startswith("已暂停"):
            message = f"已暂停：{message}"
        self._bar.set_status(message)

    def _position_bar(self):
        screen = self._manager.screen_at(self._screen_region.center()) or self._app.primaryScreen()
        self._bar.place_near(self._screen_region, screen.availableGeometry())

    def _grab(self):
        return self._manager.capture_region(self._region, self._sample_area or self.region_pixels)

    def _selected(self, sample):
        return sample.copy(self._inner) if self._reference is not None else sample

    def _motions(self, previous, current):
        if self._horizontal:
            rotate = QTransform().rotate(90)
            return context_matches(previous.transformed(rotate), current.transformed(rotate),
                                   self._inner.x(), self._inner.width())
        return context_matches(previous, current, self._inner.y(), self._inner.height())

    def _agrees(self, previous, delta, motion):
        if self._horizontal:
            rotate = QTransform().rotate(90)
            return context_agrees(previous.transformed(rotate), self._candidate.transformed(rotate),
                                  self._inner.x(), self._inner.width(), delta, motion)
        return context_agrees(previous, self._candidate, self._inner.y(), self._inner.height(), delta, motion)

    def _reference_changed(self, sample):
        if sample.toImage() == self._reference.toImage():
            return False
        matches = self._motions(self._reference, sample)
        return not matches or any(m.delta for m in matches)

    def _compatible(self, position, motion):
        """只要另一条路径仍与全部已知交集相容，就不能靠它离开提名范围来解除歧义。"""
        if position < 0 or not self._agrees(self._reference, position - self._stitcher.viewport_start, motion):
            return False
        witness = self._witness
        return (not witness or witness.position is None
                or self._agrees(witness.sample, position - witness.position, witness.motion))

    def _check_ambiguity(self, position):
        pending = self._ambiguity
        if len(pending.positions) > 1:
            links = self._motions(pending.sample, self._candidate)
            if not links:
                return None
            for edge in links:
                for origin in pending.positions:
                    other = origin + edge.delta
                    if other != position and self._compatible(other, pending.motion):
                        return None
        # 补采可以排除原先的位置，但旧样本始终只作核对，不作为写图来源。
        return tuple(x for x in pending.positions if self._agrees(pending.sample, position - x, pending.motion))

    def _position(self):
        """先核对两个来源指向的绝对位置，短交叠只能提出异议。"""
        start = self._stitcher.viewport_start
        matches = self._motions(self._reference, self._candidate)
        witness = self._witness
        if witness:
            links = self._motions(witness.sample, self._candidate)
            if witness.position is None and any(edge.delta == 0 for edge in links):
                return None
            via = {witness.position + m.delta for m in links} if witness.position is not None else set()
            if self._recovering and not matches:
                history = self._stitcher.history_position(self._candidate, self._inner, witness.motion)
                if not history or (links and history[0] not in via):
                    return None
                if witness.position is not None:
                    if not self._agrees(self._reference, history[0] - start, witness.motion):
                        return None
                    if not self._agrees(witness.sample, history[0] - witness.position, witness.motion):
                        return None
                return history, witness.motion
            if witness.position is not None:
                # 旧样本只能用交集否决候选。与旧样本没有交集的远处位置仍可解释上一帧。
                matches = [m for m in matches
                           if self._agrees(witness.sample, start + m.delta - witness.position, witness.motion)]
                direct = {start + m.delta for m in matches}
                others = {y for y in via - direct if y >= 0 and self._agrees(self._reference, y - start, witness.motion)}
                if others:
                    if not self._ambiguity and direct:
                        self._ambiguity = _Ambiguity(self._candidate, tuple(direct | others), witness.motion)
                    return None
        pending = self._ambiguity
        if pending and len(pending.positions) == 1:
            matches = [m for m in matches
                       if self._agrees(pending.sample, start + m.delta - pending.positions[0], pending.motion)]
        if len(matches) != 1:
            if len(matches) > 1 and not pending:
                self._ambiguity = _Ambiguity(self._candidate, tuple(start + m.delta for m in matches), matches[0])
            return None
        m = matches[0]
        if abs(m.delta) > m.overlap:
            # 大幅回退必须由已存正文独立定位，不能按几个框外重复行移动视口。
            if (m.delta < 0 and self._recovering) or self._stitcher._preserve_tail:
                history = self._stitcher.history_position(self._candidate, self._inner, m)
                if history and history[0] == start + m.delta:
                    return history, m
            return None
        if m.delta == 0 and not self._recovering:
            return None
        if m.delta > 0 and witness and witness.position is not None:
            # 远处的副本可能只与上一帧交叠一行，不足以提名，仍按新帧首尾的周期核对。
            position = start + m.delta
            period = position - witness.position
            if (0 < period < m.overlap + m.delta and position in via
                    and self._agrees(self._candidate, period, m) and self._compatible(position + period, m)):
                if not pending:
                    self._ambiguity = _Ambiguity(self._candidate, (position, position + period), m)
                return None
        return (start + m.delta, m.header, m.footer), m

    def _enter_recovery(self):
        self._recovering = True
        self._attempted_frame = self._candidate
        self._auto_pending = False
        self._hook.cancel_scroll()
        self._ack_timer.stop()
        self._auto_timer.stop()
        # 滚动条拖动不会触发滚轮钩子；恢复期间仍采样，回到历史位置即可自动定位。
        self._sample_timer.start()
        self._bar.show_recovery()

    def _recover_frame(self, frame):
        if not self._append_frame(frame):
            return False
        if not self._running:
            return True
        self._recovering = False
        self._last_frame = frame
        self._matched = True
        self._sample_timer.stop()
        self._bar.set_status("已对齐，可继续滚动")
        if self._bar.mode.isChecked():
            point = self._manager.cursor_position()
            if not self._screen_region.contains(point) or self._bar.geometry().contains(point):
                self._pause("已对齐，鼠标已移出选区")
                return True
            try:
                _check_scroll_target(self._scroll_target, self._mask_hwnd())
            except OSError:
                self._pause("窗口已变化，请返回原窗口")
                return True
            self._bar.set_status("已对齐，正在自动滚动")
            self._auto_timer.start()
        return True

    def _mask_hwnd(self, point=None):
        if point is None:
            point = self._manager.cursor_position()
        return next((int(mask.winId()) for mask in self._masks if mask.geometry().contains(point)), 0)

    def _selection_probe(self):
        # 点“继续”时鼠标在按钮上，必须从未被控制条挡住的选区内找原窗口。
        point = self._screen_region.center()
        if self._bar.geometry().contains(point):
            visible = QRegion(self._screen_region) - QRegion(self._bar.geometry())
            if visible.isEmpty():
                raise OSError("控制条遮住了选区")
            point = max(visible, key=lambda rect: rect.width() * rect.height()).center()
        elif self.region_pixels is not None:
            return _WindowProbe(self._mask_hwnd(point), self.region_pixels.center())
        screen = self._manager.screen_at(point)
        if screen is None or not screen.geometry().contains(point):
            raise OSError("无法确认选区所在屏幕")
        pixel = self._manager.logical_to_physical(point, screen)
        return _WindowProbe(self._mask_hwnd(point), pixel)

    def _screens_changed(self):
        if self._bar is None or self._hook is None:
            return
        # 已拼接帧依赖原来的物理尺寸；布局变化后只能交付旧结果或重新框选。
        if not self._started:
            self._seed(self._bar.direction.isChecked())
        self._layout_changed = True
        self._ambiguity = self._witness = self._reference = self._candidate = self._attempted_frame = None
        self._bands.clear()
        self._stop_sampling()
        self._bar.lock_capture("屏幕已变，请完成或重截")
        for mask in self._masks:
            mask.close()
        self._masks = []
        self._position_bar()

    def _on_wheel(self, delta):
        if self._horizontal:
            if QApplication.keyboardModifiers() & Qt.ShiftModifier:
                self._queue_sample(delta)
        else:
            self._queue_sample(delta)

    def _on_horizontal_wheel(self, delta):
        if self._horizontal:
            self._queue_sample(-delta)

    def _queue_sample(self, delta):
        if self._bar is None or not self._running or self._preparing_base:
            return  # 已排队的钩子信号可能在暂停或清理后才到达。
        point = self._manager.cursor_position()
        if not self._screen_region.contains(point) or self._bar.geometry().contains(point):
            return
        if _IS_WIN and QApplication.platformName() == "windows":
            try:
                if self._scroll_target:
                    controls = int(self._bar.winId()) if not self._bar.mode.isChecked() else 0
                    _check_scroll_target(self._scroll_target, self._mask_hwnd(), controls)
                else:
                    _, self._scroll_target = _scroll_window(_WindowProbe(self._mask_hwnd()))
            except OSError:
                self._pause("窗口已变化，请返回原窗口")
                return
        self._accum += delta
        # 高精度滚轮的半格也可能已滚过大半个短框。
        if abs(self._accum) < 120 and self._reference is None:
            return
        self._begin_sampling(self._accum > 0)

    def _begin_sampling(self, reverse):
        self._bar.direction.setEnabled(False)
        self._reverse = reverse
        self._accum = 0
        self._samples = 0
        self._matched = False
        self._saw_change = False
        self._sample_deadline = monotonic() + 1.0
        self._attempted_frame = None
        if not self._sample_timer.isActive():
            self._candidate = None
            self._sample_timer.start()

    def _can_scroll(self):
        if (not self._running or self._layout_changed or self._recovering or self._auto_pending
                or self._sample_timer.isActive() or not self._bar.mode.isChecked()):
            return False
        point = self._manager.cursor_position()
        if self._bar.geometry().contains(point):
            self._pause("已暂停")
            return False
        if not self._screen_region.contains(point):
            self._pause("鼠标已移出选区")
            return False
        _check_scroll_target(self._scroll_target, self._mask_hwnd())
        return True

    def _auto_tick(self):
        bar = self._bar
        try:
            if not self._can_scroll():
                return
            # 读屏会同步刷新布局，期间也可能结束会话。发轮前再查一次当前目标和指针。
            if self._reference is not None:
                session = self._stitcher, self._scroll_target
                sample = self._grab()
                if self._bar is not bar or session != (self._stitcher, self._scroll_target) or not self._can_scroll():
                    return
                if sample.size() != self._reference.size() or sample.devicePixelRatio() != self._reference.devicePixelRatio():
                    self._screens_changed()
                    return
                changed = (self._selected(sample).toImage() != self._last_frame.toImage()
                           or self._reference_changed(sample))
                if not self._can_scroll():
                    return
                if changed:
                    self._begin_sampling(False)
                    self._sample_frame(sample)
                    return
            self._auto_pending = True
            tag = self._hook.expect_scroll(120 if self._horizontal else -120, self._horizontal)
            _send_scroll(self._horizontal, self._auto_multiplier, tag)
            self._ack_timer.start()
        except (OSError, RuntimeError):
            if self._bar is bar and self._running:
                logging.exception("自动滚动失败")
                self._pause("滚动失败，请改为手动滚动")
            return

    def _on_injected_wheel(self, delta):
        if not self._running or not self._auto_pending:
            return
        self._auto_pending = False
        self._ack_timer.stop()
        desired = 120 if self._horizontal else -120
        if delta == desired:
            self._auto_corrected = False
            self._queue_sample(-120)
        elif delta == -desired and not self._auto_corrected:
            self._auto_multiplier *= -1
            self._auto_corrected = True
            self._auto_tick()
        else:
            self._pause("方向不明，请改为手动滚动")

    def _injection_timeout(self):
        if self._running and self._auto_pending:
            self._pause("窗口未响应，请手动滚动")

    def _capture_target_valid(self):
        if self._scroll_target and _IS_WIN and QApplication.platformName() == "windows":
            try:
                _check_capture_target(self._scroll_target, int(self._bar.winId()), self._selection_probe)
            except OSError:
                self._pause("窗口已变化，请返回原窗口")
                return False
        return True

    def _sample_frame(self, sample=None):
        if not self._running or not self._capture_target_valid():
            return
        bar = self._bar
        session = self._stitcher, self._scroll_target, bar.mode.isChecked()
        try:
            if sample is None:
                sample = self._grab()
        except (OSError, RuntimeError):
            if self._bar is not bar or not self._running:
                return
            logging.exception("长截图截取失败")
            self._pause("截取失败，可重试或完成")
            show_message(self._bar, "长截图截取失败", "请检查屏幕设置，或重新框选区域后重试。")
            return
        # 抓屏可同步触发会话变化。先排除失效画面，不能让它参与停稳计数、参考或预览。
        if (self._bar is not bar or not self._running or self._layout_changed
                or session != (self._stitcher, self._scroll_target, bar.mode.isChecked())
                or not self._capture_target_valid()):
            return
        if self._reference is not None and sample.size() != self._reference.size():
            self._screens_changed()
            return
        frame = self._selected(sample)
        if frame.size() != self._last_frame.size() or frame.devicePixelRatio() != self._last_frame.devicePixelRatio():
            self._screens_changed()
            return
        changed = frame.toImage() != self._last_frame.toImage()
        automatic = self._bar.mode.isChecked()
        # 框外时钟或动画不应阻止自动模式确认页面已经停稳。
        stable = self._candidate is not None and frame.toImage() == self._selected(self._candidate).toImage()
        if not changed and self._reference is not None and not self._recovering:
            changed = self._reference_changed(sample)
        self._candidate = sample
        self._samples = self._samples + 1 if stable else 1
        if (automatic and not stable and changed and self._reference is not None
                and (self._preparing_base or self._recovering) and not self._ambiguity):
            # 停稳前的单次观察也可能是唯一暴露竞争位置的画面，只记录冲突，不落图。
            self._position()
        if self._preparing_base:
            if stable:
                self._preparing_base = False
                self._sample_timer.stop()
                if changed and not self._append_frame(frame):
                    self._enter_recovery()
                elif self._running:
                    self._bar.set_status("正在自动滚动")
                    self._auto_timer.start()
            elif monotonic() >= self._sample_deadline:
                self._pause("请等页面稳定后继续")
            return
        self._saw_change |= changed
        # 手动滚动连续采样；自动模式一格一格前进并等待相邻两帧稳定。
        attempted = self._attempted_frame is not None and sample.toImage() == self._attempted_frame.toImage()
        if self._recovering:
            if not attempted and (not automatic or stable):
                self._attempted_frame = sample
                if self._recover_frame(frame):
                    return
            return
        if not changed and self._saw_change and not self._matched:
            # 动画或弹性滚动回到原视口后，不再用中途失败的帧判定重叠丢失。
            self._saw_change = False
        # 短框自动滚动也要保留动画中的精确中间帧，等静止后才发下一格滚轮。
        if changed and not attempted:
            if not automatic or stable or self._reference is not None:
                self._attempted_frame = sample
                self._matched = self._append_frame(frame)
            if not self._running:
                return
        # 16ms 的两次读屏可能刚好落在同一显示帧，仍需约 50ms 静止才能结束采样。
        if automatic and stable and self._matched and (self._reference is None or self._samples >= 4):
            self._sample_timer.stop()
            return
        if monotonic() >= self._sample_deadline:
            self._sample_timer.stop()
            if self._saw_change and not self._matched:
                self._enter_recovery()
            elif automatic and not self._saw_change:
                self._pause("页面未滚动，可能已到末尾")
            elif not self._saw_change:
                self._bar.direction.setEnabled(not self._has_increment)
                self._bar.set_status("页面未滚动，可能已到末尾")

    def _append_frame(self, frame):
        before = self._stitcher.height
        reverse = self._reverse and not self._recovering
        if self._reference is None:
            if not self._stitcher.feed(frame, reverse=reverse, recover=self._recovering):
                self._bar.set_status("正在对齐拼接位置…")
                return False
            self._last_frame = frame
        else:
            position, motion = self._position() or (None, None)
            previous = self._stitcher.viewport_start
            if position and self._ambiguity:
                remaining = self._check_ambiguity(position[0])
                if not remaining:
                    return False
            if position is None or not self._stitcher.feed(frame, reverse=reverse, position=position, recover=self._recovering):
                # 冲突帧不能覆盖否决它的证据。只有位置已确认但尚有缺口时才记录新坐标。
                if not self._recovering:
                    if position and position[0] > before - position[1] - position[2]:
                        self._witness = _Witness(self._candidate, position[0], motion)
                    elif self._witness is None and not self._ambiguity:
                        self._witness = _Witness(self._candidate, None)
                return False
            if self._ambiguity:
                # 补采已确认回到全部竞争位置之前，从这里重新拼。已唯一定位的缺口保留到跨过它。
                before_all = len(remaining) > 1 and position[0] < min(remaining)
                self._ambiguity = (self._ambiguity._replace(positions=remaining)
                                   if not before_all and max(remaining) > position[0] else None)
            # 真回到历史后，先保留缺口位置，直到第一次越过历史尾端。
            if self._stitcher.height != before or not self._recovering:
                self._witness = _Witness(self._reference, previous, motion)
            self._reference = self._candidate
            self._last_frame = frame
        self._has_increment = True
        self._bands.clear()
        result = self._stitcher.result
        self._bar.set_preview(result, self._last_frame, self._horizontal, self._stitcher.viewport_start)
        if self._bar.mode.isChecked():
            self._bar.set_status("正在自动滚动")
        elif self._stitcher.height == before:
            self._bar.set_status("已对齐，可继续滚动")
        elif self._stitcher.height < before:
            self._bar.set_status("已裁剪，可继续滚动")
        else:
            self._bar.set_status("已拼接，往回滚动可裁剪")
        if self._stitcher.height >= MAX_STITCH_LENGTH:
            self._stop_at_limit()
        return True

    def _stop_at_limit(self):
        self._stop_sampling()
        self._bar.lock_capture(f"已达 {MAX_STITCH_LENGTH} px 上限，请完成")

    def _finish(self):
        if not self._started:
            return
        self._ack_timer.stop()
        self._auto_pending = False
        self._sample_timer.stop()
        self._auto_timer.stop()
        self._running = False
        self._preparing_base = False
        self._bar.set_finalizing()
        # 先让停止采集状态交回事件循环，再交付已拼接图。
        QTimer.singleShot(0, self, lambda bar=self._bar: self._deliver_result(bar))

    def _deliver_result(self, bar):
        if self._bar is not bar:
            return
        result = self._stitcher.result
        self._cleanup()
        if result is not None:
            self._on_done(result)

    def cancel(self):
        self._cleanup()

    def _cleanup(self):
        was_active = self.is_active
        self._ack_timer.stop()
        self._running = False
        self._auto_pending = False
        self._recovering = False
        self._preparing_base = False
        self._sample_timer.stop()
        self._auto_timer.stop()
        self._last_frame = None
        self._bands = {}
        self._ambiguity = self._witness = self._reference = None
        self._candidate = None
        self._attempted_frame = None
        self._shot = None
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
        if self._bar is not None:
            bar, self._bar = self._bar, None
            bar.close()
        for mask in self._masks:
            mask.close()
        self._masks = []
        if self._win is not None:
            window, self._win = self._win, None
            window.close()
        if was_active:
            self.closed.emit()


class _WindowProbe(NamedTuple):
    ignored_hwnd: int
    pixel: QPoint | None = None


def _scroll_window(probe):
    """复用吸附过滤，穿过 layered + transparent 辅助光标窗口。"""
    import ctypes
    from ctypes import wintypes
    from .snap import _win32_api, _window_at
    user32 = _win32_api()
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    if probe.pixel is None:
        point = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            raise OSError(ctypes.get_last_error(), "无法取得滚动目标位置")
        x, y = point.x, point.y
    else:
        x, y = probe.pixel.toTuple()
    target, _ = _window_at(user32, x, y, probe.ignored_hwnd)
    if not target:
        raise OSError("选区内没有可响应的滚动窗口")
    return user32, target


def _focus_scroll_target(ignored_hwnd, expected=0):
    user32, target = _scroll_window(_WindowProbe(ignored_hwnd))
    if expected and target != expected:
        raise OSError("选区中的窗口已经改变，请重新选择长截图区域")
    user32.SetForegroundWindow(target)
    foreground = user32.GetForegroundWindow()
    if foreground != target:
        raise OSError("无法激活选区内的滚动窗口")
    return target


def _check_capture_target(expected, controls_hwnd, selection_probe):
    """控制条在前台时，只有选区下方仍是原窗口才允许采样。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    target = user32.GetForegroundWindow()
    if target == controls_hwnd:
        _, target = _scroll_window(selection_probe())
    if target != expected:
        raise OSError("滚动目标窗口已变化")


def _check_scroll_target(expected, ignored_hwnd, controls_hwnd=0):
    user32, target = _scroll_window(_WindowProbe(ignored_hwnd))
    foreground = user32.GetForegroundWindow()
    if target != expected or foreground not in (expected, controls_hwnd):
        raise OSError("滚动目标或前台窗口已改变，自动滚动已停止；请返回原窗口后继续")


def _send_scroll(horizontal, multiplier=1, extra_info=0):
    """只发送一格滚轮，不猜测系统每格对应的像素或行数。"""
    import ctypes
    from ctypes import wintypes

    class MouseInput(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class InputUnion(ctypes.Union):
        _fields_ = [("mi", MouseInput)]

    class Input(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("value", InputUnion)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    data = ((120 if horizontal else -120) * multiplier) & 0xffffffff
    event = Input(0, InputUnion(mi=MouseInput(0, 0, data, 0x1000 if horizontal else 0x0800, 0, extra_info)))
    accepted = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input))
    if accepted != 1:
        raise OSError(ctypes.get_last_error(), "无法自动滚动该窗口（目标程序可能以管理员权限运行），请改用「手动滚动」。")
