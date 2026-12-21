# QSS 主题生成器：唯一的样式表出口。
# 用法：apply_theme(app, "light" | "dark" | "system")
# 业务代码不许手写 setStyleSheet，一律走这里。

import ctypes
import hashlib
import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from . import tokens as T
from .resources import icon_source, tint_svg

# QSS 的 image: url() 只认文件，源图更新时必须换 URL，避免沿用上一版本的缓存。
_TINTED_DIR = Path(tempfile.gettempdir()) / "gridstruct-v2-icons"


def _icon_url(name: str, color: str) -> str:
    source = icon_source(name)
    digest = hashlib.sha256(source).hexdigest()
    path = _TINTED_DIR / f"{name}-{digest}-{color.lstrip('#')}.svg"
    if not path.exists():
        _TINTED_DIR.mkdir(exist_ok=True)
        path.write_bytes(tint_svg(source, color))
    # QSS url() 要正斜杠，Windows 路径需转换。
    return path.as_posix()


def build_qss(t: dict) -> str:
    m = T.GEMINI_METRICS
    workbench_note = m["noteSize"] - 1
    r = T.RADIUS_MD
    g = T.GEMINI['dark' if t == T.DARK else 'light']
    selected, selected_text = g['selected'], g['text']
    table_text = t['table_selection_text']
    return f"""
/* ===== 基础控件 ===== */
QWidget {{
    background-color: {t['background']};
    color: {t['foreground']};
    font-size: {T.FONT_MD}px;
}}
QLabel {{
    background: transparent;
}}
QLabel[class="title"], QLabel[class="grouptitle"] {{
    font-size: {T.FONT_LG}px;
    font-weight: 600;
}}
QLabel[class="muted"] {{
    color: {t['muted_foreground']};
    font-size: {T.FONT_SM}px;
}}
QLabel[class="error"] {{
    color: {t['error_text']};
    font-size: {T.FONT_SM}px;
}}
QLabel#FailedPagesLink {{
    color: {t['error_text']};
    font-size: {T.FONT_SM}px;
    padding-right: {T.SPACE_2}px;
}}

/* ===== 按钮 =====
   裸 QPushButton 默认是 outline：一个窗口只应有一个主按钮，必须显式声明 class=primary。
   所有按钮常驻 1px 边框（填充类为透明），hover 时尺寸不跳。 */
QPushButton {{
    background-color: transparent;
    color: {t['foreground']};
    border: 1px solid {t['border']};
    border-radius: {r}px;
    padding: 7px 15px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {t['accent']};
    color: {t['accent_foreground']};
}}
QPushButton:pressed {{
    background-color: {t['secondary_hover']};
}}
QPushButton:disabled {{
    background-color: transparent;
    color: {t['muted_foreground']};
    border-color: {t['border']};
}}
QPushButton[class="primary"] {{
    background-color: {t['primary']};
    color: {t['primary_foreground']};
    border-color: transparent;
}}
QPushButton[class="primary"]:hover, QPushButton[class="primary"]:pressed {{
    background-color: {t['primary_hover']};
    color: {t['primary_foreground']};
}}
QPushButton[class="secondary"] {{
    background-color: {t['secondary']};
    color: {t['secondary_foreground']};
    border-color: transparent;
}}
QPushButton[class="secondary"]:hover, QPushButton[class="secondary"]:pressed {{
    background-color: {t['secondary_hover']};
    color: {t['secondary_foreground']};
}}
QPushButton[class="ghost"] {{
    border-color: transparent;
}}
QPushButton[class="destructive"] {{
    background-color: {t['destructive']};
    color: {t['destructive_foreground']};
    border-color: transparent;
}}
QPushButton[class="destructive"]:hover, QPushButton[class="destructive"]:pressed {{
    background-color: {t['destructive_hover']};
    color: {t['destructive_foreground']};
}}
QPushButton[class="primary"]:disabled, QPushButton[class="secondary"]:disabled,
QPushButton[class="destructive"]:disabled {{
    background-color: {t['muted']};
    color: {t['muted_foreground']};
    border-color: transparent;
}}

/* ===== 区域录制和预览 ===== */
QWidget#RecordCard {{ background: transparent; }}
QWidget#RecordCard QLabel {{ color: {g['text']}; }}
QWidget#RecordCard QLabel#RecordPrimary {{ color: {m['white']}; }}
QWidget#RecordCard QLabel#RecordInfo {{ color: {g['note']}; }}
QWidget#RecordCard QLabel#RecordClock {{ font-size: {m['titleSize']}px; font-weight: 500; }}
QWidget#RecordCard QPushButton, QWidget#RecordFormats {{
    background: {g['pill']}; color: {g['text']}; border: none;
    border-radius: {m['control']//2}px; padding: 0; font-size: {m['buttonSize']}px; font-weight: 500;
}}
QWidget#RecordCard QPushButton:hover {{ background: {g['hover']}; }}
QWidget#RecordCard QPushButton:pressed {{ background: {g['selected']}; }}
QWidget#RecordCard QPushButton[class="primary"] {{
    background: {g['copy']}; color: {m['white']};
}}
QWidget#RecordCard QPushButton[class="primary"]:hover,
QWidget#RecordCard QPushButton[class="primary"]:pressed {{ background: {g['copyHover']}; }}
QWidget#RecordCard QPushButton:disabled {{ background: {g['card']}; color: {g['note']}; }}
QWidget#RecordCard QWidget#RecordFormats QPushButton {{
    background: transparent; border-radius: {T.WORKBENCH_SEGMENT_HEIGHT//2}px;
}}
QWidget#RecordCard QWidget#RecordFormats QPushButton:hover {{ background: {g['hover']}; }}
QWidget#RecordCard QWidget#RecordFormats QPushButton:checked {{ background: {g['selected']}; }}

/* ===== 长截图悬浮卡 ===== */
QWidget#LongShotBar {{ background: transparent; }}
QWidget#LongShotBar QLabel {{ color: {g['text']}; }}
QWidget#LongShotBar QLabel#LongShotSize {{ color: {g['note']}; font-size: {m['noteSize']}px; }}
QWidget#LongShotBar QLabel#LongShotPreview {{
    background: {g['card']}; border-radius: {T.RADIUS_LG}px;
}}
QWidget#LongShotBar QPushButton {{
    background: {g['pill']}; color: {g['text']}; border: none;
    border-radius: {m['control']//2}px; padding: 0; font-size: {m['buttonSize']}px; font-weight: 500;
}}
QWidget#LongShotBar QPushButton:hover {{ background: {g['hover']}; }}
QWidget#LongShotBar QPushButton:pressed {{ background: {g['selected']}; }}
QWidget#LongShotBar QPushButton[class="primary"] {{
    background: {g['copy']}; color: {m['white']};
}}
QWidget#LongShotBar QPushButton[class="primary"]:hover,
QWidget#LongShotBar QPushButton[class="primary"]:pressed {{ background: {g['copyHover']}; }}
QWidget#LongShotBar QPushButton:disabled {{ background: {g['card']}; color: {g['note']}; }}

/* ===== 工具条按钮（标注工具条用）===== */
QToolButton {{
    background-color: transparent;
    color: {t['foreground']};
    border: none;
    border-radius: {T.RADIUS_SM}px;
    padding: 6px;
}}
QToolButton:hover {{
    background-color: {t['accent']};
}}
QToolButton:checked {{
    background-color: {t['secondary']};
    border: 1px solid {t['border']};
    padding: 5px;
}}
QToolButton:disabled {{
    color: {t['muted_foreground']};
}}

/* 选中底块由 ui/motion.py 的 SelectionPill 画并滑动，按钮自己不再画选中底色 */
QToolButton[pill="true"]:checked {{
    background-color: transparent;
    border: none;
    padding: 6px;
}}

/* ===== 输入框 ===== */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit#OCRFullText {{
    background-color: {t['background']};
    border: 1px solid {t['input']};
    border-radius: {r}px;
    padding: 7px 10px;
    selection-background-color: {t['primary']};
    selection-color: {t['primary_foreground']};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit#OCRFullText:focus {{
    border: 1px solid {t['ring']};
}}
QComboBox:hover, QSpinBox:hover {{
    border-color: {t['muted_foreground']};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
    color: {t['muted_foreground']};
    background-color: {t['muted']};
}}
/* 数字框不显示上下按钮（Qt 默认箭头在自定义边框下会画残），改用滚轮或直接输入。
   Qt 坑：只写 width: 0 会把输入区一起压成 1px，必须同时指定 origin 和 height。 */
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    width: 0px;
    height: 0px;
    border: none;
}}
QGraphicsView {{
    background-color: {t['background']};
    color: {t['foreground']};
    border: none;
    padding: 0;
}}
QFrame#PinSummary {{
    background: {g['pill']};
    border-radius: {T.WORKBENCH_PILL_HEIGHT // 2}px;
}}
QFrame#PinSummary > QFrame {{ background: transparent; }}
QGraphicsView#PinImageView {{ background: transparent; }}
QComboBox {{
    padding-right: 28px;
    selection-background-color: {g['selected']};
    selection-color: {g['text']};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    image: url({_icon_url("chevron-down", t["muted_foreground"])});
    width: 14px;
    height: 14px;
}}
QComboBox::down-arrow:disabled {{
    image: url({_icon_url("chevron-down", t["border"])});
}}
QComboBox QAbstractItemView {{
    background-color: {g['sheet']};
    color: {g['text']};
    border: {T.HAIRLINE}px solid {g['edge']};
    border-radius: {T.OPTION_RADIUS}px;
    padding: {T.MENU_PADDING}px;
    outline: none;
    selection-background-color: {g['selected']};
    selection-color: {g['text']};
}}
QProgressBar {{
    border: 1px solid {t['border']};
    border-radius: {r}px;
    background: {t['secondary']};
    text-align: center;
    min-height: 16px;
}}
QProgressBar::chunk {{
    background: {t['primary']};
    border-radius: {r}px;
}}
/* ===== 对话框 ===== */
QDialog {{
    background-color: {t['card']};
}}
QDialog#SettingsWindow {{ background-color: {g['canvas']}; }}

/* ===== 复选 / 单选 ===== */
QCheckBox, QRadioButton {{
    background: transparent;
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {t['muted_foreground']};
    border-radius: {T.RADIUS_SM}px;
    background: {t['background']};
}}
QCheckBox::indicator:hover {{
    border-color: {t['foreground']};
}}
QCheckBox::indicator:checked {{
    background: {t['primary']};
    border-color: {t['primary']};
    image: url({_icon_url("check", t["primary_foreground"])});
}}
QCheckBox::indicator:focus, QCheckBox::indicator:checked:focus {{
    width: 14px; height: 14px;
    border: 2px solid {t['table_focus']};
}}
QCheckBox::indicator:disabled {{
    border-color: {t['border']};
    background: {t['muted']};
}}
QCheckBox:disabled {{
    color: {t['muted_foreground']};
}}

/* ===== 滑杆 ===== */
QSlider::groove:horizontal {{
    height: 4px;
    background: {t['secondary']};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 14px; height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: {t['primary']};
}}

QSlider#ImageZoom::groove:horizontal {{
    height: 2px;
    background: {g['scrollThumb']};
    border-radius: 1px;
}}
QSlider#ImageZoom::handle:horizontal {{
    width: 10px; height: 10px;
    margin: -4px 0;
    border-radius: 5px;
    background: {g['note']};
}}

/* AppScrollBar：视图内部创建的滚动条也共用，显式清空两段翻页轨道。 */
QScrollBar:vertical, QScrollBar:horizontal {{
    background: transparent; border: none; margin: 0; padding: 0;
}}
QScrollBar:vertical {{ width: {T.SCROLL_EXTENT}px; }}
QScrollBar:horizontal {{ height: {T.SCROLL_EXTENT}px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {g['scrollThumb']}; border-radius: {T.SCROLL_EXTENT // 2}px;
}}
QScrollBar::handle:vertical {{ min-height: {T.SCROLL_MIN}px; }}
QScrollBar::handle:horizontal {{ min-width: {T.SCROLL_MIN}px; }}
QScrollBar::handle:hover {{ background: {g['note']}; }}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent; border: none;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    background: transparent; border: none; width: 0; height: 0;
}}

/* ===== Tab ===== */
QTabWidget::pane {{
    border: 1px solid {t['border']};
    border-radius: {r}px;
    background: {t['card']};
}}
QTabBar::tab {{
    background: transparent;
    color: {t['muted_foreground']};
    padding: 8px 14px;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{
    color: {t['foreground']};
    border-bottom: 2px solid {t['primary']};
    font-weight: 500;
}}

/* ===== 列表 ===== */
QListView#AppOptions, QListView#AppOptions > QWidget {{
    background: transparent; border: none; outline: none; padding: 0;
}}
QListWidget {{
    background: {t['card']};
    border: 1px solid {t['border']};
    border-radius: {r}px;
    padding: 4px;
}}
QListWidget::item {{
    border-radius: {T.RADIUS_SM}px;
    padding: 6px 8px;
}}
QListWidget::item:selected {{
    background: {t['accent']};
    color: {t['accent_foreground']};
}}
QListWidget::item:hover {{
    background: {t['accent']};
}}

/* ===== 分组框 ===== */
QGroupBox {{
    border: 1px solid {t['border']};
    border-radius: {T.RADIUS_LG}px;
    margin-top: 12px;
    padding-top: 8px;
    font-weight: 500;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {t['foreground']};
    background: transparent;
}}

/* ===== 菜单 / 浮层 ===== */
QMenu, QWidget#TableWorkbench QWidget#CardSpace QMenu, QWidget#TableWorkbench QMenu {{
    icon-size: {T.ICON_SIZE}px;
    background-color: {g['sheet']};
    color: {g['text']};
    font-size: {m['bodySize']}px;
    border: {T.HAIRLINE}px solid {g['edge']};
    border-radius: {T.OVERLAY_RADIUS}px;
    padding: {T.MENU_PADDING}px;
    selection-background-color: {g['hover']};
    selection-color: {g['text']};
}}
QWidget#TableWorkbench QMenu, QWidget#TableWorkbench QWidget#CardSpace QMenu {{
    background: transparent; border: none; padding: 12px 12px 16px;
    font-size: {m['buttonSize']}px;
}}
QMenu::item {{
    min-height: {m['control'] - 2 * T.MENU_ROW_PADDING}px;
    border-radius: {T.TOOL_RADIUS}px;
    padding: {T.MENU_ROW_PADDING}px {T.MENU_TRAILING}px {T.MENU_ROW_PADDING}px {T.MENU_INSET}px;
}}
QMenu::icon {{
    left: {T.SPACE_2}px; width: {T.ICON_SIZE}px; height: {T.ICON_SIZE}px;
}}
QMenu::item:disabled {{ color: {g['note']}; }}
QMenu::item:selected:enabled {{ background: {g['hover']}; color: {g['text']}; }}
QMenu::item:checked:enabled {{
    background: {g['selected']}; color: {g['text']};
}}
/* 左侧已有动作图标时，Qt 会省略勾选列。把勾移至快捷键右侧。 */
QMenu#ActionChecks::item:checked {{
    background-image: url({_icon_url("check", g["text"])});
    background-position: right center;
    background-origin: padding;
    background-repeat: no-repeat;
}}
QMenu::separator {{
    height: {T.HAIRLINE}px;
    background: {g['line']};
    margin: {T.MENU_PADDING}px {T.MENU_INSET}px;
}}
QMenu::right-arrow {{
    image: url({_icon_url('chevron-right', g['text'])});
    width: {T.ICON_SIZE}px;
    height: {T.ICON_SIZE}px;
}}

/* ===== Tooltip ===== */
QToolTip {{
    background-color: {t['primary']};
    color: {t['primary_foreground']};
    border: none;
    border-radius: {T.RADIUS_SM}px;
    padding: 4px 8px;
    font-size: {T.FONT_SM}px;
}}

/* ===== FloatPanel 浮动工具条 ===== */
/* 注：面板本体的圆角卡片背景由 FloatPanel.paintEvent 手绘
   （WA_TranslucentBackground 下 QSS 不绘制自身背景），颜色取自 tokens */
/* 卡片里的行容器都不能自己铺底：普通 QWidget 会按上面的全局规则画方形底色，
   四个直角从圆角卡片里露出来，看着就是圆角发毛、不平滑。 */
QFrame#TranslationPreview {{
    background: {t['popover']};
    border: 1px solid {t['border']};
    border-radius: {T.RADIUS_LG}px;
}}
QWidget#FloatPanelRow, QWidget#FloatPanelBar, QWidget#FloatPanelCard,
QWidget#ToolOptions, QWidget#OptionRow, QWidget#OCRNotes, QWidget#PickerPanel, QFrame#SegmentGroup {{
    background: transparent;
}}
QWidget#FloatPanelRow QToolButton, QWidget#ToolOptions QToolButton {{
    border: none; border-radius: {T.TOOL_RADIUS}px;
    color: {g['text']}; font-size: {m['bodySize']}px;
    padding: 0;
}}
QWidget#FloatPanelRow QToolButton:hover, QWidget#ToolOptions QToolButton:hover {{
    background: {g['hover']};
}}
QFrame#FloatPanelSeparator, QFrame#OptionSeparator {{
    background: {g['edge']}; border: none;
    min-width: {T.HAIRLINE}px; max-width: {T.HAIRLINE}px;
    margin: 0 {T.TOOL_SEPARATOR_MARGIN}px;
}}
QFrame#FloatPanelSeparator {{
    background: {g['scrollThumb']};
}}
QToolButton#ToolCaret:hover, QToolButton#ToolCaret:pressed {{
    background: {g['hover']};
    border-radius: {T.RADIUS_SM}px;
}}
QWidget#ToolOptions QLabel {{
    color: {g['note']}; font-size: {T.FONT_MD}px;
}}
QWidget#FloatPanelCard QLabel, QScrollArea#OCRSummary QAbstractButton {{
    color: {g['note']}; font-size: {T.OCR_NOTE_SIZE}px;
}}
QFrame#OCRDefinition {{
    background: {g['sheet']}; border: {T.HAIRLINE}px solid {g['edge']};
    border-radius: {T.OVERLAY_RADIUS}px;
}}
QFrame#OCRDefinition QLabel#OCRMeaning {{ color: {g['text']}; font-size: {m['bodySize']}px; }}
QWidget#FloatPanelCard QLabel#OCRStatus, QWidget#FloatPanelCard QLabel#OCRPending {{
    background: transparent; color: {g['note']}; padding: 0; font-size: {T.OCR_NOTE_SIZE}px;
}}
QScrollArea#OCRSummary {{
    background: transparent; border: none;
}}
QScrollArea#OCRSummary > QWidget, QWidget#OCRSummaryRow {{
    background: transparent;
}}
QWidget#FloatPanelCard QLabel[class="error"] {{ color: {g['error']}; }}
QWidget#FloatPanelCard QPlainTextEdit QWidget {{ background: transparent; }}
QWidget#FloatPanelCard QTextEdit#OCRFullText, QWidget#FloatPanelCard QPlainTextEdit {{
    background: transparent; color: {g['text']}; padding: 0; border: none;
    font-size: {m['bodySize']}px;
}}
QWidget#FloatPanelCard QFrame#TranslationPreview {{
    background: transparent; border: none;
}}
QWidget#FloatPanelCard QToolButton, QWidget#FloatPanelCard QPushButton,
QWidget#FloatPanelCard QComboBox, QWidget#ToolOptions QSpinBox {{
    background: {g['pill']}; color: {g['text']};
    font-size: {m['bodySize']}px; min-height: {m['control']}px;
    border: none; border-radius: {m['control']//2}px; padding: 0 {T.SPACE_3}px;
}}
QWidget#FloatPanelCard QToolButton {{ background: transparent; padding: 0 {T.SPACE_1}px; }}
QWidget#FloatPanelCard QComboBox {{
    padding-right: {T.MENU_TRAILING}px;
}}
QWidget#ToolOptions QSpinBox {{
    min-width: {m['caption']}px; max-width: {m['caption'] + T.SPACE_3}px;
    padding: 0 {T.SPACE_1}px;
}}
QWidget#FloatPanelCard QToolButton:hover, QWidget#FloatPanelCard QPushButton:hover,
QWidget#FloatPanelCard QComboBox:hover, QWidget#ToolOptions QSpinBox:hover {{ background: {g['hover']}; }}
QWidget#FloatPanelCard QFrame#TranslationPreview QPushButton,
QWidget#FloatPanelCard QFrame#TranslationPreview QComboBox {{
    background: {g['search']};
}}
QWidget#FloatPanelCard QFrame#TranslationPreview QPushButton:hover,
QWidget#FloatPanelCard QFrame#TranslationPreview QComboBox:hover {{
    background: {g['selected']};
}}
QWidget#FloatPanelCard QPushButton:disabled {{ color: {g['note']}; }}
QWidget#ToolOptions QToolButton#OptionPicker {{
    background: {g['pill']}; border-radius: {m['control']//2}px;
    padding: 0 {T.MENU_TRAILING}px 0 {T.SPACE_2}px;
    min-height: {m['control']}px;
}}
QWidget#ToolOptions QToolButton#OptionPicker:hover {{ background: {g['hover']}; }}
QToolButton#OptionPicker::menu-indicator {{
    image: url({_icon_url("chevron-down", g["text"])});
    subcontrol-origin: padding; subcontrol-position: center right;
    right: {T.MENU_PADDING}px; width: {T.CARET_SIZE}px; height: {T.CARET_SIZE}px;
}}
QWidget#ToolOptions QToolButton#PickerItem {{
    color: {g['text']}; min-height: {m['control']}px;
    padding: 0 {T.SPACE_3}px; text-align: left;
}}
QWidget#ToolOptions QToolButton#RedactionMode {{ padding: 0 {T.SPACE_2}px; }}
QWidget#ToolOptions QToolButton#RedactionMode:checked {{ background: {g['redactionSelected']}; }}
QWidget#ToolOptions QToolButton#PickerItem:focus {{ background: {g['hover']}; }}
QWidget#ToolOptions QToolButton#PickerItem:checked,
QWidget#ToolOptions QToolButton#Segment:checked {{ background: {g['selected']}; }}
QWidget#ToolOptions QToolButton#Segment[pill="true"]:checked,
QWidget#FloatPanelRow QToolButton[pill="true"]:checked,
QWidget#ToolOptions QToolButton#Swatch:checked {{ background: transparent; }}
QWidget#ToolOptions QToolButton#Swatch, QWidget#ToolOptions QToolButton#Segment,
QWidget#ToolOptions QToolButton#MoreOptions {{
    min-width: {T.SWATCH_SIZE}px; min-height: {T.SWATCH_SIZE}px;
}}
QWidget#ToolOptions QToolButton#Swatch {{ border-radius: {T.SWATCH_SIZE//2}px; }}
QWidget#FloatPanelCard QComboBox::down-arrow {{
    image: url({_icon_url("chevron-down", g["text"])});
}}
QToolButton#MoreOptions::menu-indicator, QToolButton#ToolCaret::menu-indicator {{
    image: none; width: 0;
}}
QMenu::indicator {{
    width: {T.ICON_SIZE}px; height: {T.ICON_SIZE}px;
    left: {T.MENU_PADDING}px;
}}
QMenu::indicator:checked {{ image: url({_icon_url("check", g["text"])}); }}

/* 截图选区的宽高输入框（capture/size_editor.py） */
QFrame#SizeEditor, QFrame#Toast {{
    background: {g['popup']}; border: 1px solid {g['edge']};
    border-radius: {m['cardRadius']}px;
}}
QFrame#SizeEditor QLabel, QFrame#Toast QLabel {{
    color: {g['text']}; font-size: {m['buttonSize']}px;
}}
QFrame#Toast QScrollArea, QFrame#Toast QScrollArea > QWidget {{ background: transparent; border: none; }}
QFrame#SizeEditor QSpinBox, QFrame#SizeEditor QToolButton, QPushButton#ToastAction {{
    color: {g['text']}; background: {g['pill']}; border: 1px solid transparent;
    border-radius: {m['control']//2}px; padding: 0;
}}
QFrame#SizeEditor QSpinBox:focus, QFrame#SizeEditor QToolButton:focus {{
    border-color: {g['workbenchFocus']};
}}
QFrame#SizeEditor QToolButton:hover, QPushButton#ToastAction:hover {{ background: {g['hover']}; }}
QFrame#SizeEditor QToolButton:checked {{ background: {g['selected']}; }}
QPushButton#ToastAction {{ padding: 0 {m['buttonPadding']}px; }}

/* ===== 识别工作台（表格与文字共用） ===== */
QWidget#TableWorkbench QScrollArea#TableCanvasArea,
QWidget#TableWorkbench QGraphicsView#OCRPreview {{
    background: {g['secondarySheet']}; border: none;
}}
/* 预览右下角的缩放条（ui/zoom.py），浮在原图上 */
QFrame#ZoomBar {{
    background-color: {t['popover']};
    border: 1px solid {t['border']};
    border-radius: {r}px;
}}
QFrame#ZoomBar QToolButton {{
    padding: 4px;
}}
QFrame#ZoomBar QToolButton:checked {{
    background-color: {t['secondary']};
    border: none;
    padding: 4px;
}}
QToolButton#ZoomLevel {{
    color: {t['muted_foreground']};
    font-size: {T.FONT_SM}px;
    min-width: 36px;
    padding: 4px 2px;
}}
QTableWidget {{
    background-color: {t['card']};
    alternate-background-color: {t['card']};
    border: 1px solid {t['border']};
    border-radius: {r}px;
    gridline-color: {t['border']};
    selection-background-color: {t['accent']};
    selection-color: {t['accent_foreground']};
}}
QTableWidget QLineEdit, QTableWidget QPlainTextEdit {{
    border-radius: 0;
    padding: 2px 4px;
}}
QHeaderView::section {{
    background-color: {t['muted']};
    color: {t['muted_foreground']};
    border: none;
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['border']};
    padding: 3px 6px;
    font-size: {T.FONT_SM}px;
}}
QTableCornerButton::section {{
    background-color: {t['muted']};
    border: none;
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['border']};
}}
QFrame#TableToolSeparator {{
    background-color: {t['border']};
    border: none;
    min-width: 1px;
    max-width: 1px;
    margin: 6px 4px;
}}
QLabel#TableStatus, QLabel#OCRStatus {{
    color: {t['muted_foreground']};
    font-size: {T.FONT_SM}px;
}}
QLabel#OCRPending {{
    background-color: {t['pending']};
    color: {t['foreground']};
    border-radius: {T.RADIUS_SM}px;
    padding: 3px 8px;
    font-size: {T.FONT_SM}px;
}}

QWidget#OCRReview QComboBox {{ color: {t['table_foreground']}; background: transparent; border: none; padding: 4px 6px; }}
QWidget#TableWorkbench {{ background: transparent; }}
QWidget#TableWorkbench > QWidget, QWidget#CardSpace QWidget {{
    background: transparent; color: {g['text']};
}}
QWidget#TableWorkbench QStackedWidget, QWidget#TableWorkbench QScrollArea,
QWidget#TableWorkbench QGraphicsView, QWidget#TableWorkbench QTextEdit#OCRFullText,
QWidget#TableWorkbench QFrame#ReferenceCard, QWidget#TableWorkbench QTextEdit#ReferenceOutput {{
    background: transparent; border: none; padding: 0;
}}
QWidget#TableWorkbench QLabel#DocumentDropHint {{
    background: {g['popup']}; color: {g['note']}; border: {T.HAIRLINE}px solid {g['edge']};
    border-radius: {T.GEMINI_METRICS['cardRadius']}px; padding: {T.SPACE_2}px {T.SPACE_4}px;
}}
QWidget#TableWorkbench QLabel#WorkbenchTitle {{
    min-height: {T.WORKBENCH_PILL_HEIGHT}px; max-height: {T.WORKBENCH_PILL_HEIGHT}px;
}}
QWidget#TableWorkbench QLabel#WorkbenchTitle, QWidget#TableWorkbench QLabel[class="grouptitle"] {{
    color: {g['text']};
    font-size: {T.GEMINI_METRICS['bodySize']}px; font-weight: 500;
}}
QWidget#TableWorkbench QLabel, QWidget#TableWorkbench QLabel#TablePending,
QWidget#TableWorkbench QLabel#TablePageTotal, QWidget#TableWorkbench QAbstractButton#SelectionTotal,
QWidget#TableWorkbench QLabel#TableStatus, QWidget#TableWorkbench QLabel#OCRStatus,
QWidget#TableWorkbench QFrame#CardTools QLabel, QWidget#TableWorkbench QLabel[class="muted"] {{
    font-size: {workbench_note}px; color: {g['note']};
}}
QWidget#TableWorkbench QToolButton, QWidget#TableWorkbench QPushButton {{
    border: none; border-radius: 14px; min-height: 20px; padding: 5px;
    color: {g['text']}; font-size: {T.GEMINI_METRICS['bodySize']}px;
}}
QWidget#TableWorkbench QComboBox, QWidget#TableWorkbench QPushButton,
QWidget#TableWorkbench QToolButton[class="outline"] {{
    background: {g['pill']}; border: none; border-radius: 16px; padding: 5px 12px;
    min-height: 22px;
}}
QWidget#TableWorkbench QWidget#CardSpace QComboBox {{
    combobox-popup: 0; min-height: 0; padding: 0 26px 0 10px; border: none; background: transparent;
}}
QWidget#TableWorkbench QFrame#CardTools QToolButton,
QWidget#TableWorkbench QWidget#OCRReview QToolButton[class="ghost"] {{
    min-height: 0; min-width: 0; padding: 0; border: none;
}}
QWidget#TableWorkbench QLabel#TablePending {{ padding: 0 4px; }}
QWidget#FloatPanelCard QScrollArea#DocumentBody,
QWidget#FloatPanelCard QScrollArea#DocumentBody > QWidget,
QWidget#FloatPanelCard QScrollArea#DocumentBody > QWidget > QWidget {{
    background: transparent; border: none;
}}
QWidget#FloatPanelCard QTextEdit#DocumentParagraph,
QWidget#TableWorkbench QTextEdit#DocumentParagraph {{
    border: none; background: transparent; font-size: {T.FONT_LG}px;
    selection-background-color: {selected}; selection-color: {selected_text};
}}
QWidget#FloatPanelCard QTextEdit#DocumentParagraph[role="heading"],
QWidget#TableWorkbench QTextEdit#DocumentParagraph[role="heading"] {{
    font-size: {T.GEMINI_METRICS['titleSize']}px; font-weight: 600;
}}
QWidget#FloatPanelCard QTextEdit#DocumentParagraph[role="aside"],
QWidget#TableWorkbench QTextEdit#DocumentParagraph[role="aside"] {{
    color: {g['note']}; font-size: {T.FONT_MD}px;
}}
QWidget#TableWorkbench QTextEdit#DocumentParagraph[linked="true"],
QWidget#TableWorkbench QTableWidget#DocumentGrid[linked="true"] {{
    background: {g['selected']};
}}
QWidget#FloatPanelCard QTableWidget#DocumentGrid,
QWidget#TableWorkbench QTableWidget#DocumentGrid,
QWidget#TableWorkbench QTableWidget#ReferenceOutput {{ font-size: {m['bodySize']}px; }}
QWidget#FloatPanelCard QTableWidget#DocumentGrid,
QWidget#TableWorkbench QTableWidget#DocumentGrid {{
    gridline-color: {t['table_grid']};
    border-radius: 0;
    border-top: {T.HAIRLINE}px solid {t['table_grid']};
    border-left: {T.HAIRLINE}px solid {t['table_grid']};
}}
QWidget#FloatPanelCard QTableWidget#DocumentGrid::item,
QWidget#TableWorkbench QTableWidget#DocumentGrid::item {{ padding: 4px 6px; }}
QWidget#TableWorkbench QProgressBar {{
    border: none; background: transparent;
    min-height: {T.WORKBENCH_PROGRESS_HEIGHT}px; max-height: {T.WORKBENCH_PROGRESS_HEIGHT}px;
}}
QWidget#TableWorkbench QFrame#ReferenceEdge {{ background: {g['workbenchFocus']}; border: none; }}
QWidget#TableWorkbench QFrame#ReferenceCard QPushButton,
QWidget#TableWorkbench QFrame#ReferenceCard QToolButton {{
    min-height: 0; min-width: 0; padding: 0; font-size: {m['buttonSize']}px;
}}
QWidget#TableWorkbench QFrame#ReferenceCard QLabel[class="error"] {{ color: {g['error']}; }}
QWidget#TableWorkbench QTableWidget#ReferenceOutput::item {{ padding: 4px 6px; }}
QFrame#WorkbenchPopup, QWidget#TableWorkbench QComboBox QFrame#WorkbenchPopup,
QWidget#TableWorkbench QWidget#CardSpace QComboBox QAbstractItemView,
QWidget#TableWorkbench QWidget#CardSpace QComboBox QAbstractItemView QWidget {{
    background: transparent; border: none; padding: 0; outline: none;
}}
QWidget#TableWorkbench QToolButton:hover, QWidget#TableWorkbench QPushButton:hover {{
    background: {g['hover']};
}}
QWidget#TableWorkbench QPushButton#RecentFile, QWidget#TableWorkbench QToolButton#ClearRecent {{
    background: transparent; padding: 0 {T.SPACE_2}px; border-radius: {T.SPACE_2}px;
    min-height: {T.WORKBENCH_SEGMENT_HEIGHT}px; font-size: {T.FONT_SM}px;
}}
QWidget#TableWorkbench QPushButton#RecentFile {{ text-align: left; }}
QWidget#TableWorkbench QToolButton#ClearRecent {{ color: {g['note']}; }}
QWidget#TableWorkbench QPushButton#RecentFile:hover, QWidget#TableWorkbench QToolButton#ClearRecent:hover,
QWidget#TableWorkbench QPushButton#RecentFile:focus, QWidget#TableWorkbench QToolButton#ClearRecent:focus {{
    background: {g['hover']}; color: {g['text']};
}}
QWidget#TableWorkbench QToolButton:checked, QWidget#TableWorkbench QToolButton:checked:hover {{
    background: {g['selected']};
}}
QWidget#TableWorkbench QToolButton:disabled, QWidget#TableWorkbench QPushButton:disabled {{
    color: {g['note']};
}}
QToolButton[class="primary"] {{
    background: {t['primary']}; color: {t['primary_foreground']}; border-color: transparent;
}}
QToolButton[class="primary"]:hover,
QToolButton[class="primary"]:pressed {{
    background: {t['primary_hover']}; color: {t['primary_foreground']}; border-color: transparent;
}}
QToolButton[class="primary"]:disabled {{
    background: {t['muted']}; color: {t['muted_foreground']};
}}
QToolButton[class="destructive"] {{
    background: {t['destructive']}; color: {t['destructive_foreground']};
}}
QToolButton[class="destructive"]:hover {{ background: {t['destructive_hover']}; }}
QComboBox#TableScheme {{ background: transparent; border: 1px solid transparent; border-radius: {T.TABLE_CONTROL_RADIUS}px; color: {t['table_foreground']}; padding: 4px; min-height: 22px; }}
QComboBox#TableScheme:hover {{ background: {t['table_hover']}; border-color: {t['table_border']}; }}
QLineEdit#TablePageInput {{ background: transparent; color: {t['table_foreground']}; border: 1px solid transparent; border-radius: {T.TABLE_CONTROL_RADIUS}px; padding: 2px 0; min-height: 22px; }}
QLineEdit#TablePageInput:focus {{ border-color: {t['table_focus']}; }}

QLabel#TablePageTotal {{ background: transparent; color: {t['table_muted']}; padding: 0; font-size: {T.FONT_SM}px; }}
QFrame#TablePicker {{ background: {t['table_control']}; border: 1px solid {t['table_border']}; border-radius: {T.TABLE_CONTROL_RADIUS}px; }}
QScrollArea#TableTabViewport, QScrollArea#TableTabViewport > QWidget {{ background: transparent; border: none; }}
QTabBar#TableTabs {{ background: transparent; border: none; }}
QTabBar#TableTabs::tab {{ background: transparent; color: {t['table_muted']}; border: none; border-bottom: 3px solid transparent; padding: 2px 6px; margin: 0; font-size: {T.FONT_SM}px; }}
QTabBar#TableTabs::tab:selected {{ background: {t['table_card']}; color: {t['table_green']}; border-bottom-color: {t['table_green']}; font-weight: 700; }}
QTabBar#TableTabs::tab:!selected:hover {{ background: {t['table_hover']}; color: {t['table_foreground']}; }}
QWidget#TableWorkbench QToolButton#TableTabArrow {{ min-width: 0; min-height: 0; padding: 3px; border-radius: 4px; }}
QFrame#TableFloatingTools QLabel#TablePending {{ background: {t['table_pending']}; color: {t['table_pending_foreground']}; border-radius: {T.TABLE_CONTROL_RADIUS}px; padding: 4px 6px; }}
QFrame#ContinuationConflictBar {{
    background: {t['table_pending']};
    border-radius: {T.TABLE_CONTROL_RADIUS}px;
}}
QWidget#TableWorkbench QFrame#ContinuationConflictBar QLabel#ContinuationConflictText {{
    color: {t['table_pending_foreground']};
    font-size: {workbench_note}px;
}}
QWidget#TableWorkbench QFrame#ContinuationConflictBar QToolButton#ConflictAction {{
    color: {t['table_pending_foreground']};
    background: transparent;
    border: none;
    border-radius: {T.TABLE_CONTROL_RADIUS}px;
    padding: 2px 6px;
    min-height: 22px;
    font-size: {workbench_note}px;
    font-weight: 500;
    text-decoration: underline;
}}
QWidget#TableWorkbench QFrame#ContinuationConflictBar QToolButton#ConflictAction:hover {{
    background: {t['table_hover']};
}}
QWidget#TableWorkbench QTableView#ReviewTable {{
    background: {t['table_card']}; color: {t['table_foreground']}; border: none; border-radius: 0;
    gridline-color: {t['table_grid']}; selection-background-color: {t['table_selection']}; selection-color: {table_text};
}}
QTableView#ReviewTable::item {{ padding: 4px 6px; border: none; }}
QTableView#ReviewTable::item:selected {{ background: {t['table_selection']}; color: {table_text}; border: none; }}
QTableWidget#ReviewTable QHeaderView::section {{ background: {t['table_control']}; color: {t['table_muted']}; border-color: {t['table_border']}; }}
QTableWidget#ReviewTable QHeaderView::section:checked {{ background: {t['table_selection']}; color: {table_text}; }}
QTableWidget#ReviewTable QPlainTextEdit {{ background: {t['table_card']}; color: {t['table_foreground']}; border: 1px solid {t['table_focus']}; }}

/* ===== 识别工作台公共模式栏 ===== */
QFrame#RecognitionModeCapsule {{
    background: {t['table_control']}; border: 1px solid {t['table_border']};
    border-radius: {T.SPACE_4 - 1}px;
}}
QToolButton#RecognitionModeSegment,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment {{
    background: transparent; color: {t['table_muted']}; border: 1px solid transparent;
    border-radius: {T.SPACE_3}px; padding: 0 {T.SPACE_1}px; min-width: 0; min-height: 0;
    font-size: {T.FONT_SM}px;
}}
QToolButton#RecognitionModeSegment:checked,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:checked {{ background: transparent; border-color: transparent; color: {t['table_foreground']}; }}
QToolButton#RecognitionModeSegment:hover,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:hover {{ background: {t['table_hover']}; }}
QToolButton#RecognitionModeSegment:checked:hover,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:checked:hover {{ background: transparent; border-color: transparent; }}
QToolButton#RecognitionModeSegment[keyboardFocus="true"]:focus {{ border-color: {t['table_focus']}; }}
QWidget#TableWorkbench QLineEdit#TablePageInput:focus,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment[keyboardFocus="true"]:focus {{ border-color: {g['workbenchFocus']}; }}
QToolButton#RecognitionModeSegment:disabled,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:disabled {{ color: {t['table_muted']}; background: transparent; }}

QWidget#TableWorkbench QToolButton[class="primary"] {{
    background: {g['copy']}; color: {T.GEMINI_METRICS['white']}; border: none;
    border-radius: 16px; min-height: 22px; padding: 5px 14px;
}}
QWidget#TableWorkbench QToolButton[class="primary"]:hover,
QWidget#TableWorkbench QToolButton[class="primary"]:pressed {{ background: {g['copyHover']}; }}
QWidget#TableWorkbench QToolButton[class="primary"]:disabled {{
    background: {g['pill']}; color: {g['note']};
}}
QWidget#TableWorkbench QFrame#TablePicker {{ border: none; background: transparent; }}
QWidget#TableWorkbench QFrame#RecognitionModeCapsule {{
    border: none; background: {g['pill']}; border-radius: {T.WORKBENCH_PILL_HEIGHT // 2}px;
}}
QWidget#TableWorkbench QToolButton[workbenchPill="true"],
QWidget#TableWorkbench QToolButton#SourceToggle {{
    padding: 0; min-height: 0; border-radius: {T.WORKBENCH_PILL_HEIGHT // 2}px;
    font-size: {T.FONT_MD}px; font-weight: 500;
}}
QWidget#TableWorkbench QToolButton#RecognitionModeSegment {{
    padding: 0; border-radius: {T.WORKBENCH_SEGMENT_HEIGHT // 2}px;
    font-size: {T.FONT_MD}px; font-weight: 500;
}}
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:checked,
QWidget#TableWorkbench QToolButton#RecognitionModeSegment:checked:hover {{ background: {g['selected']}; color: {g['text']}; }}
QWidget#TableWorkbench QTableWidget {{
    background: {g['sheet']}; gridline-color: {g['line']}; border: none; padding: 0;
}}
QWidget#TableWorkbench QTextEdit#OCRFullText,
QWidget#TableWorkbench QTextEdit#ReferenceOutput,
QWidget#TableWorkbench QTableWidget#ReviewTable QPlainTextEdit {{
    selection-background-color: {selected}; selection-color: {selected_text};
}}
QWidget#TableWorkbench QHeaderView::section, QWidget#TableWorkbench QTableCornerButton::section {{
    background: {g['pill']}; color: {g['note']}; border: none;
    border-right: 1px solid {g['line']}; border-bottom: 1px solid {g['line']};
}}
QWidget#TableWorkbench QTableWidget::item:selected {{
    background: {t['table_selection']}; color: {table_text};
}}
QWidget#TableWorkbench QHeaderView::section:checked {{
    background: {t['table_header']}; color: {t['table_green']};
}}
QWidget#TableWorkbench QHeaderView::section:horizontal:checked {{ border-bottom-color: {t['table_green']}; }}
QWidget#TableWorkbench QHeaderView::section:vertical:checked {{ border-right-color: {t['table_green']}; }}
QWidget#TableWorkbench QTableWidget#ReviewTable QHeaderView::section:horizontal {{
    border-right-color: {t['table_grid']}; border-bottom-color: {t['table_header_edge']};
}}
QWidget#TableWorkbench QTableWidget#ReviewTable QHeaderView::section:vertical {{
    border-bottom-color: {t['table_grid']}; border-right-color: {t['table_header_edge']};
}}
QWidget#TableWorkbench QTableWidget#ReviewTable QHeaderView::section:horizontal:checked {{
    border-bottom: 2px solid {t['table_green']}; padding-bottom: 2px;
}}
QWidget#TableWorkbench QTableWidget#ReviewTable QHeaderView::section:vertical:checked {{
    border-right: 2px solid {t['table_green']}; padding-right: 5px;
}}
QWidget#TableWorkbench QTableWidget#ReviewTable QTableCornerButton::section {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0.70 {g['pill']}, stop:0.71 {t['table_header_edge']});
    border-right-color: {t['table_header_edge']}; border-bottom-color: {t['table_header_edge']};
}}
QWidget#TableWorkbench QTableWidget#ReviewTable QPlainTextEdit {{
    background: {g['sheet']}; color: {g['text']}; border: 2px solid {t['table_green']}; padding: 0;
}}
QDialog#MessageDialog {{ background: {g['canvas']}; }}
QDialog#MessageDialog QLabel, QDialog#MessageDialog QCheckBox {{
    color: {g['text']}; font-size: {m['bodySize']}px;
}}
QDialog#MessageDialog QPlainTextEdit {{
    color: {g['text']}; background: {g['card']}; border: none;
    border-radius: {m['cardRadius']}px; padding: {m['medium']}px;
}}
QDialog#MessageDialog QPushButton {{
    min-height: {m["control"] - 2*T.HAIRLINE}px;
    border-radius: {m['control']//2}px; min-width: {m['buttonMin'] - 2*m['buttonPadding']}px;
    padding: 0 {m['buttonPadding']}px; border: 1px solid transparent;
    font-size: {m['buttonSize']}px;
}}
QDialog#MessageDialog QPushButton[class="outline"] {{ background: {g['pill']}; color: {g['text']}; }}
QDialog#MessageDialog QPushButton[class="outline"]:hover {{ background: {g['hover']}; }}
QDialog#MessageDialog QPushButton[class="primary"] {{ background: {g['copy']}; color: {m['white']}; }}
QDialog#MessageDialog QPushButton[class="primary"]:hover {{ background: {g['copyHover']}; }}
QDialog#MessageDialog QPushButton:focus {{ border-color: {g['workbenchFocus']}; }}
QTextEdit#PinText {{
    background: transparent;
    border: none;
    selection-background-color: {t['primary']};
    selection-color: {t['primary_foreground']};
}}
"""


