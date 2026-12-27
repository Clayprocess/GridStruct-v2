# annotate/toolbar.py
# FloatPanel 浮动工具条：截图窗口的标注工具切换 + 操作按钮。
#
# 布局（从左到右）：
#   [几何▾ 画笔▾ 线条▾ 马赛克▾] | [文字 序号 橡皮擦] | [撤销] | [长截图 快捷识别 工作台 贴图 保存 关闭 复制]
#
# 约束（AGENTS.md）：
# - 样式全部走 styles/theme.py，本文件不写任何 setStyleSheet；
# - 颜色全部走 styles/tokens.py；
# - 图标都在 assets/icons/，经 ui/icons.py 加载，见该目录 README。

import os as _os
import sys as _sys

# 直接运行时（python annotate/toolbar.py）把项目根目录加入路径；
# 作为模块导入时此操作无害（路径已存在则重复）。
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPoint, QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, QVariantAnimation, Signal, Slot,
)
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QRegion
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLayout, QMenu, QScrollArea, QStyle, QStyleOptionToolButton,
    QStylePainter, QToolButton, QVBoxLayout, QWidget,
)

from styles import tokens as T
from settings import get_settings
from ui import (
    AppButton, AppDropdown, TranslationPreview, floating_window_type, menu_icon, motion,
    round_corners, subscribe_theme, tinted_icon,
)
from ui.motion import SelectionPill, fade_in, tween

# 同类工具折成一个按钮，右侧小箭头切换，按钮图标跟随所选。
# 马赛克的像素化/模糊是样式不是工具，留在二级面板里切换。
_SCAN_COMMAND = ("smart", "智能脱敏", "eye-off")
TOOL_GROUPS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("geo", [("rect", "矩形", "square"), ("ellipse", "椭圆", "circle"),
             ("spotlight", "聚光灯", "scan"), ("magnifier", "局部放大镜", "search")]),
    ("pen", [("pencil", "画笔", "pencil"), ("highlight", "荧光笔", "highlighter")]),
    ("lines", [("arrow", "箭头", "arrow-up-right"), ("line", "直线", "slash"), ("polyline", "折线", "polyline")]),
    ("mosaic", [("mosaic", "手动马赛克", "checkerboard"), _SCAN_COMMAND,
                ("same", "同类打码", "select-all")]),
    ("text", [("text", "文字", "type")]),
    ("serial", [("serial", "序号", "circle-number")]),
    ("eraser", [("eraser", "擦除标注", "eraser")]),
]
# 智能脱敏是下拉菜单的一次性动作，不参与主按钮记忆、旧配置恢复和数字键轮换。
_GROUP_OF = {tool[0]: group for group, tools in TOOL_GROUPS for tool in tools if tool != _SCAN_COMMAND}
_TOOL_INFO = {tool[0]: tool[1:] for _group, tools in TOOL_GROUPS for tool in tools}


def shortcut_tool(event, current_tool=None):
    """按屏上组序切换工具：进组时沿用上次所选；在组内再按一次选下一项。"""
    if event.modifiers() != Qt.NoModifier:
        return None
    # Windows 上不同布局的数字行可能产生其他字符。
    vk = event.nativeVirtualKey()
    index = vk - 0x31 if 0x30 <= vk <= 0x39 else event.key() - Qt.Key_1
    if not 0 <= index < len(TOOL_GROUPS):
        return None
    group, tools = TOOL_GROUPS[index]
    members = [tool_id for tool_id, _, _ in tools if tool_id in _GROUP_OF]
    if current_tool in members:
        return members[(members.index(current_tool) + 1) % len(members)]
    return group

# 操作 id -> (中文名, 图标名)。撤销单独一组，其余是输出。
UNDO_ACTION = ("undo", "撤销", "undo-2")
ACTIONS: list[tuple[str, str, str]] = [
    ("longshot", "长截图", "longshot"),
    ("record", "录制区域", "record"),
    ("ocr", "快捷识别", "scan-text"),
    ("table", "工作台", "sidebar"),
    ("pin", "贴图", "pin"),
    ("save", "保存", "save-as"),
]

# 同 PixPin 没有单独的“确认”：最右的复制就是完成，与 Enter 同效；关闭紧挨在它左边。
CONFIRM_ID = "confirm"
CANCEL_ID = "cancel"
_END_BUTTONS: list[tuple[str, str, str]] = [
    (CANCEL_ID, "退出截图", "x"),
    (CONFIRM_ID, "复制截图", "copy"),
]
_OUTPUT_KEYS = {Qt.Key_O: "ocr", Qt.Key_T: "table", Qt.Key_P: "pin", Qt.Key_L: "longshot"}


def shortcut_action(event):
    if event.modifiers() == Qt.NoModifier:
        return _OUTPUT_KEYS.get(event.key())
    if event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_S:
        return "save"


_SHORTCUTS = {"record": "Shift+R", "undo": "Ctrl+Z", "save": "Ctrl+S",
              **{action: chr(key) for key, action in _OUTPUT_KEYS.items()},
              CONFIRM_ID: "Ctrl+C / Enter", CANCEL_ID: "Esc"}
_SHORTCUTS.update({
    tool_id: str(number) + (" 循环切换" if len(tools) > 1 else "")
    for number, (_group, tools) in enumerate(TOOL_GROUPS, 1)
    for tool_id, _label, _icon in tools if tool_id in _GROUP_OF
})


def _tip(item_id, label):
    return f"{label} ({_SHORTCUTS[item_id]})" if item_id in _SHORTCUTS else label


def _menu_text(item_id, label):
    # 制表符后的文字是 QMenu 右侧的快捷键列，只作提示，按键仍由截图窗口统一分发。
    return f"{label}\t{_SHORTCUTS[item_id]}" if item_id in _SHORTCUTS else label

_ICON_SIZE = T.TOOLBAR_ICON_SIZE
_CARET_SIZE = T.CARET_SIZE
_GAP = T.SPACE_2  # 工具条与选区之间的间距
# 主工具条与二级面板是两张独立卡片，中间留缝（同 PixPin：二级面板在主条下方、左缘对齐、宽度随工具变化）。
_CARD_GAP = T.OVERLAY_GAP


def _screen_at(point):
    # QWidget/QWindow.screen() 会把共享 QScreen 包装归给窗口，关窗后录屏的坐标映射就会失效。
    return QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()


def _row_height(item, width):
    # 折行标签的 sizeHint 按建议宽度换行，作为固定区扣除会让每次横向拉伸都丢掉几行高度。
    return item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()


class _ToolCaret(QToolButton):
    def paintEvent(self, event):
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        option.icon = QIcon()
        with QStylePainter(self) as painter:
            painter.drawComplexControl(QStyle.CC_ToolButton, option)
            # 原始字形左右各有约四分之一留白，只裁去外沿，按屏幕缩放直接绘制折角。
            box = QRect(QPoint(), self.iconSize())
            box.moveCenter(self.rect().center())
            painter.setClipRect(box)
            inset = (T.ICON_SIZE - _CARET_SIZE) // 2
            self.icon().paint(painter, box.adjusted(-inset, -inset, inset, inset))


