"""贴图几何。全局坐标与窗口局部坐标都用物理像素，仅在显式边界转换 DIP。"""

from dataclasses import dataclass, replace
from enum import Enum, IntFlag
from fractions import Fraction
from math import ceil, floor

Point = tuple[int, int]


def round_px(value) -> int:
    # 与 Qt qRound 一致，半整数向远离零的一侧取整。
    n = floor(abs(value) + Fraction(1, 2))
    return n if value >= 0 else -n


@dataclass(frozen=True)
class Rect:
    """左闭右开的整数矩形。"""

    x: int
    y: int
    w: int
    h: int

    @property
    def size(self) -> Point:
        return self.w, self.h

    def clamp(self, area: "Rect") -> "Rect":
        x = max(area.x, min(self.x, area.x + area.w - self.w))
        y = max(area.y, min(self.y, area.y + area.h - self.h))
        return Rect(x, y, self.w, self.h)

    def distance2(self, other: "Rect"):
        dx = max(self.x - other.x - other.w, other.x - self.x - self.w, 0)
        dy = max(self.y - other.y - other.h, other.y - self.y - self.h, 0)
        return dx * dx + dy * dy

    def overlap(self, other: "Rect") -> int:
        w = min(self.x + self.w, other.x + other.w) - max(self.x, other.x)
        h = min(self.y + self.h, other.y + other.h) - max(self.y, other.y)
        return max(0, w) * max(0, h)


@dataclass(frozen=True)
class Monitor:
    key: str
    bounds: Rect
    work: Rect
    dpr: Fraction
    logical_origin: Point

    def backing_px(self, px: int) -> int:
        return round_px(round_px(px / self.dpr) * self.dpr)

    def backing_frame(self, frame: Rect) -> Rect:
        """预测 Qt layered window 刷新时经整数 DIP 往返的框，不能用它反推 zoom。"""
        native = self.backing_px
        x, y = self.bounds.x, self.bounds.y
        return Rect(
            x + native(frame.x - x), y + native(frame.y - y), native(frame.w), native(frame.h)
        )

    def from_logical(self, x, y) -> Point:
        ox, oy = self.logical_origin
        return self.bounds.x + round_px((x - ox) * self.dpr), self.bounds.y + round_px(
            (y - oy) * self.dpr
        )


@dataclass(frozen=True)
class Desktop:
    monitors: tuple[Monitor, ...]

    def owner(self, frame: Rect) -> Monitor:
        # 未相交看两矩形的最近距离。相交面积相等时比较框心到屏的距离，
        # 全部相同才取快照顺序。坐标翻倍保留奇数宽高的半像素中心。
        cx, cy = 2 * frame.x + frame.w, 2 * frame.y + frame.h

        def rank(m):
            b = m.bounds
            dx = max(2 * b.x - cx, cx - 2 * (b.x + b.w), 0)
            dy = max(2 * b.y - cy, cy - 2 * (b.y + b.h), 0)
            return -frame.overlap(b), frame.distance2(b), dx * dx + dy * dy

        return min(self.monitors, key=rank)

    def at(self, x: int, y: int) -> Monitor | None:
        pixel = Rect(x, y, 1, 1)
        return next((m for m in self.monitors if m.bounds.overlap(pixel)), None)

    @staticmethod
    def to_logical(rect_px: Rect, monitor: Monitor):
        """整框按同一个屏幕投影，返回有理数 (x, y, w, h)。"""
        r, b, d = rect_px, monitor.bounds, monitor.dpr
        x, y = monitor.logical_origin
        return x + (r.x - b.x) / d, y + (r.y - b.y) / d, r.w / d, r.h / d

    def from_legacy_logical(self, x: int, y: int) -> Point:
        def distance(m):
            ox, oy, w, h = self.to_logical(m.bounds, m)
            dx = max(ox - x, x - ox - round_px(w) + 1, 0)
            dy = max(oy - y, y - oy - round_px(h) + 1, 0)
            return dx * dx + dy * dy

        monitor = min(self.monitors, key=distance)
        p = Rect(*monitor.from_logical(x, y), 1, 1).clamp(monitor.work)
        return p.x, p.y


class SizeMode(Enum):
    PHYSICAL = "physical"
    LOGICAL = "logical"


