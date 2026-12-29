"""物理桌面不变量，预期值以原图像素、独立光标轨迹和工作区为准。"""

import ast
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from pin import geometry as g

DPRS = (F(1), F(5, 4), F(3, 2), F(7, 4), F(2), F(9, 4))
ratios = st.sampled_from(DPRS)
lengths = st.integers(1, 12000)


def test_geometry_imports_only_pure_stdlib():
    tree = ast.parse(Path(g.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert not node.level
            names = [node.module]
        else:
            continue
        assert set(names) <= {"__future__", "dataclasses", "enum", "fractions", "math", "typing"}


@pytest.mark.parametrize("angle", (0, 90, 180, 270))
@given(w=lengths, h=lengths, src=ratios, dpr=ratios, data=st.data())
def test_physical_pixel_centers_and_scene(angle, w, h, src, dpr, data):
    spec = g.PinSpec(g.SizeMode.PHYSICAL, (w, h), src, rotation=angle, chrome_px=9)
    plan = g.layout(spec, dpr)
    width, height = (h, w) if angle in (90, 270) else (w, h)
    assert plan.content == g.Rect(9, 9, width, height)
    assert plan.window == (width + 18, height + 18) == g.layout(spec, F(1)).window
    x = data.draw(st.integers(0, w - 1)) + F(1, 2)
    y = data.draw(st.integers(0, h - 1)) + F(1, 2)
    rx, ry = {0: (x, y), 90: (h - y, x), 180: (w - x, h - y), 270: (y, w - x)}[angle]
    expected = rx + 9, ry + 9
    assert plan.image_to_window(x, y) == expected
    assert plan.window_to_image(*expected) == (x, y)
    a, b, c, d, dx, dy = plan.scene_transform()
    sx, sy = x / src, y / src
    assert ((a * sx + c * sy + dx) * dpr, (b * sx + d * sy + dy) * dpr) == expected
    assert (dx * dpr).denominator == (dy * dpr).denominator == 1


def monitor(key, x, y, w, h, dpr):
    return g.Monitor(key, g.Rect(x, y, w, h), g.Rect(x, y, w, h - 40), F(dpr), (x, y))


LEFT = monitor("L", 0, 0, 1920, 1200, F(5, 4))
RIGHT = monitor("R", 1920, 0, 2560, 1440, 1)
PAIR = g.Desktop((LEFT, RIGHT))
SECOND = g.Desktop(
    (monitor("A", 0, 0, 1920, 1080, F(3, 2)), monitor("B", 1920, 0, 2560, 1440, F(5, 4)))
)
NEGATIVE = monitor("N", -1600, -140, 1600, 1200, F(7, 4))
TOP = monitor("T", 0, -1440, 2560, 1440, F(9, 4))
DESKTOPS = (
    PAIR,
    SECOND,
    g.Desktop((NEGATIVE, LEFT)),
    g.Desktop((TOP, LEFT)),
    g.Desktop((NEGATIVE, TOP, LEFT)),
)


def test_owner_uses_intersection_then_distance_and_local_coordinates():
    assert PAIR.at(1920, 300) == RIGHT
    assert PAIR.at(-1, 0) is None
    assert PAIR.owner(g.Rect(1820, 100, 200, 100)) == LEFT
    assert PAIR.owner(g.Rect(1820, 1180, 180, 200)) == RIGHT
    assert PAIR.owner(g.Rect(2000, 1700, 100, 200)) == RIGHT
    cross = g.Rect(1915, 100, 10, 10)
    assert PAIR.to_logical(cross, LEFT) == (1532, 80, 8, 8)
    assert PAIR.to_logical(cross, RIGHT) == (1915, 100, 10, 10)
    assert PAIR.from_legacy_logical(1600, 100) == (1919, 125)
    assert PAIR.from_legacy_logical(1850, 100) == (1920, 100)
    assert DESKTOPS[2].from_legacy_logical(-1500, -40) == (-1425, 35)


@given(desktop=st.sampled_from(DESKTOPS), x=st.integers(-8000, 8000), y=st.integers(-4000, 4000))
def test_legacy_session_recovers_in_work_area(desktop, x, y):
    px, py = desktop.from_legacy_logical(x, y)
    work = desktop.at(px, py).work
    assert work.x <= px < work.x + work.w and work.y <= py < work.y + work.h


def test_backing_store_round_trip_is_relative_to_monitor_origin():
    # 125% 下 2px → 2 DIP → 3px，150% 下 4px → 3 DIP → 5px。
    assert LEFT.backing_frame(g.Rect(-2, 0, 502, 301)) == g.Rect(-3, 0, 503, 301)
    assert SECOND.monitors[0].backing_frame(g.Rect(4, 0, 4, 3)) == g.Rect(5, 0, 5, 3)
    assert NEGATIVE.backing_frame(g.Rect(-1599, -140, 7, 7)) == g.Rect(-1598, -140, 7, 7)


@given(
    desktop=st.sampled_from(DESKTOPS),
    w=lengths,
    h=lengths,
    x=st.integers(-2000, 4000),
    y=st.integers(-2000, 1500),
    rotation=st.sampled_from((0, 90, 180, 270)),
)
def test_physical_session_roundtrip_and_common_layered_extent(desktop, w, h, x, y, rotation):
    spec = g.PinSpec(g.SizeMode.PHYSICAL, (w, h), rotation=rotation)
    initial = g.place(spec, desktop, g.Anchor(0.5, 0.5, x, y), current=None)
    frame, content = initial.frame, initial.layout.content
    saved = (frame.x + content.x, frame.y + content.y)
    restored = g.place(spec, desktop, g.Anchor(0, 0, *saved), current=initial.monitor)
    assert restored == initial
    assert frame.size == initial.layout.window
    assert frame.w >= content.w + 18 and frame.h >= content.h + 18
    for m in desktop.monitors:
        assert m.backing_frame(frame).size == frame.size
        other = g.place(spec, desktop, g.Anchor(0, 0, m.work.x, m.work.y), current=m)
        assert other.frame.size == frame.size


@pytest.mark.parametrize("mode", list(g.SizeMode))
@given(grab=st.integers(0, 200), desktop=st.sampled_from((PAIR, SECOND)))
def test_frozen_drag_crosses_gap_once_each_way(mode, grab, desktop):
    spec = g.PinSpec(mode, (201, 101), content_dip=(176, 112))
    start = g.place(spec, desktop, g.Anchor(0, 0, 100, 100), current=None)
    frozen = start.layout
    c = frozen.content
    u = F(grab - c.x, c.w)
    current = start.monitor
    for path in (range(1490, 2181), range(2180, 1489, -1)):
        switches = 0
        for x in path:
            expected = g.drag_frame((grab, c.y), (x, 200), frozen.window)
            assert expected.x == x - grab and expected.y == 200 - c.y
            p = g.place(spec, desktop, g.Anchor(u, 0, x, 200), current=current, frozen=frozen)
            assert p.frame == expected and p.layout.window == expected.size
            assert p.monitor == desktop.owner(expected)
            assert p.layout.dpr == p.monitor.dpr
            switches += current != p.monitor
            current = p.monitor
        assert switches == 1


@given(
    desktop=st.sampled_from(DESKTOPS),
    x=st.integers(-2000, 4500),
    y=st.integers(-2000, 1500),
    w=st.integers(1, 480),
    h=st.integers(1, 360),
    u=st.fractions(0, 1),
    v=st.fractions(0, 1),
)
def test_logical_release_reflows_once_in_owner_work_area(desktop, x, y, w, h, u, v):
    spec = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(w, h))
    anchor = g.Anchor(u, v, x, y)
    p = g.place(spec, desktop, anchor, current=desktop.monitors[0])
    assert desktop.owner(p.frame) == p.monitor
    assert p.frame.overlap(p.monitor.work) == p.frame.w * p.frame.h
    assert 0 <= p.frame.w / p.monitor.dpr - (w + 14) < 1
    assert 0 <= p.frame.h / p.monitor.dpr - (h + 14) < 1
    assert g.place(spec, desktop, anchor, current=p.monitor) == p


@pytest.mark.parametrize("current", (LEFT, RIGHT))
@given(width=st.integers(1, 60).map(lambda n: 8 * n))
def test_seam_hysteresis_is_minimal_and_monotone(current, width):
    spec = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(width, 100), chrome_dip=0)
    wide = width * 5 // 4
    # u=0 时两候选分别越过对方的多数面积线，u=1 时两候选都自洽。
    for u, sign in ((0, -1), (1, 1)):
        begin, end = sorted((1920 + sign * wide // 2, 1920 + sign * width // 2))
        last = None
        for x in range(begin + 1, end + 1):
            p = g.place(spec, PAIR, g.Anchor(u, 0, x, 100), current=current, clamp_to_work=False)
            assert PAIR.owner(p.frame) == p.monitor == current
            actual = p.frame.x + u * p.frame.w
            assert abs(actual - x) <= (wide - width) // 2
            assert actual == (x if u else begin if current == LEFT else end + 1)
            assert last is None or last <= actual
            last = actual


def test_oversized_logical_viewport_and_vertical_seam():
    desktop = g.Desktop((TOP, LEFT))
    huge = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(4000, 3000))
    p = g.place(huge, desktop, g.Anchor(0, 0, 10, -1200), current=TOP)
    assert p.frame == p.monitor.work
    card = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(176, 112))
    p = g.place(card, desktop, g.Anchor(0, 0, 100, -100), current=TOP, clamp_to_work=False)
    assert p.monitor == desktop.owner(p.frame) == TOP


