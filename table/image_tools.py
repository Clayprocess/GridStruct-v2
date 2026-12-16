"""原图卡共用底栏，文字与表格预览共用 WorkbenchSplit 的缩放状态。"""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import QHBoxLayout, QSlider, QWidget

from styles import tokens as T
from ui import AppButton, AppDropdown


class _ZoomLevel(AppDropdown):
    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(self.fontMetrics().horizontalAdvance("800%") + T.SPACE_4 + T.WORKBENCH_PILL_HEIGHT + T.SPACE_1)
        return size


class ImageTools(QWidget):
    def __init__(self, space):
        super().__init__()
        self.space = space
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(T.SPACE_1)
        actions = QHBoxLayout()
        zoom = QHBoxLayout()
        actions.setSpacing(0)
        zoom.setSpacing(0)
        layout.addLayout(actions, 1)
        layout.addLayout(zoom)

        def action(label, icon, key, degrees):
            b = AppButton(label, kind="icon", icon=icon, shortcut=key)
            b.setFocusPolicy(Qt.TabFocus)
            b.clicked.connect(lambda: space.host.transform_page(degrees))
            QShortcut(key, b, b.click).setAutoRepeat(False)
            actions.addWidget(b)
            return b

        self.left = action("左转 90°", "rotate-ccw", "Ctrl+Alt+Left", -90)
        self.right = action("右转 90°", "rotate-cw", "Ctrl+Alt+Right", 90)
        self.deskew = action("纠偏", "scan", "Ctrl+Alt+D", 0)
        actions.addStretch()
        right = QHBoxLayout()
        layout.addLayout(right, 1)
        right.addStretch()
        self.level = _ZoomLevel()
        self.level.setAccessibleName("原图缩放比例")
        self.level.setToolTip("适合窗口 (Ctrl+0) 或选择缩放比例")
        self.level.value_changed.connect(self._select)
        right.addWidget(self.level)
        minus = AppButton("缩小", kind="icon", icon="minus", shortcut="Ctrl+-")
        minus.clicked.connect(lambda: space.set_scale(space.scale / 1.08))
        zoom.addWidget(minus)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setObjectName("ImageZoom")
        self.slider.setAccessibleName("原图缩放")
        self.slider.setRange(1, 800)
        self.slider.setMinimumWidth(36)
        self.slider.setMaximumWidth(120)
        self.slider.valueChanged.connect(self._select)
        zoom.addWidget(self.slider)
        plus = AppButton("放大", kind="icon", icon="plus", shortcut="Ctrl++")
        plus.clicked.connect(lambda: space.set_scale(space.scale * 1.08))
        zoom.addWidget(plus)
        # 空窗仍绘制底栏分隔线，保留工具条占位，避免最近文件列表越过分隔线。
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.setEnabled(False)
        self.hide()

    def set_page(self, page, editing_regions):
        self.deskew.set_symbol("还原纠偏" if page.correction else "纠偏", "undo-2" if page.correction else "scan")
        for button in (self.left, self.right, self.deskew):
            button.setEnabled(not editing_regions)

    def _select(self, percent):
        if percent:
            self.space.set_scale(percent / 100)
        else:
            self.space.reset()

    def sync_zoom(self, scale, fitted):
        percent = round(scale * 100)
        with QSignalBlocker(self.slider):
            self.slider.setValue(percent)
        presets = {50, 75, 100, 150, 200}
        if not fitted:
            presets.add(percent)
        current = 0 if fitted else percent
        if self.level.current_value != current:
            self.level.set_items([("适合窗口", 0)] + [(f"{p}%", p) for p in sorted(presets)], current=current)
        self.level.setText(f"{percent}%")
