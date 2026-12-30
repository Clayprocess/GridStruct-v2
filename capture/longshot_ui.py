"""长截图浮窗：只绘制引擎已确认的状态与缩略图。"""

from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtCore import Qt, QEvent, QRectF, QPointF, Signal
from styles import tokens as T
from ui import AppButton, AppSegmented, floating_window_type, subscribe_theme
from .longshot_engine import EngineState, TrackStatus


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
    pressed = Signal()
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
        self.setAccessibleName("向下拖动调整截图范围")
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
            self.pressed.emit()

    def mouseMoveEvent(self, event):
        if self._offset is not None and event.buttons() & Qt.LeftButton:
            self.dragged.emit(round(event.globalPosition().y() + self._offset), False)

    def mouseReleaseEvent(self, event):
        if self._offset is not None and event.button() == Qt.LeftButton:
            bottom = round(event.globalPosition().y() + self._offset)
            self._offset = None
            self.dragged.emit(bottom, True)


class LongShotBar(QWidget):
    """选区旁的拼接预览和控制卡。"""
    finished = Signal()
    closing = Signal(object)
    toggled = Signal()

    def __init__(self):
        super().__init__(
            None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("长截图")
        self.setObjectName("LongShotBar")
        layout = QVBoxLayout(self)
        pad = T.SPACE_3
        layout.setContentsMargins(pad, pad - T.SHADOW_OFFSET, pad, pad + T.SHADOW_OFFSET)
        layout.setSpacing(T.SPACE_2)
        modes = AppSegmented([("手动", False), ("自动", True)])
        self.manual, self.mode = modes.button(False), modes.button(True)
        self.manual.setToolTip("手动滚动")
        self.mode.setToolTip("自动滚动")
        self.direction = AppButton("纵向", kind="icon", icon="arrow-down")
        self.direction.setCheckable(True)
        self.direction.toggled.connect(self._update_direction)
        self._cancel = AppButton("取消", kind="icon", icon="x", shortcut="Esc")
        self._cancel.setAccessibleName("取消")
        self._cancel.clicked.connect(self.close)
        top = QHBoxLayout()
        top.setSpacing(T.SPACE_1)
        top.addWidget(modes)
        top.addStretch()
        top.addWidget(self.direction)
        top.addWidget(self._cancel)
        layout.addLayout(top)

        self._toggle = AppButton("暂停", icon="pause", shortcut="Space")
        self._toggle.setProperty("class", "outline")
        self._toggle.clicked.connect(self.toggled.emit)
        self._finish_button = AppButton("完成", kind="primary", icon="check", shortcut="Enter")
        self._finish_button.clicked.connect(self.finished.emit)
        self._finish_button.setEnabled(False)
        actions = QHBoxLayout()
        actions.setSpacing(T.SPACE_2)
        actions.addWidget(self._toggle, 1)
        actions.addWidget(self._finish_button, 1)
        layout.addLayout(actions)
        self._status = QLabel("向下滚动开始拼接")
        self._status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._size = QLabel()
        self._size.setObjectName("LongShotSize")
        self._size.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self._size.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
        self.overview = AppButton("全图", icon="maximize")
        self.overview.setProperty("class", "outline")
        self.overview.setCheckable(True)
        self.overview.toggled.connect(self._view_changed)
        self.overview.clicked.connect(self._draw_preview)
        self.overview.hide()
        self.undo = AppButton("撤销底边调整", kind="icon", icon="undo-2")
        self.undo.hide()
        self._meta = QHBoxLayout()
        self._meta.setSpacing(T.SPACE_1)
        self._meta.addWidget(self._size)
        self._meta.addWidget(self.undo)
        self._meta.addWidget(self.overview)
        self._info = QHBoxLayout()
        self._info.setSpacing(T.SPACE_1)
        self._info.addWidget(self._status, 1)
        self._info.addLayout(self._meta)
        layout.addLayout(self._info)
        self._preview = QLabel()
        self._preview.setObjectName("LongShotPreview")
        self._preview.setAlignment(Qt.AlignCenter)
        self._preview.setFixedHeight(T.LONGSHOT_PREVIEW_HEIGHT)
        self._preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        layout.addWidget(self._preview)
        self._image = None
        self._drag_offset = None
        self._max_height = T.LONGSHOT_PREVIEW_HEIGHT
        self.setFixedWidth(T.LONGSHOT_PANEL_WIDTH)
        for button in self.findChildren(AppButton):
            button.setCursor(Qt.PointingHandCursor)
        self._controls = layout.sizeHint().height() - self._preview.height()
        self._update_direction(False)
        self._view_changed(False)
        subscribe_theme(self._refresh_theme)
        QApplication.instance().installEventFilter(self)

    def _refresh_theme(self, mode):
        self._theme = mode
        self._draw_preview()
        self.update()

    def _update_direction(self, horizontal):
        self.direction.set_symbol("横向" if horizontal else "纵向", "arrow-right" if horizontal else "arrow-down")
        self.direction.setToolTip("横向，点击切换为纵向" if horizontal else "纵向，点击切换为横向")

    def _view_changed(self, whole):
        self.overview.set_symbol("跟随" if whole else "全图", "longshot" if whole else "maximize")
        self.overview.setToolTip("跟随拼接末端" if whole else "查看完整长图")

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
            painter.setBrush(QColor(T.GEMINI[self._theme]["popup"]))
            painter.drawRoundedRect(rect.translated(0, -T.SHADOW_OFFSET), radius, radius)

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.KeyPress or not isinstance(watched, QWidget)
                or watched.window() is not self or QApplication.activePopupWidget() is not None):
            return False
        if event.key() == Qt.Key_Escape:
            self.close()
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
        """先为整段预览预留空间，增长时不再移动操作区。"""
        self._available = available
        gap = T.SPACE_3
        w = min(T.LONGSHOT_PANEL_WIDTH, available.width())
        self.setFixedWidth(w)
        # 以单行信息栏为基准，避免全图按钮的显隐反过来改变溢出阈值。
        self._info.setDirection(QHBoxLayout.LeftToRight)
        self.overview.hide()
        self.layout().activate()
        self._controls = self.layout().sizeHint().height() - self._preview.height()
        self._limit = min(available.height(), max(self._controls, round(available.height() * .75)))
        height = self._limit
        x = region.right() + gap
        y = region.top()
        if x + w > available.right() + 1:
            x = region.left() - gap - w
            if x < available.left():
                above = region.top() - gap - available.top()
                below = available.bottom() - region.bottom() - gap
                if max(above, below) >= self._controls:
                    height = min(height, max(above, below))
                    x = region.center().x() - w // 2
                    y = region.top() - gap - height if above >= below else region.bottom() + gap
                else:
                    x = available.right() - w + 1 if available.right()-region.right() >= region.left()-available.left() else available.left()
        self.move(max(available.left(), min(x, available.right()-w+1)),
                  max(available.top(), min(y, available.bottom()-height+1)))
        self._max_height = max(0, height-self._controls)
        self._resize_preview(T.LONGSHOT_PREVIEW_HEIGHT)
        self._draw_preview()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            p = event.globalPosition().toPoint() - self._drag_offset
            a = self._available
            self.move(max(a.left(), min(p.x(), a.right()-self.width()+1)),
                      max(a.top(), min(p.y(), a.bottom()-self.height()+1)))

    def mouseReleaseEvent(self, event):
        if self._drag_offset is not None:
            self._drag_offset = None
            self._max_height = min(self._limit, self._available.bottom()-self.y()+1) - self._controls
            self._draw_preview()

    def _resize_preview(self, height):
        controls = self.layout().sizeHint().height() - self._preview.height()
        h = max(0, min(self._max_height + self._controls - controls, height))
        if h != self._preview.height():
            self._preview.setFixedHeight(h)
        self.setFixedHeight(controls + h)
        self.layout().activate()

    def preview_size(self):
        return self._preview.width(), T.LONGSHOT_PREVIEW_HEIGHT, self.devicePixelRatioF(), self._max_height

    def apply_snapshot(self, snapshot):
        self._snapshot = snapshot
        self.setEnabled(snapshot.state != EngineState.FINISHING)
        w, h = snapshot.size_px
        self._size.setText(f'{w} × {h} px')
        self._status.setToolTip(snapshot.status_tooltip)
        self._preview.setToolTip(self._size.text())
        (self.mode if snapshot.automatic else self.manual).setChecked(True)
        self.direction.setChecked(snapshot.horizontal)
        self.direction.setEnabled(snapshot.can_switch_direction)
        enabled = not snapshot.locked_out and snapshot.state != EngineState.TAIL_DRAG
        self.mode.setEnabled(enabled and not snapshot.tail_committed)
        self.manual.setEnabled(self.mode.isEnabled())
        self.undo.setVisible(snapshot.tail_committed and not snapshot.locked_out)
        self.undo.setEnabled(enabled)
        self._update_status()
        self._toggle.setEnabled(enabled)
        self._finish_button.setEnabled(snapshot.can_finish)
        if snapshot.locked_out:
            label, icon = '已停', 'stop'
        elif snapshot.state == EngineState.CAPTURING:
            label, icon = '暂停', 'pause'
        else:
            label, icon = ('开始' if snapshot.state == EngineState.IDLE else '继续'), 'play'
        if self._toggle.text() != label:
            self._toggle.set_symbol(label, icon)
            if snapshot.locked_out:
                self._toggle.setToolTip(label)

    def _update_status(self):
        s = self._snapshot
        text = s.status_text
        if s.track != TrackStatus.LOCKED and s.state == EngineState.CAPTURING:
            text = "跳帧，请往回慢滚" if s.track == TrackStatus.DETACHED_GAP else "重复或跳帧，请回滚"
        metrics = self._status.fontMetrics()
        summary = text.partition("，")[0]
        needed = self._meta.sizeHint().width() + self._info.spacing() + metrics.horizontalAdvance(summary)
        expanded = s.locked_out or self.overview.isVisibleTo(self) or needed > self._preview.width()
        self._info.setDirection(QHBoxLayout.TopToBottom if expanded else QHBoxLayout.LeftToRight)
        self.layout().activate()
        width = self._status.width()
        if metrics.horizontalAdvance(text) > width:
            text = summary
        self._status.setText(metrics.elidedText(text, Qt.ElideRight, width))

    def set_preview_image(self, image):
        self._image = image
        self._draw_preview()

    def _draw_preview(self):
        if self._image is None:
            return
        s, image = self._snapshot, self._image
        w, h = s.size_px
        width = self._preview.width()
        height = T.LONGSHOT_PREVIEW_HEIGHT if s.horizontal else max(1, round(width*h/w))
        overflow = not s.horizontal and 0 < self._max_height < height
        if self.overview.isVisibleTo(self) != overflow:
            self.overview.setVisible(overflow)
            if not overflow:
                self.overview.setChecked(False)
            self._update_status()
        self._resize_preview(height)
        if not self._preview.height():
            return
        dpr = self.devicePixelRatioF()
        size = self._preview.size() * dpr
        start, end = s.viewport_range
        if overflow and not self.overview.isChecked():
            # 只放大当前视口附近的条带，避免为超长图创建同高度的 QPixmap。
            rows = max(1, round(image.height()*self._preview.height()/height))
            bottom = max(rows, round(image.height()*end/h))
            image = image.copy(0, bottom-rows, image.width(), rows).scaled(
                size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            frac = min(1., (end-start)*height/h/self._preview.height())
            start, end = 1-frac, 1.
        else:
            image = image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            length = w if s.horizontal else h
            start, end = start/length, end/length
        # QLabel 的圆角背景不会裁剪图像，缩略图和视口描边共用同一条轮廓。
        preview = QPixmap(image.size())
        preview.fill(Qt.transparent)
        preview.setDevicePixelRatio(dpr)
        bounds = QRectF(QPointF(), preview.deviceIndependentSize())
        path = QPainterPath()
        path.addRoundedRect(bounds.adjusted(.5, .5, -.5, -.5), T.RADIUS_LG, T.RADIUS_LG)
        with QPainter(preview) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setClipPath(path)
            painter.drawImage(bounds, image)
            painter.setClipping(False)
            painter.setPen(QPen(QColor(T.GEMINI[self._theme]["edge"]), T.HAIRLINE))
            painter.drawPath(path)
            if start > 0 or end < 1:
                rect = QRectF(bounds)
                if s.horizontal:
                    rect.setLeft(start*bounds.width())
                    rect.setRight(end*bounds.width())
                else:
                    rect.setTop(start*bounds.height())
                    rect.setBottom(end*bounds.height())
                viewport = QPainterPath()
                viewport.addRect(rect.adjusted(.5, .5, -.5, -.5))
                painter.setPen(QPen(QColor(T.LONGSHOT_FRAME), T.HAIRLINE))
                painter.drawPath(path.intersected(viewport))
        self._preview.setPixmap(preview)

    def closeEvent(self, event):
        self.closing.emit(event)
        if event.isAccepted():
            QApplication.instance().removeEventFilter(self)
            super().closeEvent(event)
