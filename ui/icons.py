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


def icon_image(name: str, color: str, pixels: QSize, *, logical_size: int | None = None) -> QImage:
    """两端直接画到相同的物理像素画布，避免中间缩放改变轮廓边缘。"""
    if name == "gridstruct":
        dense = None if logical_size is None else logical_size >= APP_ICON_DENSE_SIZE
        return app_icon_image(pixels.width(), color=color, dense=dense)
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
APP_ICON_SIZES = (16, 20, 24, 28, 32, 36, 40, 48, 56, 64, 72, 96, 128, 256)
APP_ICON_DENSE_SIZE = 40


def app_icon_cells(pixels: int, dense: bool):
    """按原稿的中心距和各条斜线的边长，返回物理像素方格及圆角半径。"""
    if dense:
        base, pitch, widths = 256, 60, (52, 47, 42, 37, 32)
    elif pixels <= 16:
        base, pitch, widths = 16, 5, (4.2, 4, 3.6, 3.2)
    elif pixels <= 20:
        base, pitch, widths = 20, 6, (5.4, 5, 4.4, 4)
    elif pixels <= 24:
        base, pitch, widths = 24, 7, (6.4, 6, 5.2, 4.4)
    else:
        base, pitch, widths = 32, 9.6, (8.6, 7.8, 6.8, 6)

    n = len(widths) - 1
    sides = [round(w * pixels / base) for w in widths]
    gap = 2 if pixels >= 24 else 1
    # 先按首行的实际轮廓居中，给每个间隔留足整数像素。其余各行只在列内缩小。
    span = (n - 1) * pitch * pixels / base + (sides[0] + sides[n - 1]) / 2
    room = pixels - sum(sides[:n]) - (n - 1) * gap
    margin = min(round((pixels - span) / 2), room // 2)
    first = margin + sides[0] / 2
    last = pixels - margin - sides[n - 1] / 2
    starts = [margin]
    for i in range(1, n):
        center = first + (last - first) * i / (n - 1)
        starts.append(max(starts[-1] + sides[i - 1] + gap, round(center - sides[i] / 2)))

    for row in range(n):
        for col in range(n):
            if row + col > n:
                break
            side = sides[row + col]
            x = starts[col] + (sides[col] - side) // 2
            y = starts[row] + (sides[row] - side) // 2
            # 4px 方格的 1.2px 圆角会覆盖两个中间像素，收至 1px 以保留实色直边。
            yield x, y, side, 1 if side == 4 else round(side * 0.3, 2)


@lru_cache(maxsize=128)
def _render_app_icon(pixels: int, color: str, dense: bool) -> QImage:
    image = QImage(pixels, pixels, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        for x, y, side, radius in app_icon_cells(pixels, dense):
            painter.drawRoundedRect(QRectF(x, y, side, side), radius, radius)
    return image


def app_icon_image(pixels: int, mode: str = "light", *, color: str | None = None,
                   compact: bool = False, dense: bool | None = None) -> QImage:
    """静态资源按原生尺寸选点阵，界面显式传入逻辑尺寸对应的点阵。"""
    if dense is None:
        dense = pixels >= APP_ICON_DENSE_SIZE
    # 各线程只读取缓存，返回隐式共享副本，隔离调用方的 DPR 或像素修改。
    return QImage(_render_app_icon(pixels, color or T.APP_ICON_MARK[mode], dense and not compact))


def app_icon_pixmap(size: int, mode: str = "light", *, color: str | None = None, compact: bool = False) -> QPixmap:
    return QPixmap.fromImage(app_icon_image(size, mode, color=color, compact=compact))


class _AppIconEngine(QIconEngine):
    def __init__(self, mode, compact):
        super().__init__()
        self.mode = mode
        self.compact = compact

    def clone(self):
        return _AppIconEngine(self.mode, self.compact)

    def availableSizes(self, mode, state):
        return [QSize(s, s) for s in APP_ICON_SIZES]

    def _pixmap(self, size, scale):
        pixels = size * scale
        side = min(pixels.width(), pixels.height())
        dense = min(size.width(), size.height()) >= APP_ICON_DENSE_SIZE
        image = app_icon_image(side, self.mode, compact=self.compact, dense=dense)
        pm = QPixmap.fromImage(image)
        pm.setDevicePixelRatio(scale)
        return pm

    def pixmap(self, size, mode, state):
        return self._pixmap(size, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        return self._pixmap(size / scale if _LEGACY_SIZE else size, scale)

    def paint(self, painter, rect, mode, state):
        scale = painter.device().devicePixelRatioF()
        pm = self._pixmap(rect.size(), scale)
        painter.drawPixmap(rect.topLeft(), pm)


@cache
def app_icon(mode: str = "light", *, compact: bool = False) -> QIcon:
    return QIcon(_AppIconEngine(mode, compact))