def _system_is_dark() -> bool:
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def _system_scheme_changed(_scheme):
    app = QApplication.instance()
    if app.property("theme_preference") == "system":
        apply_theme(app, "system")


def apply_theme(app: QApplication, mode: str = "system") -> str:
    """应用主题，返回实际生效的 'light' | 'dark'。"""
    if mode != "system" and mode not in T.THEMES:
        raise ValueError(f"unknown theme mode: {mode}")
    previous = app.property("theme_preference")
    if previous is None:
        app.styleHints().colorSchemeChanged.connect(_system_scheme_changed)
    app.setProperty("theme_preference", mode)
    expanded = (sys.platform == "win32" and app.platformName() == "windows"
                and sys.getwindowsversion().build >= 22000 and hasattr(Qt, "ExpandedClientAreaHint"))
    if expanded and previous != mode:
        # Qt 可能同步发出换色信号。先写偏好，回到跟随系统时先清除强制配色再读系统色。
        schemes = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}
        app.styleHints().setColorScheme(schemes.get(mode, Qt.ColorScheme.Unknown))
    if mode == "system":
        mode = "dark" if _system_is_dark() else "light"
    if app.property("theme_mode") == mode:
        return mode
    t = T.THEMES[mode]
    # QSS 管不到富文本链接色，只能走调色板；链接跟正文同色，靠下划线区分。
    palette = app.palette()
    palette.setColor(QPalette.Link, QColor(t["foreground"]))
    app.setPalette(palette)
    app.setStyleSheet(build_qss(t))
    app.setProperty("theme_mode", mode)
    if expanded:
        # Qt 的扩展标题栏三键在原生子窗口中，单独更新 DWM 属性不会刷新它。
        for window in app.topLevelWidgets():
            if window.isVisible() and window.windowFlags() & Qt.ExpandedClientAreaHint:
                hwnd = ctypes.c_void_p(int(window.winId()))
                ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x81)  # RDW_INVALIDATE | RDW_ALLCHILDREN
    return mode