class _DragHandle(QWidget):
    """主条最左侧的竖胶囊拖柄：平时是一道淡色细线，悬停或拖动时加深变宽，提示这里能抓。"""

    def __init__(self, panel):
        super().__init__(panel)
        self._panel = panel
        self._press = None
        self._hover = 0.0
        self._anim = tween(self, T.MOTION_FAST)
        self._anim.valueChanged.connect(self._set_hover)
        self.setFixedWidth(T.GEMINI_METRICS["rowPadding"])
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("拖动移动工具条，双击回到选区旁")

    def _set_hover(self, value):
        self._hover = value
        self.update()

    def _animate(self, target):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, event):
        self._animate(1.0)

    def leaveEvent(self, event):
        if self._press is None:
            self._animate(0.0)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press = (event.globalPosition().toPoint(), self._panel.pos())
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._press is not None:
            start, origin = self._press
            self._panel.move(origin + event.globalPosition().toPoint() - start)

    def mouseReleaseEvent(self, event):
        if self._press is None:
            return
        self._press = None
        self.setCursor(Qt.OpenHandCursor)
        if not self.underMouse():
            self._animate(0.0)
        self._panel.keep_position()

    def mouseDoubleClickEvent(self, event):
        self._panel.reset_position()

    def paintEvent(self, _event):
        # 静止时在描边色和弱化色之间取四成，既看得见又不抢按钮；悬停过渡到弱化色。
        t = T.THEMES[self._panel._mode]
        rest, active = QColor(t["border"]), QColor(t["muted_foreground"])
        amount = 0.4 + 0.6 * self._hover
        color = QColor(*(round(a + (b - a) * amount) for a, b in
                         ((rest.red(), active.red()), (rest.green(), active.green()), (rest.blue(), active.blue()))))
        width = 3 + self._hover
        height = 16
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height),
                              width / 2, width / 2)


class _RecognitionProgress(QWidget):
    """识别没有可预估的完成比例，滑块往返移动；关闭动效时静置在中间。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(T.SPACE_1)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(10 * T.MOTION_BASE)
        self._slide.setEasingCurve(QEasingCurve.SineCurve)
        self._slide.setStartValue(0.)
        self._slide.setEndValue(1.)
        self._slide.setLoopCount(-1)
        self._slide.valueChanged.connect(self.update)

    def showEvent(self, event):
        super().showEvent(event)
        if motion.motion_enabled():
            self._slide.start()

    def hideEvent(self, event):
        self._slide.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        g = T.GEMINI[self.window()._mode]
        position = self._slide.currentValue() if self._slide.state() == QVariantAnimation.Running else .5
        width = self.width() / 3
        radius = self.height() / 2
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(g["selected"]))
            painter.drawRoundedRect(self.rect(), radius, radius)
            painter.setBrush(QColor(g["note"]))
            painter.drawRoundedRect(QRectF(position * (self.width() - width), 0, width, self.height()), radius, radius)


class _OCRCard(QWidget):
    """只接收卡片留白上的拖动，正文和按钮仍由各自控件处理。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.drag = None
        self._frame = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self._frame.timeout.connect(self._resize)

    def _resize(self):
        start, edges, bounds, size = self.drag
        self.parentWidget().resize_ocr(self._point - start, edges, bounds, size)

    def _edges(self, pos):
        if self.parentWidget().ocr_document is None:
            return 0, 0
        edge = T.OVERLAY_PAD
        x = -1 if pos.x() < edge else int(pos.x() >= self.width() - edge)
        y = -1 if pos.y() < edge else int(pos.y() >= self.height() - edge)
        return x, y

    def mousePressEvent(self, event):
        edges = self._edges(event.position().toPoint())
        if event.button() == Qt.LeftButton and any(edges):
            bounds = self.window().geometry()
            self._frame.setInterval(max(1, round(1000 / _screen_at(bounds.center()).refreshRate())))
            self.drag = event.globalPosition().toPoint(), edges, bounds, self.size()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag:
            self._point = event.globalPosition().toPoint()
            if not self._frame.isActive():
                self._frame.start()
            return
        x, y = self._edges(event.position().toPoint())
        if x and y:
            self.setCursor(Qt.SizeFDiagCursor if x == y else Qt.SizeBDiagCursor)
        elif x or y:
            self.setCursor(Qt.SizeHorCursor if x else Qt.SizeVerCursor)
        else:
            self.unsetCursor()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.drag:
            self._frame.stop()
            self._point = event.globalPosition().toPoint()
            self._resize()
            self.drag = None

    def hideEvent(self, event):
        self._frame.stop()
        self.drag = None


