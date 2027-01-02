# 设计真值源：翻译自 shadcn/ui 默认 zinc 主题的 CSS 变量。
# 原始值为 HSL（如 --primary: 240 5.9% 10%），此处已换算为十六进制。
# 任何 UI 代码需要颜色/圆角/间距，必须从这里取，不许手写十六进制。

# 独立项目主页与使用说明的暗夜光场、明昼纸面与演示样张，不改变应用主题。
GUIDE_MERCURY = {
    "night": "#12131c", "night-deep": "#0e0f17", "night-card": "#171825", "night-card-hover": "#1c1e2e",
    "night-stage-hi": "#1d1f30", "night-stage-mid": "#161825", "night-stage-lo": "#131420",
    "night-sheet-hi": "#1d1f31", "night-sheet-mid": "#171928", "night-sheet-lo": "#141623",
    "night-panel-hi": "#202234", "night-panel-mid": "#181a29", "night-card-hi": "#212334", "night-card-lo": "#141521",
    "night-veil": "#0a0b12", "hero-shadow": "#080a12", "hero-ink": "#f5f6fb", "ivory": "#ededf3",
    "night-prose": "#e4e6f2", "night-cell": "#dfe2f0", "night-kbd": "#cfd2e6", "night-caption": "#b5b8ce",
    "night-text": "#989cb2", "night-slate": "#8f94ad", "night-sub": "#7e829c", "night-muted": "#6e7288",
    "light": "#fbfcfd", "light-surface": "#f1f3f8", "light-stage-hi": "#f8f9fc", "light-stage-mid": "#eff2f7",
    "light-stage-lo": "#e8edf5", "light-card-hi": "#f4f6fa", "light-card-lo": "#e4ebf2",
    "light-wb-hi": "#f3f5f9", "light-wb-lo": "#e2e9f2", "light-wb-edge": "#edf1f7", "target-paper": "#f9fafc",
    "dark-ink": "#161722", "dark-kbd": "#2c2f40", "dark-chip": "#23253a", "dark-text": "#565a6e", "dark-muted": "#7b8096",
    "indigo": "#5266eb", "indigo-hover": "#6275f5", "indigo-mid": "#5c70f0",
    "indigo-soft": "#96a4ff", "indigo-light": "#b4c0ff", "indigo-icon": "#8f9eff",
    "white": "#ffffff", "black": "#000000", "sample-paper": "#faf9f7", "sample-fog": "#f3f2ef",
    "ice": "#e4ebf1", "halo": "#ccd8e4", "celadon": "#d0e2df", "lavender": "#d6daf0",
    "window": "#f1f2f5", "edge": "#dcdfe6", "grid": "#c9cdd5", "copy": "#2868e5", "shade": "#12131c",
    "excel": "#107c41", "excel-bright": "#22a06b", "excel-mint": "#7ee3b4", "excel-mint-soft": "#93ecc2",
    "excel-bg": "#e7f0eb", "warning": "#b45309", "warning-bg": "#fef3c7",
    "error": "#b91c1c", "error-bg": "#fee2e2",
}

# 实色配对验收目标：普通文字至少 4.5∶1，关键图形和焦点描边至少 3∶1。
LIGHT = {
    # 底色与文字
    "background":        "#f1f2f5",
    "foreground":        "#18181b",
    # 卡片 / 浮层
    "card":              "#ffffff",  # --card
    "card_foreground":   "#09090b",  # --card-foreground
    "popover":           "#ffffff",  # --popover
    "popover_foreground":"#09090b",  # --popover-foreground
    # 主按钮（深底白字）
    "primary":           "#18181b",  # --primary: 240 5.9% 10%
    "primary_foreground":"#fafafa",  # --primary-foreground: 0 0% 98%
    "primary_hover":     "#27272a",  # 对应 shadcn primary/90：hover 只调亮度，不反转
    # 次按钮 / 柔和背景
    "secondary":         "#f4f4f5",  # --secondary: 240 4.8% 95.9%
    "secondary_foreground": "#18181b",
    "secondary_hover":   "#e4e4e7",
    # 色块描边：浅色里勾出白色块；深色里要勾出近黑的预设色，比 secondary_hover 再亮一级。
    "swatch_ring":       "#e4e4e7",
    "muted":             "#f4f4f5",  # --muted
    "muted_foreground":  "#65656e",
    "accent":            "#f4f4f5",  # --accent（hover 背景）
    "accent_foreground": "#18181b",
    # 危险操作
    "destructive":       "#cf2020",
    "destructive_foreground": "#fafafa",
    "destructive_hover": "#b91c1c",
    # 边框与输入框
    "border":            "#dcdfe6",
    "input":             "#e4e4e7",  # --input
    "ring":              "#18181b",  # --ring（focus 环）
    # OCR 文字标记用的浅底，表格和 XLSX 共用 table_pending 与 table_error。
    "pending":           "#fef3c7",
    # 文字识别全文里低置信度文字的波浪线（amber-700）。
    "pending_line":      "#b45309",
}

