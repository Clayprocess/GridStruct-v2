"""按主题与显示缩放渲染离线图标和应用标识。"""

from functools import cache, lru_cache
import os

from PySide6.QtCore import QLibraryInfo, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QStyleOption

from styles import icon_source, tint_svg, tokens as T

_cache: dict = {}


@cache
def _svg_bytes(name: str, color: str) -> bytes:
    return tint_svg(icon_source(name), color)


def painted_icon(size: QSize, draw, icon: QIcon | None = None,
                 mode=QIcon.Normal, state=QIcon.Off) -> QIcon:
    """逐个缩放档位绘制同一图形。draw(painter, rect) 按逻辑像素作画，传入 icon 时追加到它上面。"""
    if icon is None:
        icon = QIcon()
    # 标注色块和样式预览在创建时固定当前画笔状态，动作图标由 _SymbolEngine 按需绘制。
    for scale in (1, 1.25, 1.5, 1.75, 2, 2.5, 3):
        pm = QPixmap(size * scale)
        pm.fill(Qt.transparent)
        with QPainter(pm) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.scale(pm.width() / size.width(), pm.height() / size.height())
            draw(p, QRectF(0, 0, size.width(), size.height()))
        pm.setDevicePixelRatio(scale)
        icon.addPixmap(pm, mode, state)
    return icon


def paint_svg(painter: QPainter, name: str, color: str, rect: QRectF) -> None:
    """把图标按矢量直接画进 rect，不经过中间位图。"""
    # QML provider 可能在其他线程绘制，只共用字节，不跨线程共享渲染器。
    QSvgRenderer(_svg_bytes(name, color)).render(painter, rect)


def icon_image(name: str, color: str, pixels: QSize) -> QImage:
    """两端直接画到相同的物理像素画布，避免中间缩放改变轮廓边缘。"""
    # QImage 隐式共享，返回副本避免调用方设置 DPR 时改到缓存。
    return QImage(_render_icon(name, color, pixels.width(), pixels.height()))


@lru_cache(maxsize=512)
def _render_icon(name: str, color: str, width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        paint_svg(painter, name, color, QRectF(image.rect()))
    return image


# Qt 6.7 的 QIcon.pixmap 已将尺寸乘过 DPR，6.8 起才传逻辑尺寸。
_LEGACY_SIZE = QLibraryInfo.version().segments()[:2] < [6, 8]


class _SymbolEngine(QIconEngine):
    def __init__(self, name, colors):
        super().__init__()
        self.name = name
        self.colors = colors

    def clone(self):
        return _SymbolEngine(self.name, self.colors)

    def _pixmap(self, pixels, mode, state, scale):
        # 保持 Qt 原有顺序，优先从同一选中状态派生禁用或悬停样式。
        if (mode, state) not in self.colors and (QIcon.Normal, state) not in self.colors:
            state = QIcon.Off
        source_mode = mode if (mode, state) in self.colors else QIcon.Normal
        color = self.colors[source_mode, state]
        pm = QPixmap.fromImage(icon_image(self.name, color, pixels))
        pm.setDevicePixelRatio(scale)
        if mode != source_mode:
            return QApplication.style().generatedIconPixmap(mode, pm, QStyleOption())
        return pm

    def pixmap(self, size, mode, state):
        return self._pixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        return self._pixmap(size if _LEGACY_SIZE else size * scale, mode, state, scale)

    def paint(self, painter, rect, mode, state):
        scale = painter.device().devicePixelRatioF()
        pm = self._pixmap(rect.size() * scale, mode, state, scale)
        painter.drawPixmap(rect.topLeft(), pm)


def tinted_icon(name: str, color: str, size: int = T.ICON_SIZE, icon: QIcon | None = None,
                mode=QIcon.Normal, state=QIcon.Off) -> QIcon:
    """保留逐态追加接口，实际尺寸由控件每次向 QIcon 请求时决定。"""
    key = ("tinted", name, color)
    if icon is None and key in _cache:
        return _cache[key]
    result = QIcon() if icon is None else icon
    # QIcon 没有读取引擎的接口。组装时保留配色，每次替换引擎，已交给控件的副本不受影响。
    colors = {} if result.isNull() else result._symbol_colors.copy()
    colors[mode, state] = color
    result.swap(QIcon(_SymbolEngine(name, colors)))
    result._symbol_colors = colors
    if icon is None:
        _cache[key] = result
    return result


def workbench_icon(name: str, mode: str) -> QIcon:
    """工作台工具按钮与表签共用。显式染色，避免 Qt 的禁用灰在暗底上看不清。"""
    key = ("workbench", name, mode)
    if key not in _cache:
        theme = T.THEMES[mode]
        icon = tinted_icon(name, theme["table_foreground"], T.ICON_SIZE, QIcon())
        tinted_icon(name, theme["table_selected_foreground"], T.ICON_SIZE, icon, QIcon.Normal, QIcon.On)
        tinted_icon(name, theme["table_muted"], T.ICON_SIZE, icon, QIcon.Disabled)
        _cache[key] = icon
    return _cache[key]


APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets", "app"))
APP_ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def app_icon_pixmap(size: int, mode: str = "light") -> QPixmap:
    """保留主题参数供现有调用方使用，徽标在所有主题下保持一致。"""
    # 大尺寸也沿用 32px 的 3×3 矢量点阵，使缩略图与任务栏分组图形一致。
    variant = next((limit for limit in (16, 20, 24) if size <= limit), 32)
    with open(os.path.join(APP_DIR, f"gridstruct-{variant}.svg"), "rb") as f:
        svg = tint_svg(f.read(), T.APP_ICON_MARK)
    pm = QPixmap(QSize(size, size))
    pm.fill(Qt.transparent)
    with QPainter(pm) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        rect = QRectF(pm.rect())
        radius = size / 4
        border = max(1, size / 32)
        p.setBrush(QColor(T.APP_ICON_BORDER))
        p.drawRoundedRect(rect, radius, radius)
        p.setBrush(QColor(T.APP_ICON_BACKGROUND))
        p.drawRoundedRect(rect.adjusted(border, border, -border, -border), radius - border, radius - border)
        # 最小两档把 SVG 的 5、6 像素点距分别对齐到 4、5 像素，避免托盘小点发灰。
        if size in (16, 20):
            pitch = 4 if size == 16 else 5
            scale = pitch / (pitch + 1)
            mark = QRectF(3 - scale, 3 - scale, size * scale, size * scale)
        else:
            inset = size / 8
            mark = rect.adjusted(inset, inset, -inset, -inset)
        QSvgRenderer(svg).render(p, mark)
    return pm


def app_icon(mode: str = "light") -> QIcon:
    """窗口与系统托盘共用 EXE 徽标。"""
    if "app" not in _cache:
        result = QIcon()
        for size in APP_ICON_SIZES:
            result.addPixmap(app_icon_pixmap(size))
        _cache["app"] = result
    return _cache["app"]
