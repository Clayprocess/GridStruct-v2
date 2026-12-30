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


# Qt 6.7 的 QIcon.pixmap 已将尺寸乘过 DPR，6.8 起才传逻辑尺寸。
_LEGACY_SIZE = QLibraryInfo.version().segments()[:2] < [6, 8]


class _PaintedEngine(QIconEngine):
    """按当前请求尺寸与缩放按需绘制，避免创建图标时预绘 7 档 DPI 位图。"""

    def __init__(self, size: QSize, drawers: dict, pixmaps: dict | None = None):
        super().__init__()
        self.size = QSize(size)
        self.drawers = drawers
        self._pixmaps = {} if pixmaps is None else pixmaps

    def clone(self):
        return _PaintedEngine(self.size, self.drawers, self._pixmaps)

    def availableSizes(self, mode=QIcon.Normal, state=QIcon.Off):
        return [QSize(self.size)]

    def _pixmap(self, size, mode, state, scale):
        if size.isEmpty():
            return QPixmap()
        if (mode, state) not in self.drawers and (QIcon.Normal, state) not in self.drawers:
            state = QIcon.Off
        source_mode = mode if (mode, state) in self.drawers else QIcon.Normal
        draw = self.drawers.get((source_mode, state))
        if draw is None:
            return QPixmap()
        pixels = size * scale
        w, h = max(1, pixels.width()), max(1, pixels.height())
        key = (source_mode, state, w, h, scale)
        pm = self._pixmaps.get(key)
        if pm is None:
            pm = QPixmap(w, h)
            pm.fill(Qt.transparent)
            with QPainter(pm) as p:
                p.setRenderHint(QPainter.Antialiasing)
                p.scale(w / self.size.width(), h / self.size.height())
                draw(p, QRectF(0, 0, self.size.width(), self.size.height()))
            pm.setDevicePixelRatio(scale)
            self._pixmaps[key] = pm
        if mode != source_mode:
            return QApplication.style().generatedIconPixmap(mode, pm, QStyleOption())
        return pm

    def pixmap(self, size, mode, state):
        return self._pixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        return self._pixmap(size / scale if _LEGACY_SIZE else size, mode, state, scale)

    def paint(self, painter, rect, mode, state):
        scale = painter.device().devicePixelRatioF()
        pm = self._pixmap(rect.size(), mode, state, scale)
        painter.drawPixmap(rect.topLeft(), pm)


def painted_icon(size: QSize, draw, icon: QIcon | None = None,
                 mode=QIcon.Normal, state=QIcon.Off) -> QIcon:
    """按需绘制同一图形。draw(painter, rect) 按逻辑像素作画，传入 icon 时追加到它上面。"""
    result = QIcon() if icon is None else icon
    drawers = {} if result.isNull() else result._painted_drawers.copy()
    drawers[mode, state] = draw
    result.swap(QIcon(_PaintedEngine(size, drawers)))
    result._painted_drawers = drawers
    return result


def paint_svg(painter: QPainter, name: str, color: str, rect: QRectF) -> None:
    """把图标按矢量直接画进 rect，不经过中间位图。"""
    # QML provider 可能在其他线程绘制，只共用字节，不跨线程共享渲染器。
    QSvgRenderer(_svg_bytes(name, color)).render(painter, rect)


def icon_image(name: str, color: str, pixels: QSize) -> QImage:
    """两端直接画到相同的物理像素画布，避免中间缩放改变轮廓边缘。"""
    if name == "gridstruct":
        # 关于页始终使用完整的 13 格标识，独立于窗口和托盘的小尺寸版本。
        return app_icon_image(pixels.width(), color=color, dense=True)
    # QImage 隐式共享，返回副本避免调用方设置 DPR 时改到缓存。
    return QImage(_render_icon(name, color, pixels.width(), pixels.height()))


@lru_cache(maxsize=512)
def _render_icon(name: str, color: str, width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        paint_svg(painter, name, color, QRectF(image.rect()))
    return image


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
# Windows 11 任务栏按钮取 ICO 的 40px 帧缩小绘制，40/48/56 必须保留八点阵。
APP_ICON_DENSE_SIZE = 64


def app_icon_cells(pixels: int, dense: bool):
    """先定等距中心网格，再将各条斜线的方格贴到最近的整像素边界。"""
    n = 4 if dense else 3
    gap = 2 if pixels >= 24 else 1
    core = int(pixels * (3 / 16 if dense else 1 / 4) + 0.5)
    # 小尺寸需先留出间隙和两侧各 1px 外边距，核心格共用同一边长。
    room = pixels - (n - 1) * gap
    core = min(core, (room - 2) // n)
    shoulder = int(core * (5 / 6 if dense else 0.9) + 0.5)
    tip = int(core * (2 / 3 if dense else 0.75) + 0.5)
    sides = [core] * (n - 1) + [shoulder, tip]
    margin = min(round(pixels / 16), (room - n * core) // 2)
    # 两端按实际外轮廓居中，中间各列共用等距中心，不逐格累积舍入误差。
    first = margin + core / 2
    last = pixels - margin - shoulder / 2
    step = (last - first) / (n - 1)
    for row in range(n):
        for col in range(n):
            if row + col > n:
                break
            side = sides[row + col]
            x = int(first + col * step - side / 2 + 0.5)
            y = int(first + row * step - side / 2 + 0.5)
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
        if size.isEmpty():
            return QPixmap()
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