def test_snap_half_open_edges_and_work_threshold():
    work = NEGATIVE.work
    frame = g.Rect(-1597, -100, 197, 103)
    other = g.Rect(-1398, 7, 100, 100)
    assert g.snap_px(frame, work, [other], 4) == (
        g.Rect(-1595, -96, 197, 103),
        g.Edge.RIGHT | g.Edge.BOTTOM,
    )
    assert g.snap_px(frame, work, [], 3) == (g.Rect(-1600, -100, 197, 103), g.Edge.LEFT)
    assert g.snap_px(frame, work, [other], 1) == (frame, g.Edge(0))


@pytest.mark.parametrize("zoom", (0.2, 1.1**0.5, 1.25, 2, 5))
def test_zoom_does_not_scale_chrome_or_apply_source_dpr_twice(zoom):
    spec = g.PinSpec(g.SizeMode.PHYSICAL, (501, 303), 2, rotation=270, zoom=zoom)
    plan = g.layout(spec, F(3, 2))
    assert plan.content == g.Rect(9, 9, int(303 * zoom + 0.5), int(501 * zoom + 0.5))
    point = (F(1, 2), F(605, 2))
    assert plan.window_to_image(*plan.image_to_window(*point)) == point


def test_unrelated_third_monitor_cannot_capture_a_two_screen_cycle():
    desktop = g.Desktop((TOP, LEFT, RIGHT))
    card = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(200, 100), chrome_dip=0)
    p = g.place(card, desktop, g.Anchor(0, 0, 1810, 100), current=TOP)
    assert p.monitor == LEFT and p.frame == g.Rect(1670, 100, 250, 125)