class FloatPanel(QWidget):
    """无边框浮动工具条（截图窗口用）。"""

    toolSelected = Signal(str)     # 标注工具被选中 -> 工具 id
    actionTriggered = Signal(str)  # 操作按钮被点击 -> 操作 id（含 confirm / cancel）

    def __init__(self, mode: str = "light", parent=None, *, record=False):
        super().__init__(
            parent,
            Qt.FramelessWindowHint | floating_window_type() | Qt.WindowStaysOnTopHint,
        )
        self.setObjectName("FloatPanel")
        self.setWindowTitle("GridStruct-V2 标注工具条")
        # 圆角卡片需要透明背景，否则四角会被填成方形
        self.setAttribute(Qt.WA_TranslucentBackground)
        # 键盘焦点留在截图遮罩或画布时，Qt 默认跳过未激活工具条的悬停提示。
        self.setAttribute(Qt.WA_AlwaysShowToolTips)

        self._mode = "light"
        self._buttons: dict[str, QToolButton] = {}
        # 按钮 id -> 当前图标名；组按钮的图标会随所选工具变化。
        self._icon_names: dict[str, str] = {}
        self._carets: list[QToolButton] = []
        # 菜单项 -> 图标名，换主题时一起重染。
        self._menu_icons: list[tuple[object, str]] = []

        self._root_layout = QVBoxLayout(self)
        # 顶层几何在正文限高后一次提交，不让布局按中间状态的 minimumSize 自动撑大窗口。
        self._root_layout.setSizeConstraint(QLayout.SetNoConstraint)
        self._root_layout.setContentsMargins(T.SPACE_2, T.OVERLAY_PAD, T.SPACE_2, T.OVERLAY_PAD + T.SPACE_1)
        self._root_layout.setSpacing(_CARD_GAP)
        self._options = None
        self._options_above = False
        # 二级面板卡片的展开/变宽过渡：_card 是动画中的卡片矩形，_card_end 是上次展开到的位置。
        self._card = None
        self._card_end = None
        # 主条从框选到标注始终原位不透明，只有二级卡片滑出。
        self._slide = tween(self)
        self._slide.valueChanged.connect(self._set_card)
        self._slide.finished.connect(lambda: self._set_card(None))
        self._button_container = QWidget(self)
        # 主条比二级面板窄时容器左侧留白，全局 QWidget 背景会把这段留白涂成方块。
        self._button_container.setObjectName("FloatPanelRow")
        self._button_layout = QHBoxLayout(self._button_container)
        self._button_layout.setContentsMargins(0, 0, 0, 0)
        self._button_layout.setSpacing(0)
        buttons = QWidget(self._button_container)
        buttons.setObjectName("FloatPanelBar")
        self._button_row = buttons
        self._button_layout.addWidget(buttons, 0, Qt.AlignLeft)
        self._button_layout.addStretch()
        self._root_layout.addWidget(self._button_container)
        bar = QHBoxLayout(buttons)
        buttons.setFixedHeight(T.OVERLAY_HEIGHT)
        bar.setContentsMargins(T.OVERLAY_PAD, T.OVERLAY_PAD, T.OVERLAY_PAD, T.OVERLAY_PAD)
        bar.setSpacing(T.OVERLAY_SPACING)
        layout = QHBoxLayout()
        bar.addLayout(layout)
        # 拖动过的主条留在原处（_manual 是主条左上角的屏幕坐标），选区再变也不跟着跳；双击拖柄复位。
        self._manual: QPoint | None = None
        self._near: QRect | None = None
        self._position_timer = QTimer(self, singleShot=True)
        self._position_timer.timeout.connect(self._reposition)
        # 四组共用紧凑间距，保留主按钮的完整点击范围。
        layout.setSpacing(0)
        layout.addWidget(_DragHandle(self))

        # 标注工具：单选互斥。每组一个按钮，记住组内上次用的工具。选中底块在按钮间滑动。
        self._pill = SelectionPill(buttons)
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        settings = get_settings()
        self._variant: dict[str, str] = {}
        for group, tools in TOOL_GROUPS:
            if group == "text":
                layout.addWidget(self._make_separator())
            saved = settings.value(f"annotation/{group}_tool", tools[0][0])
            self._variant[group] = saved if _GROUP_OF.get(saved) == group else tools[0][0]
            btn = self._make_button(group, "", "", checkable=True)
            btn.setProperty("pill", True)
            self._tool_group.addButton(btn)
            layout.addWidget(btn)
            btn.clicked.connect(lambda _checked=False, g=group: self._pick(self._variant[g]))
            if len(tools) > 1:
                layout.addWidget(self._make_caret(tools))
                # 保留原主条宽度，低于 OCR_CARD_WIDTH 会让识别卡片提前折行。
                if group != "mosaic":
                    layout.addSpacing(T.HAIRLINE)
            self._show_variant(group)

        mosaic = self._buttons["mosaic"]
        self._smart_progress = _RecognitionProgress(mosaic)
        self._smart_progress.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._smart_progress.setGeometry(T.SPACE_1, mosaic.height() - 2 * T.SPACE_1,
                                         mosaic.width() - 2 * T.SPACE_1, T.SPACE_1)
        self._smart_progress.hide()

        layout = QHBoxLayout()
        bar.addLayout(layout)
        layout.addWidget(self._make_separator())
        undo = self._make_button(*UNDO_ACTION)
        undo.setEnabled(False)
        # 同 PixPin 默认工具条只放撤销；重做没有按钮，在提示里写上快捷键。
        self.set_undo_hint()
        undo.clicked.connect(lambda: self.actionTriggered.emit("undo"))
        layout.addWidget(undo)
        layout.addWidget(self._make_separator())

        self._more = QToolButton()
        self._more.setObjectName("MoreOptions")
        self._more.setToolTip("更多操作")
        self._more.setPopupMode(QToolButton.InstantPopup)
        self._more.setMenu(round_corners(QMenu(self._more)))
        self._more.setFixedSize(T.GEMINI_METRICS["control"], T.GEMINI_METRICS["control"])
        self._more.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self._more.hide()
        self._overflow = {}
        for action_id, label, icon_name in ACTIONS + _END_BUTTONS:
            if action_id == "record" and not record:
                continue
            if action_id == CANCEL_ID:
                layout.addWidget(self._more)
            btn = self._make_button(action_id, label, icon_name)
            layout.addWidget(btn)
            if action_id in ("longshot", "table", "pin", "save"):
                action = self._more.menu().addAction(_menu_text(action_id, label), btn.click)
                self._overflow[action_id] = action
                self._menu_icons.append((action, icon_name))
            btn.clicked.connect(
                lambda _checked=False, aid=action_id: self.actionTriggered.emit(aid)
            )
        self._buttons["save"].setToolTip(_tip("save", "保存截图并继续"))
        self.set_copy_text_selected(False)

        self._build_ocr_card()
        self._root_layout.addWidget(self._ocr_feedback)
        self._ocr_feedback.hide()

        self.refresh_icons(mode)
        subscribe_theme(self.refresh_icons, initial=False)

    def _build_ocr_card(self):
        """识别卡片：等待、失败时只有一行状态；识别出文字后展开成可直接改的全文（Clay 2026-11-05 定）。

        对照截图核对、改字都在这里完成，不必再开识别窗口；排版和识别窗口共用同一个设置。
        """
        from ocr import LAYOUTS
        from .ocr_card import CaptureEditor
        from .word_popup import WordPopup
        card = _OCRCard(self)
        self._ocr_size = None
        card.setObjectName("FloatPanelCard")
        self._ocr_feedback = card
        card.setFixedWidth(T.OCR_CARD_WIDTH)
        layout = QVBoxLayout(card)
        inset = T.GEMINI_METRICS["rowPadding"]
        layout.setContentsMargins(inset, T.OVERLAY_PAD, inset, T.SPACE_2)
        layout.setSpacing(T.SPACE_2)

        self._ocr_header = QHBoxLayout()
        self._ocr_header.setSpacing(T.SPACE_2)
        header = QHBoxLayout()
        header.setSpacing(T.SPACE_2)
        self._ocr_header.addLayout(header, 1)
        actions = QHBoxLayout()
        actions.setSpacing(T.SPACE_2)
        self._ocr_header.addLayout(actions)
        self._ocr_progress = _RecognitionProgress(card)
        self._ocr_progress.hide()
        header.addWidget(self._ocr_progress, 1, Qt.AlignVCenter)
        self._ocr_status = QLabel()
        self._ocr_status.setObjectName("OCRStatus")
        self._ocr_status.setWordWrap(True)
        header.addWidget(self._ocr_status, 1)
        layout.addLayout(self._ocr_header)

        self._ocr_notes = QWidget(card)
        self._ocr_notes.setObjectName("OCRNotes")
        tools = QHBoxLayout(self._ocr_notes)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(T.SPACE_2)
        self._ocr_pending = QLabel()
        self._ocr_pending.setObjectName("OCRPending")
        self._ocr_pending.setWordWrap(True)
        # 标签默认被拉到和排版下拉框一样高，低置信度的底色块会变成一大块。
        tools.addWidget(self._ocr_pending, 0, Qt.AlignVCenter)
        # 等待时可取消、失败后可重试，都留在这张卡片里，不弹窗打断截图。
        self._ocr_buttons = {}
        for action_id, text, tip in (("ocr_next", "下一处 (F8)", "跳到下一处待核对文字 (F8)"),
                                     ("ocr_cancel", "取消识别", "停止等待这次识别，保留截图"),
                                     ("ocr", "重试", "重新识别当前截图 (O)")):
            button = AppButton(text, kind="secondary")
            button.setToolTip(tip)
            (tools if action_id == "ocr_next" else header).addWidget(button)
            self._ocr_buttons[action_id] = button
        self._ocr_buttons["ocr_next"].clicked.connect(lambda: self.ocr_editor.next_pending())
        for action_id in ("ocr_cancel", "ocr"):
            self._ocr_buttons[action_id].clicked.connect(lambda _=False, aid=action_id: self.actionTriggered.emit(aid))
        tools.addStretch()

        self._ocr_layout = AppDropdown()
        self._ocr_layout.setAccessibleName("排版")
        self._ocr_layouts = [(label, mode) for mode, label, _ in LAYOUTS]
        self._ocr_layout.set_items(self._ocr_layouts)
        self._ocr_layout.value_changed.connect(self._choose_ocr_layout)
        header.addWidget(self._ocr_layout)
        self._translate = AppButton("翻译", icon="languages")
        self._translate.setToolTip("离线翻译选中文字，未选中时翻译全文")
        self._translate.clicked.connect(lambda: self.actionTriggered.emit("ocr_translate"))
        header.addWidget(self._translate)
        self._swap_text = AppButton("查看原文")
        self._swap_text.setCheckable(True)
        self._swap_text.hide()
        self._swap_text.clicked.connect(self._reposition)
        header.addWidget(self._swap_text)
        header.addStretch()
        layout.addWidget(self._ocr_notes)

        self.ocr_editor = CaptureEditor(self._mode, card)
        self.word_popup = WordPopup(self.ocr_editor)
        # Qt 给滚动条另包了一层 QWidget，透出全局背景会在深色卡片上留下一条黑轨。
        self.ocr_editor.verticalScrollBar().parentWidget().setAttribute(Qt.WA_NoSystemBackground)
        self.ocr_editor.marksChanged.connect(self._update_ocr_card)
        layout.addWidget(self.ocr_editor)

        self._open_workbench = AppButton("工作台", icon="open-wb")
        self._open_workbench.setToolTip("打开识别工作台并结束截图，可对照原图校对与导出")
        self._open_workbench.clicked.connect(lambda: self.actionTriggered.emit("ocr_results"))
        self._copy_full = AppButton("复制全文", kind="primary", icon="copy")
        self._copy_full.setToolTip("复制全部文字并结束截图")
        self._copy_full.clicked.connect(lambda: self.actionTriggered.emit("ocr_copy"))
        self._collapse = AppButton("收起识别卡片", kind="icon", icon="collapse")
        self._collapse.setToolTip("收起文字卡片（再次点击「快捷识别」可重新展开）")
        self._collapse.clicked.connect(self._collapse_ocr)
        actions.addWidget(self._open_workbench)
        actions.addWidget(self._copy_full)
        actions.addWidget(self._collapse)
        self._ocr_full = (self._ocr_layout, self.ocr_editor, self._ocr_notes, self._translate,
                          self._open_workbench, self._copy_full, self._collapse)
        self._ocr_linked = False
        self._ocr_fitted = None
        for widget in self._ocr_full:
            widget.hide()

    def showEvent(self, event):
        super().showEvent(event)
        # 祖先暂隐时 Qt 不向上层传递尺寸变化，重显首帧前按原锚点重算。
        if self._near is not None:
            self.set_position_near(self._near)

    def closeEvent(self, event):
        TranslationPreview.dismiss(self)
        super().closeEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._options and event.type() == QEvent.Show and self._card_end is None:
            # 向上展开时布局会立刻挤动主条。首帧前同步补偿窗口位置，不能等下一轮事件。
            self.set_position_near(self._near)
        return super().eventFilter(watched, event)

    def _pick(self, tool_id):
        self.toolSelected.emit(tool_id if tool_id in _TOOL_INFO else self._variant.get(tool_id, tool_id))

    def _show_variant(self, group):
        tool_id = self._variant[group]
        label, icon_name = _TOOL_INFO[tool_id]
        button = self._buttons[group]
        extra = {"mosaic": "下拉含智能脱敏、同类打码", "geo": "含聚光灯、局部放大镜"}.get(group)
        button.setToolTip(_tip(tool_id, label) + (" · " + extra if extra else ""))
        button.setAccessibleName(label)
        button.setProperty("tool_id", tool_id)
        self._icon_names[group] = icon_name
        button.setIcon(tinted_icon(icon_name, T.GEMINI[self._mode]["text"], _ICON_SIZE))

    def _show_scan(self, scanning):
        tool_id, label, icon = _SCAN_COMMAND
        button = self._buttons["mosaic"]
        action = _TOOL_INFO[self._variant["mosaic"]][0]
        status = f"{label}识别中" if scanning else "脱敏复核"
        tip = f"{status} · 点击切换到{action}"
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setProperty("tool_id", tool_id)
        self._icon_names["mosaic"] = icon
        button.setIcon(tinted_icon(icon, T.GEMINI[self._mode]["text"], _ICON_SIZE))
        self._smart_progress.setVisible(scanning)

    def paintEvent(self, _event) -> None:
        # 圆角卡片背景：WA_TranslucentBackground 下 QSS 不绘制自身背景，
        # 这里用 QPainter 手绘（颜色取自 tokens，与 QSS 同源）。主条、二级面板、识别状态各一张卡片。
        g = T.GEMINI[self._mode]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        for row in (self._button_row, self._options, self._ocr_feedback):
            if row is None or row.isHidden():
                continue
            geometry = self._row_rect(row)
            if row is self._options:
                if self._card_end is None:
                    continue
                geometry = self._card if self._card is not None else geometry
            if geometry.height() < T.SPACE_1:
                continue
            rect = QRectF(geometry)
            radius = T.OPTION_RADIUS if row is self._options else T.OVERLAY_RADIUS
            layers = T.FLOAT_PANEL_SHADOW_ALPHAS[self._mode]
            # 每张卡的阴影只占相邻间距的一半，不叠成黑线。
            painter.save()
            half = _CARD_GAP // 2
            clip = self.rect()
            margins = self._root_layout.contentsMargins()
            if geometry.top() > margins.top():
                clip.setTop(geometry.top() - half)
            if geometry.bottom() < self.rect().bottom() - margins.bottom():
                clip.setBottom(geometry.bottom() + half)
            painter.setClipRect(clip)
            for index, alpha in enumerate(layers):
                spread = len(layers) - index
                painter.setBrush(QColor(*T.CAPTURE_BACKGROUND, alpha))
                shadow = rect.translated(0, T.SHADOW_OFFSET).adjusted(-spread, -spread, spread, spread)
                painter.drawRoundedRect(shadow, radius + spread, radius + spread)
            painter.restore()
            painter.setBrush(QColor(g["edge"]))
            painter.drawRoundedRect(rect, radius, radius)
            line = T.HAIRLINE
            inner = rect.adjusted(line, line, -line, -line)
            painter.setBrush(QColor(g["sheet"]))
            painter.drawRoundedRect(inner, radius - line, radius - line)
            if row is self._ocr_feedback:
                if self.ocr_editor.isVisible():
                    # 底栏沿用卡片外缘的圆角，编辑区和状态区之间只画一条线。
                    top = self._row_rect(self.ocr_editor.status).top() - T.SPACE_2 - line
                    painter.save()
                    painter.setClipRect(inner.adjusted(0, top - inner.top(), 0, 0))
                    painter.setOpacity(.55)
                    painter.setBrush(QColor(g["canvas"]))
                    painter.drawRoundedRect(inner, radius - line, radius - line)
                    painter.fillRect(QRectF(inner.left(), top, inner.width(), line), QColor(g["line"]))
                    painter.restore()
                self._paint_translation(painter, inner, g)

    def _paint_translation(self, painter, inner, g):
        for panel in self._ocr_feedback.findChildren(TranslationPreview):
            if panel.isVisible():
                top = self._row_rect(panel).top()
                painter.save()
                painter.setClipRect(inner.adjusted(0, top - inner.top(), 0, 0))
                painter.setBrush(QColor(g["secondarySheet"]))
                painter.drawRoundedRect(inner, T.OVERLAY_RADIUS - T.HAIRLINE, T.OVERLAY_RADIUS - T.HAIRLINE)
                inset = T.GEMINI_METRICS["inset"]
                painter.fillRect(QRectF(inner.left() + inset, top, inner.width() - 2 * inset, T.HAIRLINE), QColor(g["line"]))
                painter.restore()

    def _row_rect(self, row):
        return QRect(row.mapTo(self, QPoint()), row.size())

    def _set_card(self, rect):
        self._card = rect
        if rect is None:
            self._options.clearMask()
        elif rect.isEmpty():
            # Qt 把空 QRegion 解释为取消裁切，首帧会提前露出整行按钮。
            self._options.setMask(QRegion(-1, -1, 1, 1))
        else:
            # 内容按卡片当前大小裁切，看起来是从主条里抽出来的。
            self._options.setMask(QRegion(rect.translated(-self._options.pos())))
        self.update()

    def _reveal_options(self):
        """二级面板首次出现时从主条边缘展开，换工具时卡片宽高平滑过渡到新尺寸。"""
        if self._options is None or self._options.isHidden():
            self._slide.stop()
            if self._card is not None:
                self._set_card(None)
            self._card_end = None
            return
        end = self._row_rect(self._options)
        if end == self._card_end:
            if self._slide.state() != QVariantAnimation.Running:
                self._options.clearMask()
            return
        start = self._card if self._card is not None else self._card_end
        if start is None:
            edge = end.bottom() + 1 if self._options_above else end.top()
            start = QRect(end.left(), edge, end.width(), 0)
        self._card_end = end
        self._slide.stop()
        self._slide.setStartValue(start)
        self._slide.setEndValue(end)
        self._slide.start()

    # ---- 内部构造 ----

    def _make_button(
        self, btn_id: str, label: str, icon_name: str, checkable: bool = False
    ) -> QToolButton:
        btn = QToolButton(self)
        btn.setToolTip(_tip(btn_id, label))
        btn.setAccessibleName(btn.toolTip() if btn_id in ("ocr", "table") else label)
        btn.setCheckable(checkable)
        btn.setAutoRaise(True)
        control = T.GEMINI_METRICS["control"]
        btn.setProperty("class", "ghost")
        btn.setFixedSize(control, control)
        btn.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self._buttons[btn_id] = btn
        self._icon_names[btn_id] = icon_name
        return btn

    def _make_caret(self, tools) -> QToolButton:
        """组按钮右侧的小箭头，点开切换组内工具（同 PixPin）。"""
        caret = _ToolCaret(self)
        caret.setObjectName("ToolCaret")
        caret.setToolTip(_tip(tools[0][0], "切换" + "、".join(tool[1] for tool in tools)))
        caret.setAccessibleName(caret.toolTip())
        caret.setAutoRaise(True)
        caret.setFixedSize(T.TOOL_CARET_WIDTH, T.GEMINI_METRICS["control"])
        caret.setIconSize(QSize(_CARET_SIZE, _CARET_SIZE))
        caret.setPopupMode(QToolButton.InstantPopup)
        menu = round_corners(QMenu(caret))
        menu.setObjectName("ActionChecks")
        for tool_id, label, icon_name in tools:
            action = menu.addAction(_menu_text(tool_id, label), lambda _=False, tid=tool_id: self._pick(tid))
            self._menu_icons.append((action, icon_name))
            if tool_id not in _GROUP_OF:
                continue
            action.setCheckable(True)
            if _GROUP_OF[tool_id] == "mosaic":
                menu.aboutToShow.connect(lambda a=action, tid=tool_id: a.setChecked(self._variant["mosaic"] == tid))
            else:
                menu.aboutToShow.connect(lambda a=action, tid=tool_id: a.setChecked(self.selected_tool() == tid))
        caret.setMenu(menu)
        self._carets.append(caret)
        return caret

    def _make_separator(self) -> QFrame:
        sep = QFrame(self)
        sep.setObjectName("FloatPanelSeparator")
        sep.setFrameShape(QFrame.VLine)
        sep.setFixedHeight(T.TOOL_SEPARATOR_HEIGHT)
        return sep

    # ---- 对外接口 ----

    def set_ocr_status(self, message: str, has_results: bool, state):
        """识别文字层本身透明，持续反馈让用户知道结果已可操作。state 为 ocr.OCRState。"""
        result = has_results and self._ocr_linked
        if result:
            self.ocr_editor.set_result_status(message)
        else:
            self._ocr_status.setText(message)
        self._ocr_status.setVisible(not state.waiting and not result)
        self._ocr_progress.setAccessibleName(message)
        self._ocr_progress.setToolTip(message)
        self._ocr_progress.setVisible(state.waiting)
        self._ocr_buttons["ocr_cancel"].setVisible(state.waiting)
        self._ocr_buttons["ocr"].setVisible(state.retryable)
        self._update_ocr_card()
        self._ocr_feedback.show()

    @property
    def ocr_document(self):
        return self.ocr_editor.document_model

    def set_ocr_document(self, document, linked):
        """卡片里显示这份识别全文；None 收起成一行状态。linked：截图上还有文字层可以互相定位。"""
        if document is not None and not document:
            document = None
        if document is not self.ocr_document:
            TranslationPreview.dismiss(self._ocr_feedback)
            self._ocr_size = None
            if self.ocr_document is not None:
                self.ocr_document.changed.disconnect(self._ocr_text_changed)
            if document is not None:
                self._ocr_progress.hide()
                choices = list(self._ocr_layouts)
                tip = "智能分段会合并段内换行，也可保留原样或合并为一行"
                if document.capture and document.capture.page is not None:
                    tip = "文档版式为只读预览，切换到其他排版可编辑文字"
                    choices.insert(0, ("文档版式", "document"))
                self._ocr_layout.setToolTip(tip)
                self._ocr_layout.set_items(choices)
            self.ocr_editor.set_document(document)
            if document is not None:
                document.changed.connect(self._ocr_text_changed)
                self._ocr_fitted = None
        self._ocr_linked = linked and document is not None
        for widget in self._ocr_full:
            widget.setVisible(document is not None)
        self._update_ocr_card()

    def _collapse_ocr(self):
        TranslationPreview.dismiss(self._ocr_feedback)
        self._ocr_feedback.hide()
        self.set_position_near(self._near)

    def expand_ocr(self):
        if self.ocr_document is None:
            return False
        if self._ocr_feedback.isHidden():
            self._ocr_feedback.show()
            self.set_position_near(self._near)
            return True
        if self.ocr_editor.isHidden():
            self._swap_text.click()
            return True
        return False

    def show_translation(self, selected):
        card = self._ocr_feedback
        if self.ocr_document.preview is not None:
            from table import CaptureReference
            panel = CaptureReference(card, self.ocr_document)
        else:
            panel = TranslationPreview.from_editor(card, self.ocr_editor, selected, compact=True)
        panel.output.ensurePolished()
        panel.output.setFixedHeight(self._translation_minimum(panel))
        card.layout().addWidget(panel)
        panel.dismissed.connect(self.schedule_position)
        panel.compactLayoutChanged.connect(self.schedule_position)
        panel.show()
        self._reposition()
        if self.ocr_document.preview is not None:
            motion.unfold_result(panel.output)
        else:
            fade_in(panel)

    @staticmethod
    def _translation_minimum(panel):
        output = panel.output
        if isinstance(output, QScrollArea):
            return T.TRANSLATION_TABLE_MIN_HEIGHT
        return round(output.fontMetrics().lineSpacing() * T.OCR_TARGET_LINES
                     + 2 * output.document().documentMargin() + T.SPACE_1)

    def resize_ocr(self, delta, edges, bounds, size):
        x, y = edges
        geo = _screen_at(bounds.center()).availableGeometry()
        dx = delta.x() * x
        dy = delta.y() * y
        dx = min(dx, bounds.left() - geo.left() if x < 0 else geo.right() - bounds.right())
        dy = min(dy, bounds.top() - geo.top() if y < 0 else geo.bottom() - bounds.bottom())
        width = max(self._button_row.width(), size.width() + dx)
        target = QSize(width, max(self._card_minimum, size.height() + dy))
        if target == self._ocr_feedback.size():
            return
        self._ocr_size = target
        # 对边锚点与宽高一起提交，不先按旧主条位置挪一次窗口。
        self.set_position_near(self._near, resize_anchor=(bounds, edges, geo))
        self._manual = self.main_position()
        self._ocr_size = self._ocr_feedback.size()

    def schedule_position(self):
        self._position_timer.start()

    def _reposition(self):
        if self.isVisible():
            self.set_position_near(self._near)

    @staticmethod
    def _measure_row(row):
        row.layout().invalidate()
        row.layout().activate()
        row.updateGeometry()

    def _fit_bodies(self, panel, room):
        # 头部、工具选项、提示和阴影不参与正文比例。两侧都放不下时允许整体平移。
        target = panel.output
        minimum = self._translation_minimum(panel)
        required = self._ocr_minimum + minimum
        body = max(required, room)
        if self._ocr_size is None:
            limit = 2 * T.OCR_BODY_MAX if isinstance(target, QScrollArea) else T.OCR_BODY_MAX
            body = min(body, max(required, limit))
        height = min(body - minimum, max(self._ocr_minimum, round(body * T.OCR_SOURCE_SHARE)))
        if self._ocr_size is None:
            height = min(height, self._ocr_preferred_height)
        target_height = body - height
        if self._ocr_size is None and not panel.task:
            # 流式追加不重排，结束后把短译文空出的高度还给原文。
            if isinstance(target, QScrollArea):
                natural = target.widget().sizeHint().height()
            else:
                natural = (target.document().lineCount() * target.fontMetrics().lineSpacing()
                           + 2 * target.document().documentMargin() + T.SPACE_1)
            target_height = min(target_height, max(minimum, round(natural)))
            height = min(self._ocr_preferred_height, body - target_height)
        target.setFixedHeight(target_height)
        return height

    def _choose_ocr_layout(self, mode):
        if self.ocr_editor.choose_layout(mode):
            self.ocr_editor.setFocus()
        self._update_ocr_card()

    def _ocr_text_changed(self):
        """编辑框按内容定高：少则不留大片空白，多于 8 行就在框内滚动。
        只在换结果、换排版时定一次，打字时不跟着变，免得工具条上下跳。"""
        fitted = self.ocr_document.layout
        if fitted == self._ocr_fitted:
            # 编辑不重算正文行数，但改完最后一处待核对文字时，提示行的空间要收回。
            card = self._ocr_feedback
            if card.isVisible() and card.height() != _row_height(card, card.width()):
                self.set_position_near(self._near)
            return
        self._ocr_fitted = fitted
        if self._near is not None and self.isVisible():
            self.set_position_near(self._near)

    def _measure_editor(self):
        editor = self.ocr_editor
        # 第一次识别出结果时卡片还没显示过，样式表里的字号尚未生效，先套上样式再量。
        editor.ensurePolished()
        line = editor.fontMetrics().lineSpacing() * 1.4
        margins = editor.contentsMargins()
        chrome = margins.top() + margins.bottom() + 2 * editor.frameWidth()
        card = self._ocr_feedback.layout().contentsMargins()
        width = (self._ocr_feedback.width() - card.left() - card.right()
                 - margins.left() - margins.right() - 2 * editor.frameWidth()
                 - editor.verticalScrollBar().sizeHint().width())
        minimum = line * T.OCR_SOURCE_LINES + 2 * editor.document().documentMargin()
        self._ocr_minimum = round(minimum + chrome)
        limit = T.OCR_BODY_MAX if self.ocr_document.preview is not None else line * 8
        height = min(max(editor.content_height(width, limit), minimum), limit)
        self._ocr_preferred_height = round(height + chrome)

    def _update_ocr_card(self):
        document = self.ocr_document
        if document is None:
            self._ocr_pending.hide()
            self._swap_text.hide()
            self._ocr_buttons["ocr_next"].hide()
            return
        self._translate.setToolTip("按文档版式翻译全文" if document.preview is not None
                                   else "离线翻译选中文字，未选中时翻译全文")
        count = len(self.ocr_editor.pending_spans())
        notes, details = [], []
        if document.preview is not None:
            for i, block in enumerate(document.capture.tables, 1):
                for (r, c), findings in block.document.findings.items():
                    for finding in findings:
                        if finding.pending and finding.kind.value == "total_mismatch":
                            details.append(f"表 {i} 第 {r+1} 行第 {c+1} 列 · {finding.message}")
            if details:
                notes.append(f"合计不符 {len(details)}（仅核本图）")
        if count:
            notes.append(f"待核对 {count} 处")
            details.append("波浪线标注了识别把握较低的文字，建议核对；无误可直接忽略。")
        self._ocr_pending.setText("\n".join(notes))
        self._ocr_pending.setToolTip("\n".join(details))
        self._ocr_pending.setVisible(bool(notes))
        self._ocr_buttons["ocr_next"].setVisible(count > 0)
        # 取消重排或别处修改排版时只同步显示，不能再触发一次确认。
        with QSignalBlocker(self._ocr_layout):
            self._ocr_layout.set_current_value(document.layout)
        self._ocr_notes.setVisible(bool(notes))

    @Slot(str)
    def refresh_icons(self, mode: str) -> None:
        """按主题重染全部图标。mode: 'light' | 'dark'。"""
        if mode not in T.THEMES:
            raise ValueError(f"unknown theme mode: {mode}")
        self._mode = mode
        self.ocr_editor.set_mode(mode)
        t = T.THEMES[mode]
        g = T.GEMINI[mode]
        self._more.setIcon(tinted_icon("more", g["text"], _ICON_SIZE))
        # Qt 自动生成的禁用图标在深色主题里几乎和正常态一样亮，禁用色自己给：弱化色再往底色淡一半。
        muted, base = QColor(t["muted_foreground"]), QColor(t["popover"])
        disabled = QColor((muted.red() + base.red()) // 2, (muted.green() + base.green()) // 2,
                          (muted.blue() + base.blue()) // 2).name()
        for btn_id, btn in self._buttons.items():
            name = self._icon_names[btn_id]
            icon = tinted_icon(name, g["text"], _ICON_SIZE, QIcon())
            btn.setIcon(tinted_icon(name, disabled, _ICON_SIZE, icon, QIcon.Disabled))
        for caret in self._carets:
            caret.setIcon(tinted_icon("chevron-down", g["note"], _CARET_SIZE))
        for action, icon_name in self._menu_icons:
            action.setIcon(menu_icon(icon_name))
        self.update()  # 卡片背景色也在 paintEvent 里取自主题，需重绘

    def set_longshot_visible(self, visible: bool) -> None:
        # 历史帧和贴图没有实时滚动目标。主条按钮由 _fit_rows 按菜单项和屏宽同步。
        self._overflow["longshot"].setVisible(visible)

    def set_undo_hint(self, *, trimming=False):
        self._buttons["undo"].setToolTip(
            "撤销去白边 (Ctrl+Z)" if trimming else "撤销 (Ctrl+Z)，重做 (Ctrl+Y) 或 Ctrl+Shift+Z")

    def set_undo_enabled(self, enabled: bool) -> None:
        self._buttons["undo"].setEnabled(enabled)

    def set_copy_text_selected(self, selected: bool):
        # 选字时 Ctrl+C 只复制文字不结束，只有按钮和 Enter 会复制文字并结束。
        label = "复制选中文字" if selected else "复制截图"
        button = self._buttons[CONFIRM_ID]
        button.setText("复制文字" if selected else label)
        button.setAccessibleName(label)
        button.setToolTip(f"{label}并结束（{'Enter' if selected else 'Ctrl+C / Enter'}）")

    def set_tool(self, tool_id: str) -> None:
        """程序化选中标注工具，与用户点击发出同样的信号。tool_id 也可以是组 id，如 "geo"。"""
        self._pick(tool_id)

    def mark_tool(self, tool_id: str, *, scanning=False) -> None:
        """画布换了工具后同步按钮选中态和组按钮图标，不发信号。"""
        group = _GROUP_OF.get(tool_id)
        if tool_id == _SCAN_COMMAND[0]:
            group = "mosaic"
            self._show_scan(scanning)
        elif group is None:
            self._uncheck_tools()
            return
        else:
            self._restore_mosaic()
            if tool_id != self._variant[group]:
                self._variant[group] = tool_id
                get_settings().setValue(f"annotation/{group}_tool", tool_id)
                self._show_variant(group)
        self._buttons[group].setChecked(True)
        self._pill.track(self._buttons[group])

    def selected_tool(self) -> str | None:
        """当前选中的工具 id，未选返回 None。"""
        checked = self._tool_group.checkedButton()
        if checked is None:
            return None
        return checked.property("tool_id")

    def _restore_mosaic(self):
        if self._buttons["mosaic"].property("tool_id") == _SCAN_COMMAND[0]:
            self._smart_progress.hide()
            self._show_variant("mosaic")

    def _uncheck_tools(self):
        self._restore_mosaic()
        self._pill.track(None)
        self._tool_group.setExclusive(False)
        for button in self._tool_group.buttons():
            button.setChecked(False)
        self._tool_group.setExclusive(True)

    def clear_selection(self):
        """画布进入选择模式时清除工具高亮，不再触发绘制工具。"""
        self._uncheck_tools()
        if self._options is not None:
            self._options.hide()

    def set_options_widget(self, widget):
        """工具配置跟随浮动面板，避免挤占截图画布。"""
        self._options = widget
        widget.installEventFilter(self)
        self._root_layout.insertWidget(1, widget, 0, Qt.AlignLeft)
        widget.setVisible(bool(self.selected_tool()))

    def _set_options_above(self, above):
        """工具条在选区上方时把二级面板和识别状态移到按钮行上面：贴着选区的始终是按钮行，展开收起不挪动它。"""
        if above == self._options_above:
            return
        self._options_above = above
        rows = [self._button_container, self._options, self._ocr_feedback]
        for row in rows:
            if row is not None:
                self._root_layout.removeWidget(row)
        for row in reversed(rows) if above else rows:
            if row is not None:
                self._root_layout.addWidget(row, 0, Qt.AlignLeft if row is self._options else Qt.Alignment())

    def manual_position(self) -> QPoint | None:
        """用户拖到的主条位置；没拖过为 None。框选阶段的工具条换成标注窗口的工具条时要接着用。"""
        return self._manual

    def set_manual_position(self, pos: QPoint | None) -> None:
        self._manual = pos

    def main_position(self) -> QPoint:
        row = self._button_row.mapToGlobal(QPoint())
        return QPoint(row.x() - self._root_layout.contentsMargins().left(), row.y())

    def keep_position(self) -> None:
        """拖动结束：记下主条位置，再按新位置重新决定二级面板放在哪一侧。"""
        self._manual = self.main_position()
        self.set_position_near(self._near)

    def reset_position(self) -> None:
        self._manual = None
        self.set_position_near(self._near)

    def _fit_rows(self, geo):
        dense = geo.height() < T.OVERLAY_DENSE_HEIGHT
        pad = T.OVERLAY_SPACING if dense else T.OVERLAY_PAD
        gap = T.OVERLAY_SPACING if dense else T.SPACE_2
        self._root_layout.setContentsMargins(T.SPACE_2, pad, T.SPACE_2, pad if dense else pad + T.SPACE_1)
        margins = self._root_layout.contentsMargins()
        available = geo.width() - margins.left() - margins.right()
        compact = available < T.OVERLAY_COMPACT_WIDTH
        for key, action in self._overflow.items():
            self._buttons[key].setVisible(action.isVisible() and not compact)
        self._more.setVisible(compact)
        controls = self._button_row.layout()
        controls.setDirection(QHBoxLayout.LeftToRight)
        wrap = controls.sizeHint().width() > available
        if wrap:
            controls.setDirection(QHBoxLayout.TopToBottom)
        # 折行后用足可用宽度，给待核对提示留出空间；加载和出结果共用主条两侧边界。
        width = available if wrap else controls.sizeHint().width()
        self._button_row.setFixedSize(width, controls.sizeHint().height() if wrap else T.OVERLAY_HEIGHT)
        controls.activate()
        self._button_row.updateGeometry()
        if self._ocr_size is not None:
            width = min(available, max(width, self._ocr_size.width()))
        elif self.ocr_document is not None and self.ocr_document.preview is not None:
            width = max(width, min(round(available * .8), self.ocr_editor.preferred_width()))
        self._ocr_feedback.setFixedWidth(width)
        if self._options is not None and not self._options.isHidden():
            self._options.layout().setContentsMargins(T.SPACE_2, pad, T.SPACE_2, pad)
            self._options.fit_width(available)
            self._measure_row(self._options)
        return pad, gap

    def expanded_height(self, geo):
        # 初次显示前也要按主题后的控件尺寸判断折行。
        self.ensurePolished()
        for widget in self._options.findChildren(QWidget):
            widget.ensurePolished()
        self._options.layout().activate()
        self._fit_rows(geo)
        return self.sizeHint().height()

    def scroll_height(self, expanded):
        # 换工具时 sizeHint 可能仍按上一套控件折行；只有 OCR 卡片需要另计高度。
        return expanded if self._ocr_feedback.isHidden() else max(expanded, self.sizeHint().height())

    def _card_chrome(self, pad, gap, available):
        """按最终宽度计算非滚动区，正文高度不依赖上一帧是双栏还是单栏。"""
        card = self._ocr_feedback
        inset = T.GEMINI_METRICS["rowPadding"]
        card.layout().setContentsMargins(inset, pad, inset, gap)
        card.layout().setSpacing(gap)
        narrow = card.width() < T.OCR_CARD_WIDTH
        self._ocr_header.setDirection(QHBoxLayout.TopToBottom if narrow else QHBoxLayout.LeftToRight)
        width = card.width() - 2 * inset
        notes = not self._ocr_pending.isHidden()
        notes_height = _row_height(self._ocr_notes, width) + gap if notes else 0
        fixed = pad + gap + _row_height(self._ocr_header, width) + gap + notes_height
        panel = next((p for p in card.findChildren(TranslationPreview) if p.isVisible()), None)
        minimum = 0
        if panel:
            panel.layout().setContentsMargins(0, gap, 0, 0)
            panel.layout().setSpacing(gap)
            panel.title.setVisible(not narrow)
            # 切到原文时译文说明也会隐藏。按内容算双正文所需高度，不能沿用上一帧显隐状态。
            details = sum(_row_height(label, width) + gap for label in (panel.status, panel.error) if label.text())
            fixed += 3 * gap + _row_height(panel.layout().itemAt(0), width) + details
            minimum = self._translation_minimum(panel)
        self._measure_editor()
        self._card_minimum = fixed + self._ocr_minimum + minimum
        single = bool(panel and self._card_minimum > available)
        if not single:
            self._swap_text.setChecked(False)
        source = self._swap_text.isChecked()
        self._swap_text.setText("查看译文" if source else "查看原文")
        self._swap_text.setVisible(single)
        self._translate.setVisible(not single)
        self.ocr_editor.setVisible(not single or source)
        self._ocr_notes.setVisible(notes and not single)
        if panel:
            panel.set_body_visible(not source)
        if single:
            # 两个编辑器都保留，矮屏只展示一个正文，避免切换时丢选区。
            fixed -= gap + notes_height
            if source:
                fixed -= details
            self._card_minimum = fixed + (self._ocr_minimum if source else minimum)
        return fixed, panel

    def set_position_near(self, rect: QRect, *, resize_anchor=None) -> None:
        """主条只按自身尺寸锚定选区，二级面板靠屏幕边缘时独立换侧或横移。"""
        # 先让主题确定分隔线和按钮的实际宽度，否则第一次显示前后主条中心会偏移。
        self._position_timer.stop()
        self.ensurePolished()
        self._near = QRect(rect)
        if resize_anchor:
            bounds, edges, geo = resize_anchor
        else:
            anchor = self._manual if self._manual is not None else rect.center()
            geo = _screen_at(anchor).availableGeometry()
        pad, gap = self._fit_rows(geo)
        margins = self._root_layout.contentsMargins()
        bar = self._button_row.size()
        bar_width = bar.width() + margins.left() + margins.right()
        width = bar_width
        outside = bar.height() + margins.top() + margins.bottom() + _CARD_GAP
        if self._options is not None and not self._options.isHidden():
            outside += self._options.sizeHint().height() + _CARD_GAP
            width = max(width, self._options.sizeHint().width() + margins.left() + margins.right())
        card = self._ocr_feedback
        has_card = self.ocr_document is not None and not card.isHidden()
        if not card.isHidden():
            width = max(width, card.width() + margins.left() + margins.right())
        if has_card:
            fixed, panel = self._card_chrome(pad, gap, geo.height() - outside)
        if self._manual is not None:
            bar_y = max(geo.top() + margins.top(),
                        min(self._manual.y(), geo.bottom() + 1 - margins.bottom() - bar.height()))
            # 拖到选区中线以上就当作在选区上方，二级面板照样朝外展开。
            bar_above = bar_y + bar.height() // 2 < rect.center().y()
        else:
            bar_y = rect.bottom() + _GAP + margins.top()
            above_y = rect.top() - _GAP - margins.bottom() - bar.height()
            bar_above = bar_y + bar.height() + margins.bottom() > geo.bottom() + 1
            # 识别全文卡片很高：下方连卡片放不下、上方放得下时整条翻到选区上方，卡片不压住截图（Clay 2026-11-05 定）。
            # 二级面板不这样做：换工具时主条跳到另一边太晃。
            card_height = 0
            if has_card:
                # 复位时按未压缩的正文估算，手拖时的限高只适用于原来的锚点。
                card_height = fixed + self._ocr_preferred_height + _CARD_GAP
            if card_height and not bar_above and bar_y + bar.height() + card_height + margins.bottom() > geo.bottom() + 1:
                bar_above = above_y - card_height - margins.top() >= geo.top()
            if bar_above:
                bar_y = max(geo.top() + margins.top(), above_y)
        # 二级面板放在主条背向选区的一侧，不遮住截图；那一侧放不下才换到另一侧。
        below = geo.bottom() + 1 - bar_y + margins.top()
        above = bar_y + bar.height() + margins.bottom() - geo.top()
        # 手拖主条到屏幕中间时，两边可能都容不下全文和选项。只缩短可滚动正文，保持主条锚点。
        if has_card:
            room = max(above, below) - outside - fixed
            if self._ocr_size is not None:
                room = min(geo.height() - outside, self._ocr_size.height()) - fixed
            if panel and self._swap_text.isHidden():
                height = self._fit_bodies(panel, room)
            else:
                height = max(room, self._ocr_minimum)
                if self._ocr_size is None:
                    height = min(self._ocr_preferred_height, height)
                if panel:
                    panel.output.setFixedHeight(max(self._translation_minimum(panel), room))
            self.ocr_editor.setFixedHeight(height)
            if panel:
                self._measure_row(panel)
        if not card.isHidden():
            self._measure_row(card)
        wanted_x = self._manual.x() if self._manual is not None else rect.center().x() - bar_width // 2
        anchor_x = max(geo.left(), min(wanted_x, geo.right() - bar_width + 1))
        x = max(geo.left(), min(anchor_x, geo.right() - width + 1))
        # 宽面板向左移时只补主条左侧留白，拉边则由对边锚定整窗。
        self._button_layout.setContentsMargins(0 if resize_anchor else anchor_x - x, 0, 0, 0)
        self._button_layout.activate()
        self._button_container.updateGeometry()
        self._root_layout.invalidate()
        size = self.sizeHint()
        if resize_anchor:
            x = bounds.right() + 1 - size.width() if edges[0] < 0 else bounds.left()
            y = bounds.bottom() + 1 - size.height() if edges[1] < 0 else bounds.top()
        else:
            self._set_options_above(size.height() <= above if bar_above else size.height() > below)
            y = (bar_y + bar.height() + margins.bottom() - size.height() if self._options_above
                 else bar_y - margins.top())
        y = max(geo.top(), min(y, geo.bottom() + 1 - size.height()))
        target = QRect(QPoint(x, y), size)
        if self.geometry() != target:
            self.setGeometry(target)
        self._root_layout.activate()
        if has_card and self._ocr_fitted is None:
            # 先落实视口和滚动条，避免自动滚动被铺开动效误当作用户交互。
            self._ocr_fitted = self.ocr_document.layout
            fade_in(self.ocr_editor.viewport(), T.OCR_FADE_MS)
        self._reveal_options()
        self.update()


if __name__ == "__main__":
    # 自查 demo：offscreen 可跑，抓图 + 程序化触发信号验证。
    import sys

    from PySide6.QtWidgets import QApplication

    from styles import apply_theme

    app = QApplication(sys.argv)
    mode = "dark" if "--dark" in sys.argv else "light"
    apply_theme(app, mode)

    panel = FloatPanel(mode=mode)
    panel.toolSelected.connect(lambda tid: print("toolSelected:", tid))
    panel.actionTriggered.connect(lambda aid: print("actionTriggered:", aid))

    panel.set_position_near(QRect(400, 300, 800, 600))
    panel.show()
    app.processEvents()
    print("geometry:", panel.geometry().getRect())

    # 程序化触发：选中矩形工具 + 点保存 + 切换主题重染
    panel.set_tool("rect")
    print("selected_tool:", panel.selected_tool())
    panel._buttons["save"].click()
    panel._buttons["confirm"].click()
    panel.refresh_icons("dark" if mode == "light" else "light")
    panel.refresh_icons(mode)
    app.processEvents()

    out = f"/tmp/toolbar_{mode}.png"
    panel.grab().save(out)
    print("saved:", out)
