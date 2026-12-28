"""长截图浮窗：只绘制引擎已确认的状态与缩略图。"""

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QLabel, QApplication,
    QBoxLayout, QSizePolicy, QStyle, QStyleOptionButton,
)
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QPen, QRegion
from PySide6.QtCore import Qt, QEvent, QRect, QRectF, QPoint, QPointF, QSize, Signal
from styles import tokens as T
from ui import floating_window_type, subscribe_theme, tinted_icon
from .longshot_engine import EngineState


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
        self.set_region(region)

    def set_region(self, region):
        self._region = region.translated(-self.geometry().topLeft())
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setClipRegion(QRegion(self.rect()) - QRegion(self._region))
            dim = QColor(T.DARK["background"])
            dim.setAlpha(90)
            painter.fillRect(self.rect(), dim)
            painter.setClipping(False)
            painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), 2))
            painter.drawRect(self._region.adjusted(1, 1, -1, -1))


class _TailHandle(QWidget):
    """遮罩保持鼠标穿透，只有底边这一小块可拖动。"""
    dragged = Signal(int, bool)

    def __init__(self, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.winId()
        self.windowHandle().setScreen(screen)
        self.setFixedSize(T.OVERLAY_HEIGHT, T.CAPTURE_HANDLE_SIZE)
        self.setCursor(Qt.SizeVerCursor)
        self.setAccessibleName("向下拖动底边补截")
        self._offset = None

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(T.CAPTURE_HANDLE_RING), T.HAIRLINE))
            painter.setBrush(QColor(T.LONGSHOT_FRAME))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), T.RADIUS_MD, T.RADIUS_MD)
            painter.drawLine(T.SPACE_3, self.height() // 2, self.width() - T.SPACE_3, self.height() // 2)

    def place(self, rect, screen):
        self.bottom = rect.bottom()
        x = min(rect.center().x()-self.width()//2, screen.right()-self.width()+1)
        self.move(max(screen.left(), x), min(self.bottom-self.height()//2, screen.bottom()-self.height()+1))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._offset = self.bottom - event.globalPosition().y()

    def mouseMoveEvent(self, event):
        if self._offset is not None and event.buttons() & Qt.LeftButton:
            self.dragged.emit(round(event.globalPosition().y() + self._offset), False)

    def mouseReleaseEvent(self, event):
        if self._offset is not None and event.button() == Qt.LeftButton:
            bottom = round(event.globalPosition().y() + self._offset)
            self._offset = None
            self.dragged.emit(bottom, True)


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
        self._status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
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

    def preview_size(self):
        rect = self._preview.contentsRect()
        return max(1, rect.width()), max(1, rect.height()), self.devicePixelRatioF()

    def apply_snapshot(self, snapshot):
        self._snapshot = snapshot
        self.setEnabled(snapshot.state != EngineState.FINISHING)
        w, h = snapshot.size_px
        self._size.setText(f'{w} × {h} px')
        self.layout().activate()
        self._status.setText(self._status.fontMetrics().elidedText(
            snapshot.status_text, Qt.ElideRight, self._status.width()))
        self._status.setToolTip(snapshot.status_tooltip)
        self._preview.setToolTip(self._size.text())
        self.mode.setChecked(snapshot.automatic)
        self.direction.setChecked(snapshot.horizontal)
        self.direction.setEnabled(snapshot.can_switch_direction)
        enabled = not snapshot.locked_out and snapshot.state != EngineState.TAIL_DRAG
        self.mode.setEnabled(enabled and not snapshot.tail_committed)
        self._toggle.setEnabled(enabled)
        self._finish_button.setEnabled(snapshot.can_finish)
        if snapshot.locked_out:
            label, icon = '已停', 'stop'
        elif snapshot.tail_committed:
            label, icon = '撤销', 'undo-2'
        elif snapshot.state == EngineState.CAPTURING:
            label, icon = '暂停', 'stop'
        else:
            label, icon = ('继续' if snapshot.can_finish else '开始'), 'arrow-right'
        self._toggle.setText(label)
        self._toggle.setToolTip(label if snapshot.locked_out else ('撤销补尾' if snapshot.tail_committed else label) + ' (Space)')
        if icon != self._toggle_icon:
            self._toggle_icon = icon
            self._toggle.setIcon(tinted_icon(icon, self._ink))

    def set_preview_image(self, image):
        s = self._snapshot
        length = s.size_px[0 if s.horizontal else 1]
        start, end = s.viewport_range
        preview = QPixmap.fromImage(image)
        with QPainter(preview) as painter:
            painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), 1))
            rect = QRectF(QPointF(), preview.deviceIndependentSize())
            if s.horizontal:
                rect.setRight(end * rect.width()/length)
                rect.setLeft(start * preview.deviceIndependentSize().width()/length)
            else:
                rect.setBottom(end * rect.height()/length)
                rect.setTop(start * preview.deviceIndependentSize().height()/length)
            painter.drawRect(rect.adjusted(.5, .5, -.5, -.5))
        self._preview.setPixmap(preview)

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.cancelled.emit()
        super().closeEvent(event)