@dataclass(frozen=True)
class PinSpec:
    mode: SizeMode
    source_px: Point | None = None
    source_dpr: float = 1
    content_dip: tuple[float, float] | None = None
    zoom: float = 1
    rotation: int = 0
    chrome_px: int = 9
    chrome_dip: int = 7


@dataclass(frozen=True)
class PinLayout:
    dpr: Fraction
    window: Point
    content: Rect
    spec: PinSpec

    def _matrix(self):
        # 旋转后的包围盒归零，平移只在设备像素上量化一次。
        r = self.content
        a, b = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[self.spec.rotation]
        dx = r.x + (r.w if a < 0 or b > 0 else 0)
        dy = r.y + (r.h if a < 0 or b < 0 else 0)
        z = Fraction(str(self.spec.zoom))
        return a * z, b * z, dx, dy

    def image_to_window(self, x, y):
        a, b, dx, dy = self._matrix()
        return a * x - b * y + dx, b * x + a * y + dy

    def window_to_image(self, x, y):
        a, b, dx, dy = self._matrix()
        x, y = x - dx, y - dy
        det = a * a + b * b
        return (a * x + b * y) / det, (a * y - b * x) / det

    def scene_transform(self):
        """按 QTransform 六参数顺序，原图 DIP → 整窗视口 DIP。"""
        a, b, dx, dy = self._matrix()
        scale = Fraction(self.spec.source_dpr) / self.dpr
        return a * scale, b * scale, -b * scale, a * scale, dx / self.dpr, dy / self.dpr


def layout(spec: PinSpec, dpr: Fraction) -> PinLayout:
    dpr = Fraction(dpr)
    if spec.mode is SizeMode.LOGICAL:
        w, h = spec.content_dip
        m = spec.chrome_dip
        window = ceil((Fraction(w) + 2 * m) * dpr), ceil((Fraction(h) + 2 * m) * dpr)
        pad = round_px(m * dpr)
        return PinLayout(
            dpr, window, Rect(pad, pad, ceil(Fraction(w) * dpr), ceil(Fraction(h) * dpr)), spec
        )

    w, h = spec.source_px
    if spec.rotation in (90, 270):
        w, h = h, w
    z = Fraction(str(spec.zoom))
    w, h = max(1, round_px(w * z)), max(1, round_px(h * z))
    m = spec.chrome_px
    return PinLayout(dpr, (w + 2 * m, h + 2 * m), Rect(m, m, w, h), spec)


@dataclass(frozen=True)
class Anchor:
    """旋后内容归一化点 (u, v) 对应的全局物理点 (x, y)。"""

    u: float
    v: float
    x: int
    y: int


@dataclass(frozen=True)
class Placement:
    monitor: Monitor
    frame: Rect
    layout: PinLayout

    @property
    def content_origin(self) -> Point:
        return self.frame.x + self.layout.content.x, self.frame.y + self.layout.content.y

    @property
    def content(self) -> Rect:
        return Rect(*self.content_origin, *self.layout.content.size)


def drag_frame(grab_px: Point, cursor_px: Point, size: Point) -> Rect:
    return Rect(cursor_px[0] - grab_px[0], cursor_px[1] - grab_px[1], *size)


def _anchored(plan, anchor):
    r = plan.content
    grab = r.x + round_px(anchor.u * r.w), r.y + round_px(anchor.v * r.h)
    return drag_frame(grab, (anchor.x, anchor.y), plan.window)


def _layered_extent(length, monitors):
    # UpdateLayeredWindowIndirect 使用整窗 DIP 往返值。只在右/下补透明余量，
    # 一次选取全桌面都可表示的最小尺寸，换屏不改变内容、抓点或外窗尺寸。
    while any(m.backing_px(length) != length for m in monitors):
        length += 1
    return length


def fit_zoom(spec: PinSpec, desktop: Desktop, slot: Point):
    """为图片排布预留所有屏都能表示的外框，防止右、下透明余量压到相邻格。"""
    source = spec.source_px[::-1] if spec.rotation in (90, 270) else spec.source_px
    zoom = spec.zoom
    for extent, pixels in zip(slot, source):
        while extent > 2 * spec.chrome_px and any(
            m.backing_px(extent) != extent for m in desktop.monitors
        ):
            extent -= 1
        zoom = min(zoom, max(1, extent - 2 * spec.chrome_px) / pixels)
    return zoom