def test_oversized_card_still_has_content_on_a_tiny_work_area():
    tiny = g.Monitor("small", g.Rect(0, 0, 12, 12), g.Rect(0, 0, 12, 10), F(2), (0, 0))
    card = g.PinSpec(g.SizeMode.LOGICAL, content_dip=(176, 112))
    p = g.place(card, g.Desktop((tiny,)), g.Anchor(0, 0, 0, 0), current=None)
    assert p.frame == tiny.work
    assert p.layout.content.w > 0 and p.layout.content.h > 0


def test_equal_area_prefers_monitor_closer_to_frame_center():
    # 左屏交集 200×50，右屏交集 100×100，框心距左屏 0，距右屏 50。
    desktop = g.Desktop((RIGHT, LEFT))
    assert desktop.owner(g.Rect(1720, 1150, 300, 100)) == LEFT


def test_window_at_125_percent_pads_only_unrepresentable_side():
    p = g.place(
        g.PinSpec(g.SizeMode.PHYSICAL, (484, 283)), PAIR, g.Anchor(0, 0, 109, 109), current=None
    )
    assert p.frame == g.Rect(100, 100, 503, 301)
    assert p.layout.content == g.Rect(9, 9, 484, 283)


@pytest.mark.parametrize("angle", (0, 90, 180, 270))
def test_grid_fit_includes_layered_padding(angle):
    spec = g.PinSpec(g.SizeMode.PHYSICAL, (700, 500), rotation=angle)
    slot = 502, 502
    zoom = g.fit_zoom(spec, PAIR, slot)
    target = g.place(replace(spec, zoom=zoom), PAIR, g.Anchor(0, 0, 9, 9), current=LEFT)
    assert max(target.frame.size) == 501
    assert max(target.layout.content.size) == 483