DARK = {
    "background":        "#222428",
    "foreground":        "#eaecef",
    "card":              "#16181c",
    "card_foreground":   "#fafafa",
    "popover":           "#222428",
    "popover_foreground":"#fafafa",
    "primary":           "#fafafa",  # 深色下主按钮反转为白底黑字
    "primary_foreground":"#18181b",
    "primary_hover":     "#e4e4e7",
    "secondary":         "#27272a",  # --secondary: 240 3.7% 15.9%
    "secondary_foreground": "#fafafa",
    "secondary_hover":   "#3f3f46",
    "swatch_ring":       "#52525b",
    "muted":             "#27272a",
    "muted_foreground":  "#a1a1aa",  # --muted-foreground: 240 5% 64.9%
    "accent":            "#27272a",
    "accent_foreground": "#fafafa",
    # shadcn 深色 #7f1d1d 在 Windows 深色背景上像禁用态，提亮到 red-600。
    "destructive":       "#dc2626",
    "error_text":        "#fca5a5",
    "destructive_foreground": "#fafafa",
    "destructive_hover": "#b91c1c",
    "border":            "#2c2f36",
    "input":             "#27272a",
    "ring":              "#d4d4d8",  # --ring: 240 4.9% 83.9%
    "pending":           "#422006",  # OCR 文字标记
    "pending_line":      "#f59e0b",  # amber-500
}

LIGHT.update({
    "error_text": LIGHT["destructive"],
    "table_control": "#f5f6f8", "table_selection": "#e7f0eb", "table_tint": "#1c217346", "table_header": "#cfeadb",
    "table_grid": "#aeb6c1", "table_header_edge": "#a4abb5",
    "table_pending": "#fff6d9", "table_pending_foreground": "#735000",
    "table_error": "#fce5e5", "table_error_foreground": "#902b30",
    "table_hover": "#eeeeef", "table_focus": "#246fd1", "table_green": "#107c41",
})
DARK.update({
    "table_control": "#2a2d34", "table_selection": "#1f362f", "table_tint": "#2c4cc38a", "table_header": "#214638",
    "table_grid": "#606a77", "table_header_edge": "#69737f",
    "table_pending": "#382f20", "table_pending_foreground": "#ffdc91",
    "table_error": "#48292d", "table_error_foreground": "#ffbaba",
    "table_hover": "#373d47", "table_focus": "#8abbff", "table_green": "#58d69b",
})
for palette in (LIGHT, DARK):
    palette.update(table_surface=palette["background"], table_card=palette["card"],
                   table_foreground=palette["foreground"], table_selection_text=palette["foreground"],
                   table_selected_foreground=palette["foreground"],
                   table_muted=palette["muted_foreground"], table_border=palette["border"])
TABLE_CONTROL_RADIUS = 9
WORKBENCH_RESULT_MIN = 360
WORKBENCH_SOURCE_MIN = 360
WORKBENCH_SCHEME_WIDTH = 128
WORKBENCH_SCHEME_COMPACT = 48
TRANSLATION_WIDTH = 340
TRANSLATION_TABLE_MIN = WORKBENCH_SOURCE_MIN + WORKBENCH_RESULT_MIN + 440
OCR_CARD_WIDTH = 620
OCR_TABLE_WIDTH = 760
OCR_COLUMN_FLOOR = 72
OCR_COLUMN_MIN = 100
OCR_COLUMN_MAX = 320
OCR_WORD_WIDTH = 320
QR_PREVIEW_MAX_WIDTH = 280
OCR_FADE_MS = 250
OCR_BODY_MAX = 280
OCR_SOURCE_SHARE = 0.55
OCR_SOURCE_LINES = 3
OCR_TARGET_LINES = 2
TRANSLATION_BOTTOM_HEIGHT = 240
WORKBENCH_IMAGE_MIN = 200
# 上方工具条和底部缩放、表签之间保留可读的内容区。
WORKBENCH_CANVAS_MIN_HEIGHT = 164
TABLE_CANVAS_MIN_HEIGHT = 144
TRANSLATION_TABLE_MIN_HEIGHT = 120
WORKBENCH_MAX_SIZE = (1600, 900)
WORKBENCH_CARD_MIN_HEIGHT = 360
WORKBENCH_TAB_STOP = 80  # 与 QTextEdit 默认逻辑制表位一致。
WORKBENCH_PROGRESS_HEIGHT = 2
WORKBENCH_PILL_HEIGHT = 32
WORKBENCH_PILL_PADDING = 14
WORKBENCH_PILL_GAP = 6
WORKBENCH_TRACK_INSET = 3
WORKBENCH_SEGMENT_HEIGHT = WORKBENCH_PILL_HEIGHT - 2 * WORKBENCH_TRACK_INSET