def _fit(plan, work):
    w, h = plan.window
    if w <= work.w and h <= work.h:
        return plan
    # 超出工作区的文字只裁视口，保留原始排版度量供换屏重排。
    r = plan.content
    w, h = min(w, work.w), min(h, work.h)
    x, y = min(r.x, (w - 1) // 2), min(r.y, (h - 1) // 2)
    content = Rect(x, y, min(r.w, w - 2 * x), min(r.h, h - 2 * y))
    return replace(plan, window=(w, h), content=content)


def _settle_seam(desktop, monitor, frame):
    # 无不动点时，沿回到本屏的方向二分到第一个归属稳定的整数位置。
    target = frame.clamp(monitor.bounds)
    dx, dy = target.x - frame.x, target.y - frame.y
    steps = max(abs(dx), abs(dy))
    lo, hi = 0, steps
    while hi - lo > 1:
        mid = (lo + hi) // 2
        candidate = Rect(
            frame.x + round(dx * mid / steps), frame.y + round(dy * mid / steps), *frame.size
        )
        if desktop.owner(candidate) == monitor:
            target, hi = candidate, mid
        else:
            lo = mid
    return target


def place(
    spec: PinSpec,
    desktop: Desktop,
    anchor: Anchor,
    *,
    current: Monitor | None,
    frozen: PinLayout | None = None,
    clamp_to_work: bool = True,
) -> Placement:
    """拖动只平移。静止时先按未夹紧的候选框求归属，再对文字和卡片夹紧。"""
    if frozen is not None or spec.mode is SizeMode.PHYSICAL:
        if frozen is None:
            base = layout(spec, Fraction(1))
            size = tuple(_layered_extent(n, desktop.monitors) for n in base.window)
            frozen = replace(base, window=size)
        frame = _anchored(frozen, anchor)
        m = desktop.owner(frame)
        return Placement(m, frame, replace(frozen, dpr=m.dpr))

    # 先夹紧再选屏会让每块屏都自洽，导致卡片松手后永远回到原屏。
    preferred = desktop.owner(Rect(anchor.x, anchor.y, 1, 1))
    order = sorted(desktop.monitors, key=lambda m: (m != current, m != preferred))
    candidates = {}
    owners = set()
    for m in order:
        plan = _fit(layout(spec, m.dpr), m.work)
        frame = _anchored(plan, anchor)
        owner = desktop.owner(frame)
        candidates[m] = frame, plan
        owners.add(owner)
        if owner == m:
            break
    else:
        # 三屏时，滞回只考虑候选框实际触及的归属屏。
        m = next(m for m in order if m in owners)
        frame, plan = candidates[m]
        if not clamp_to_work:
            frame = _settle_seam(desktop, m, frame)
    if clamp_to_work:
        frame = frame.clamp(m.work)
    return Placement(m, frame, plan)


class Edge(IntFlag):
    TOP = 1
    LEFT = 2
    RIGHT = 4
    BOTTOM = 8


def snap_px(frame: Rect, work: Rect, others: list[Rect], threshold_px: int) -> tuple[Rect, Edge]:
    def axis(start, length, low, high, neighbors, near, far):
        candidates = [(low - start, near), (high - start - length, far)]
        for left, right in neighbors:
            candidates.extend(
                (
                    (left - start, near),
                    (right - start - length, far),
                    (right - start, near),
                    (left - start - length, far),
                )
            )
        delta, edge = min(candidates, key=lambda item: abs(item[0]))
        return (start + delta, edge) if abs(delta) <= threshold_px else (start, Edge(0))

    x, horizontal = axis(
        frame.x,
        frame.w,
        work.x,
        work.x + work.w,
        ((r.x, r.x + r.w) for r in others),
        Edge.LEFT,
        Edge.RIGHT,
    )
    y, vertical = axis(
        frame.y,
        frame.h,
        work.y,
        work.y + work.h,
        ((r.y, r.y + r.h) for r in others),
        Edge.TOP,
        Edge.BOTTOM,
    )
    return Rect(x, y, *frame.size), horizontal | vertical