# PDF 透明页面按白纸合成，原始内容不随界面主题变色。
PAPER_BACKGROUND = "#ffffff"

# 圆角（--radius: 0.5rem = 8px）
RADIUS_SM = 4
RADIUS_MD = 6
RADIUS_LG = 8

# 间距基数 4px
SPACE_1 = 4
SPACE_2 = 8
SPACE_3 = 12
SPACE_4 = 16

# 字号
FONT_SM = 12
FONT_MD = 13
FONT_LG = 15
FONT_XL = 20
OCR_NOTE_SIZE = 11

ICON_SIZE = 16
CARET_SIZE = 12

# 桌面浮层。窄屏先折叠低频操作，较长的调色板换行。
TOOLBAR_ICON_SIZE = 18
OVERLAY_COMPACT_WIDTH = 740
OVERLAY_DENSE_HEIGHT = 360
OVERLAY_HEIGHT = 44
OVERLAY_GAP = 6
OVERLAY_PAD = 6
OVERLAY_SPACING = 2
OVERLAY_RADIUS = 14
OPTION_RADIUS = 12
TOOL_RADIUS = 9
TOOL_CARET_WIDTH = 15
TOOL_SEPARATOR_HEIGHT = 18
TOOL_SEPARATOR_MARGIN = 5
SWATCH_SIZE = 28
SWATCH_FACE = 16
MENU_PADDING = 5
MENU_INSET = 12
MENU_ROW_PADDING = 6
MENU_TRAILING = 24
HAIRLINE = 1
SCROLL_EXTENT = 6
SCROLL_MIN = 30

# 动效时长（ms）：小控件的状态切换用 FAST，滑块、面板这类位移用 BASE。超过 200ms 就会显得拖沓。
MOTION_SNAP = 120
MOTION_SNAP_WHEEL = 80
SNAP_EXPAND_DELAY = 110
SNAP_SWEEP_INTERVAL = 60
SNAP_EXPAND_MIN_AREA = 12000  # 新增亮区按逻辑像素计算，避免小图标之间切换也要等待。
MOTION_FAST = 120
MOTION_BASE = 180

THEMES = {"light": LIGHT, "dark": DARK}

# Widgets 和 Qt Quick 共用的 Gemini 表面与排版。半透明色按 Qt 的 AARRGGBB 顺序。
GEMINI = {
    "light": {
        "popup": "#FFFFFF", "edge": LIGHT["border"], "secondarySheet": "#E8EBF0",
        "dot": "#14000000", "copy": "#296BDD", "copyHover": "#215FCD",
        "scrollThumb": "#BDBEC4", "closeHover": "#FCE3E3",
        "workbenchFocus": "#626262",
        "search": "#E4E4E7",
        "selected": "#DFDFE3", "hover": "#E6E6EA",
        "note": "#60626A",
        "aboutMist": "#C1D3E6", "aboutSilk": "#FFFFFF", "aboutShade": "#C9CAD8",
        "accent": "#4A8FF5", "off": "#D6D6DA",
        "error": LIGHT["error_text"],
    },
    "dark": {
        "popup": "#25262B", "edge": DARK["border"], "secondarySheet": "#101215",
        "dot": "#12FFFFFF", "copy": "#4468E0", "copyHover": "#385CCB",
        "scrollThumb": "#55565D", "closeHover": "#572F36",
        "workbenchFocus": "#B7B7B7",
        "search": "#2B2C30",
        "selected": "#373B43", "hover": "#30333A",
        "note": "#ADB1BB",
        "aboutMist": "#485D79", "aboutSilk": "#8091A4", "aboutShade": "#16181C",
        "accent": "#5579F0", "off": "#3A3B40",
        "error": DARK["error_text"],
    },
}
for mode, palette in THEMES.items():
    GEMINI[mode].update(sidebar=palette["background"], canvas=palette["background"],
                        card=palette["card"], sheet=palette["card"], line=palette["border"],
                        text=palette["foreground"], pill=palette["table_control"], comboBorder="transparent")
# 分段开关的选中块浮在同色浅底上，暗色则用较亮的中性灰。
GEMINI["light"].update(segmentTrack=GEMINI["light"]["canvas"], segmentActive=GEMINI["light"]["popup"],
                       segmentHover=LIGHT["secondary"])
GEMINI["dark"].update(segmentTrack=GEMINI["dark"]["sheet"], segmentActive=GEMINI["dark"]["selected"],
                      segmentHover=GEMINI["dark"]["popup"])
GEMINI["light"]["optionHighlight"] = GEMINI["light"]["hover"]
GEMINI["dark"]["optionHighlight"] = GEMINI["dark"]["selected"]
GEMINI_METRICS = {
    "white": "#FFFFFF", "shadow": "#24000000", "clear": "#00000000",
    "titleSize": 16, "bodySize": 14, "noteSize": FONT_SM, "iconSize": ICON_SIZE,
    "navWidth": 210, "navHeight": 34, "navRadius": 10, "cardRadius": 14,
    "rowHeight": 52, "inset": 18, "rowPadding": 14, "control": WORKBENCH_PILL_HEIGHT,
    "switchWidth": 42, "switchHeight": 24, "thumb": 20, "ring": 2,
    "tiny": SPACE_1, "small": SPACE_2, "medium": SPACE_3, "large": SPACE_4,
    "margin": 24, "header": 64, "caption": 36, "buttonMin": 76, "comboMin": 108,
    "feedbackLineHeight": 18, "buttonSize": FONT_MD,
    "iconGap": WORKBENCH_PILL_GAP, "buttonPadding": WORKBENCH_PILL_PADDING,
    "captionButtons": 160,
}

ANNOTATION_COLORS = ["#ef4444", "#18181b", "#ffffff", "#3b82f6", "#22c55e", "#eab308"]
REDACTION_COLOR = LIGHT["foreground"]
CAPTURE_MASK = (0, 0, 0, 110)
CAPTURE_GUIDE = (255, 255, 255, 140)
CAPTURE_TIP = (9, 9, 11, 230)
CAPTURE_BACKGROUND = (0, 0, 0)
LONGSHOT_FRAME = "#22c55e"
LONGSHOT_PANEL_WIDTH = 252
LONGSHOT_PREVIEW_HEIGHT = 180
RECORD_PREVIEW_WIDTH = 560
RECORD_PREVIEW_HEIGHT = 315
# 截图选区、标注窗口共用蓝色；只画界面外框，不进入源像素。
IMAGE_EDGE_COLOR = "#3b82f6"
# 选区控制点保留原蓝色和白圈；边短于 120 时不放边中点手柄，免得挤在一起。
CAPTURE_ACCENT = "#3388ff"
CAPTURE_HANDLE_RING = "#ffffff"
CAPTURE_LINE_WIDTH = 2.4
# 同 V1：悬停吸附框和正在拖出的新选区用更粗的线。
CAPTURE_PREVIEW_LINE_WIDTH = 3.0
CAPTURE_HANDLE_SIZE = 13
CAPTURE_EDGE_HANDLE_MIN = 120
PIXEL_GRID = (0, 0, 0, 60)
# 工具条卡片投影：由外向内逐层叠加的 alpha（同贴图做法），整体下移 2px；一层实心偏移影在卡片底边会出一道硬边。
FLOAT_PANEL_SHADOW_ALPHAS = {"light": (3, 5, 8, 12), "dark": (6, 12, 20, 34)}
SHADOW_OFFSET = 2
PIN_ACTIVE_WIDTH = 2
# 贴图阴影：由外向内逐层叠加的 alpha，层数即阴影宽度（px）。
PIN_SHADOW_ALPHAS = (3, 5, 8, 11, 15, 20)
# 贴图状态只改变外缘，阴影始终中性。
PIN_STATE_COLORS = {
    "inactive": "#ACADB3", "hover": "#83858E", "active": "#686A75",
    "locked": "#f97316", "click_through": "#22c55e",
}
# 贴图缩放/不透明度提示停留时长。
PIN_HUD_MS = 1200
# 同 PixPin 默认：Ctrl+滚轮每格 5%；鼠标穿透时不透明度最高 50%。
PIN_OPACITY_STEP = 0.05
PIN_CLICK_THROUGH_OPACITY = 0.5
# 表格网格叠在任意截图上，明暗主题共用中性灰，只调透明度分层。
TABLE_GRID = "#666970"
TABLE_CELL_FILL_ALPHA = 26
TABLE_GRID_ALPHA = {"line": 190, "active": 255, "selection": 48, "merge": 26, "frame": 255}
TABLE_HANDLE = "#ffffff"
# 表格识别画布上当前表格框以外的整页内容压暗一层，看得出正在改哪张表。
TABLE_OUTSIDE = (0, 0, 0, 28)
# OCR 原图选字：只叠半透明底色，不遮住原图字形；明暗主题共用（叠在截图像素上，与界面主题无关）。
OCR_SELECTION = (59, 130, 246, 96)
OCR_HOVER = (59, 130, 246, 28)
# 以图标所在的背景为准，静态 EXE 在深浅背景上共用钢蓝灰。
APP_ICON_MARK = {"light": "#18181b", "dark": "#ffffff"}
APP_EXE_ICON_COLOR = "#60728b"
# 复制、保存等结果提示的停留时长。
TOAST_MS = 1600
TOAST_BOTTOM = 48
# 带操作按钮的提示要留出移动鼠标去点的时间。
TOAST_ACTION_MS = 4000
