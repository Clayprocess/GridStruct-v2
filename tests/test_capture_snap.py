"""冻结桌面上的物理坐标、异步点命中与遮罩回归，不访问真实窗口。"""
import ctypes
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from shiboken6 import isValid

from capture import DesktopCapture, ScreenFrame, ScreenManager, ScreenShotWindow, snap
from styles import tokens as T
from tools.check_capture_overlay import event, render
from tools.check_snap_hit import CLOSE, NEXT_TAB, FakeAccessible, FakeUiaTree, FakeUser32, TOOLBAR, WINDOW, settle, tree


@pytest.fixture
def desktop(qapp, monkeypatch):
    monkeypatch.setattr(snap, "_IS_WIN", False)
    controllers = []

    def build(records=((WINDOW, WINDOW, 1),), target=WINDOW):
        frames, screens = [], {}
        for logical, physical, scale in records:
            screen = qapp.primaryScreen() if not frames else object()
            screens[screen] = logical, physical, scale
            pixmap = QPixmap(physical.size())
            pixmap.fill(QColor(T.LIGHT["foreground"]))
            with QPainter(pixmap) as painter:
                painter.fillRect(target.translated(-physical.topLeft()), QColor(T.LIGHT["background"]))
            pixmap.setDevicePixelRatio(scale)
            frames.append(ScreenFrame(screen, logical, pixmap, physical.topLeft()))
        monkeypatch.setattr(ScreenManager.instance(), "_records", screens)
        # 离屏平台只有一个 QScreen；第二块屏的拓扑保存在快照中。
        from capture.overlay import _ScreenOverlay
        monkeypatch.setattr(_ScreenOverlay, "setScreen", lambda *_: None)
        c = ScreenShotWindow(DesktopCapture(frames))
        controllers.append(c)
        monkeypatch.setattr(c._manager, "cursor_sample", lambda: (c._pointer_pos, c._pointer_pixel, c._pointer_screen))
        d = c._snap
        d._only_window = True
        d._windows = [(7, target)]
        d._window_api = FakeUser32
        return c

    yield build
    for c in controllers:
        c.close()


LEFT = (QRect(0, 0, 2560, 1440), QRect(0, 0, 3840, 2160), 1.5)
RIGHT = (QRect(3840, 0, 1920, 1080), QRect(3840, 0, 1920, 1080), 1)


@pytest.mark.parametrize("target, point", [
    (QRect(101, 101, 101, 41), QPoint(80, 80)),
    (QRect(3800, 600, 100, 150), QPoint(3860, 650)),
    (QRect(3701, 2051, 139, 109), QPoint(2550, 1430)),
])
def test_physical_click_no_extra_pixels(desktop, target, point):
    c = desktop((LEFT, RIGHT), target)
    c._snap.detect(point)
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c.capture.pixel_bounds(c._sel, c.selection_pixels) == target
    image = c.capture.crop(c._sel, c.selection_pixels).toImage()
    expected = image.copy()
    expected.fill(QColor(T.LIGHT["background"]))
    assert image == expected


def test_overlay_move_and_close_preserves_shared_screen(desktop, qapp):
    c = desktop()
    original = c._manager.screens
    c._pick_pixel()
    c._windows[0].mouseMoveEvent(event(CLOSE.center()))
    assert c._frame_timer.isActive()
    c.close()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert all(isValid(screen) for screen in original)
    assert original == tuple(qapp.screens())


@pytest.mark.parametrize("lookup", ["screens", "logical", "physical"])
def test_deleted_screen_wrapper_refreshes_mapping(qapp, monkeypatch, lookup):
    manager = ScreenManager.instance()
    # 用可安全销毁的 QObject 模拟失效包装，不销毁平台实际显示器。
    stale = QObject()
    monkeypatch.setattr(manager, "screens", (stale,))
    monkeypatch.setattr(manager, "_records", {stale: (WINDOW, WINDOW, 1)})
    stale.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not isValid(stale)
    if lookup == "logical":
        assert manager.screen_at(QPoint(30, 30)) is qapp.primaryScreen()
    elif lookup == "physical":
        assert manager.physical_screen_at(QPoint(30, 30)) is qapp.primaryScreen()
    assert manager.screens == tuple(qapp.screens()) == tuple(manager._records)
    assert manager.screens[0].geometry() == qapp.primaryScreen().geometry()


def test_per_screen_mask_and_hits(desktop, monkeypatch):
    target = QRect(3800, 600, 100, 150)
    c = desktop((LEFT, RIGHT), target)
    point = QPoint(3860, 650)
    c._snap.detect(point)
    for selected in (False, True):
        if selected:
            c.mouse_press(event(point))
            c.mouse_release(event(point))
        for window, scale, outside, inside in [(c._windows[0], 1.5, (3820, 850), (3820, 700)),
                                                (c._windows[1], 1, (30, 500), (30, 700))]:
            image = render(window, scale)
            assert image.pixelColor(*outside) != window.frame.pixmap.toImage().pixelColor(*outside)
            assert image.pixelColor(*inside) == QColor(T.LIGHT["background"])
    outside = QPoint(3870, 500)
    c.mouse_press(event(outside))
    assert c._drag_mode == "replace" and c.selection_pixels == target
    monkeypatch.setattr(c._manager, "cursor_sample", lambda: (outside, outside, c._windows[1].frame.screen))
    c.mouse_release(event(outside))
    assert c.selection_pixels == target and c._drag_mode is None
    c._keep_open = True
    assert c.confirm()
    top = c.freeze_background()
    assert top == tuple(c._windows)
    assert all(window.windowHandle().transientParent() is None for window in c._windows)
    assert all(w.windowHandle().flags() & Qt.WindowDoesNotAcceptFocus for w in c._windows)


@pytest.mark.parametrize("reversed_dpi", [False, True])
def test_negative_origin_and_cross_screen_resize(desktop, monkeypatch, reversed_dpi):
    left = (QRect(-1920, 0, 1920, 1080), QRect(-1920, 0, 1920, 1080), 1)
    right = LEFT
    if reversed_dpi:
        left = (QRect(-3840, 0, 2560, 1440), QRect(-3840, 0, 3840, 2160), 1.5)
        right = (WINDOW, WINDOW, 1)
    target = QRect(-90, 300, 200, 160)
    c = desktop((left, right), target)
    pos = QPoint(20, 230 if not reversed_dpi else 320)
    c._snap.detect(pos)
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c.selection_pixels == target
    handle = c._manager.physical_rect_to_logical(target, c._windows[1].frame.screen).bottomRight()
    c.mouse_press(event(handle))
    assert c._drag_mode == 4
    new_pixel = c._drag_pixel + QPoint(13, 11)
    sample = c._manager._native_sample(new_pixel, c._windows[1].frame.screen)
    monkeypatch.setattr(c._manager, "cursor_sample", lambda: sample)
    c.mouse_release(event(sample[0]))
    assert c.selection_pixels == target.adjusted(0, 0, 13, 11)


def test_same_logical_box_and_wheel_keep_exact_pixels(desktop):
    area = QRect(0, 0, 500, 400)
    target = QRect(100, 100, 60, 40)
    c = desktop(((area, QRect(0, 0, 1000, 800), 2),), target)
    point = QPoint(55, 56)
    d = c._snap
    d.detect(point)
    original = QRect(c._snap_rect)
    target.translate(1, 0)
    d.detect(point)
    assert c._snap_rect == original
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c.selection_pixels == target
    c._set_selection(QRect())
    key = d._shown_key
    child = QRect(105, 105, 15, 12)
    d._hits[key] = child, [child], 0, (110, 112)
    d.redetect(point)
    d.step_level(1)
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c.selection_pixels == target


def test_pixel_sample_reused_on_retry_and_wasd(desktop, monkeypatch):
    c = desktop((LEFT,), LEFT[1])
    d = c._snap
    sample = c._manager.event_sample(QPointF(100 / 1.5, 101 / 1.5))
    assert sample[1] == QPoint(100, 101)
    monkeypatch.setattr(c._manager, "step_cursor", lambda *_: sample)
    c.key_press(SimpleNamespace(key=lambda: Qt.Key_D, modifiers=lambda: Qt.NoModifier), c._windows[0])
    assert d._point == (100, 101) and c._windows[0].loupe._pixel == QPoint(100, 101)
    d._refresh_hover()
    assert d._point == (100, 101)


def test_cross_screen_cell_and_physical_move(desktop, monkeypatch):
    raw = QRect(3800, 600, 100, 150)
    c = desktop((LEFT, RIGHT), raw.adjusted(-1, -1, 0, 0))
    c._select_cells(raw)
    assert c.selection_pixels == raw.adjusted(-1, -1, 0, 0)
    point = QPoint(3860, 675)
    c.mouse_press(event(point))
    end = QPoint(2540, 450)
    monkeypatch.setattr(c._manager, "cursor_sample", Mock(return_value=(end, QPoint(3810, 675), c._windows[0].frame.screen)))
    c.mouse_release(event(end))
    assert c.selection_pixels == raw.adjusted(-1, -1, 0, 0).translated(-50, 0)


@pytest.fixture
def detector(desktop):
    c = desktop()
    d = c._snap
    d._only_window = False
    d._worker = Mock()
    d._worker.abandon_if_hung.return_value = None
    d._frames = {}
    return c, d


def reply(d, rects, request=None, **kwargs):
    d._on_result(snap._Result(request or d._worker.submit.call_args.args[0], rects, **kwargs))


def test_cross_screen_wheel_preview_is_not_confirmed_on_new_leaf(desktop):
    parent = QRect(3500, 200, 1000, 650)
    left, right = QRect(3550, 300, 45, 30), QRect(4090, 500, 48, 26)
    c = desktop((LEFT, RIGHT), parent)
    d = c._snap
    d._only_window = False
    d._worker = Mock()
    d._worker.abandon_if_hung.return_value = None
    d._frames = {}
    d.detect(*c._manager._native_sample(left.center(), c._windows[0].frame.screen))
    reply(d, [left])
    d.step_level(1)
    assert d.pixels == parent and d.confirmed
    pos = right.center()
    d.detect(pos)
    assert d.pixels == parent and not d.confirmed
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert not c._sel and c._click_timer.isActive()
    reply(d, [right])
    assert c.selection_pixels == right
    assert c.capture.crop(c._sel, c.selection_pixels).size() == right.size()


def test_worker_retry_excludes_noncontaining_ancestor(desktop, qapp, monkeypatch):
    bogus = QRect(113, 16, 8, 7)
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (TOOLBAR, [3]), 3: (bogus, [4]), 4: (CLOSE, [])}, deepest=True)
    monkeypatch.setattr(snap, "_try_init_msaa", lambda: provider)
    d = desktop()._snap
    d._only_window = False
    d._frames = {}
    boxes = []
    d.regionDetected.connect(boxes.append)
    d.detect(CLOSE.center())
    settle(qapp, d)
    assert d._chain == [CLOSE, TOOLBAR, WINDOW]
    parents = provider.parent_calls
    inner, path, timestamp, point = d._hits[d._shown_key]
    d._hits[d._shown_key] = inner, path, timestamp - 1.04, point
    d._refresh_hover()
    settle(qapp, d)
    assert provider.parent_calls == parents and provider.calls >= 4
    assert d._chain == [CLOSE, TOOLBAR, WINDOW] and bogus not in boxes
    assert all(bogus not in full for full, _ in provider._walks.values())


def test_1000_swaps_only_publish_current(detector):
    c, d = detector
    published = []
    d.regionDetected.connect(published.append)
    for i in range(1000):
        a, b = (CLOSE, NEXT_TAB) if i % 2 == 0 else (NEXT_TAB, CLOSE)
        d.detect(a.center())
        request = d._active
        d.detect(b.center())
        before = len(published)
        reply(d, [a], request)
        assert len(published) == before
    reply(d, [b])
    assert c._snap_rect == b and published == [WINDOW, b]


def test_stale_points_and_parents(detector):
    c, d = detector
    a, b = CLOSE.center(), NEXT_TAB.center()
    boxes = []
    d.regionDetected.connect(boxes.append)
    d.detect(a)
    first = d._worker.submit.call_args.args[0]
    d.detect(b)
    second = d._worker.submit.call_args.args[0]
    reply(d, [CLOSE], first)
    assert CLOSE not in boxes and not d._hits
    d.detect(a)
    reply(d, [CLOSE], first)
    assert CLOSE not in boxes
    reply(d, [CLOSE], cells=(CLOSE,))
    reply(d, [], second, elapsed_ms=350)
    reply(d, [NEXT_TAB], second, parents=True)
    assert not d._slow and d.cells_at(a) == (CLOSE,) and c._snap_rect == CLOSE
    reply(d, [NEXT_TAB], parents=True)
    assert d._chain == [CLOSE, WINDOW]


@pytest.mark.parametrize("when", ["pressed", "released", "drag", "escape", "timeout"])
def test_fast_click(detector, when, monkeypatch):
    toast = Mock()
    monkeypatch.setattr("capture.overlay.show_toast", toast)
    c, d = detector
    a, b = CLOSE.center(), NEXT_TAB.center()
    d.detect(a)
    reply(d, [CLOSE])
    c.mouse_press(event(b))
    assert d._point == b.toTuple()
    if when == "pressed":
        reply(d, [NEXT_TAB])
    end = QPoint(400, 220) if when == "drag" else b
    request = d._worker.submit.call_args.args[0]
    c.mouse_release(event(end))
    if when == "escape":
        c.close()
    if when == "timeout":
        assert 0 < c._click_timer.interval() <= 40
        c._click_timer.timeout.emit()
        toast.assert_called_once()
    if when != "pressed":
        reply(d, [NEXT_TAB], request)
    if when in ("escape", "timeout"):
        assert c._sel.isNull()
    elif when == "drag":
        assert c._sel == QRect(b, end) and c.selection_pixels is None
    else:
        assert c._sel == NEXT_TAB and c.selection_pixels == NEXT_TAB
        assert not d._refresh_timer.isActive()


@pytest.mark.parametrize("dx", [0, 1])
def test_double_click_invalidates_waiting_single_click(detector, dx):
    c, d = detector
    first = CLOSE.center()
    second = first + QPoint(dx, 0)
    window = c._windows[0]
    window.mousePressEvent(event(first))
    window.mouseReleaseEvent(event(first))
    stale = d._active
    assert c._click_timer.isActive()
    window.mouseDoubleClickEvent(event(second))
    assert not c._click_timer.isActive() and d._active != stale
    assert d._active.point == second.toTuple()
    reply(d, [CLOSE], stale)
    assert not c._sel and not c._pending_snap
    target = CLOSE.adjusted(-3, -3, 3, 3)
    reply(d, [target])
    assert not c._sel and c._pending_snap == target
    window.mouseReleaseEvent(event(second))
    assert c.selection_pixels == target


def test_press_in_old_container_waits_for_same_point(detector):
    c, d = detector
    pos = NEXT_TAB.center()
    d.detect(pos - QPoint(20, 0))
    reply(d, [NEXT_TAB])
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c._sel.isNull()
    reply(d, [NEXT_TAB])
    assert c.selection_pixels == NEXT_TAB and not c._click_timer.isActive()


def test_click_at_new_point_inside_cached_control_waits_for_overlay(detector):
    c, d = detector
    overlay = QRect(220, 10, 400, 320)
    d.detect(NEXT_TAB.center())
    reply(d, [NEXT_TAB], control=NEXT_TAB)
    point = QPoint(240, 20)
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c._sel.isNull() and c._click_timer.isActive()
    reply(d, [overlay])
    assert c.selection_pixels == overlay


@pytest.mark.parametrize("target", [NEXT_TAB, QRect(200, 10, 400, 320)], ids=["button", "overlay"])
def test_slow_window_click_rechecks_one_pixel_move(detector, target):
    c, d = detector
    d.detect(NEXT_TAB.center())
    reply(d, [NEXT_TAB], control=NEXT_TAB, elapsed_ms=350)
    point = NEXT_TAB.center() + QPoint(1, 0)
    c.mouse_move(event(point))
    assert d.pixels == NEXT_TAB and d._worker.submit.call_count == 1
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c._sel.isNull() and c._click_timer.isActive()
    assert d._worker.submit.call_count == 2 and d._active.point == point.toTuple()
    reply(d, [target], control=target if target == NEXT_TAB else None)
    assert c.selection_pixels == target and not c._click_timer.isActive()


def test_press_frozen_against_late_packets(detector):
    c, d = detector
    pos = CLOSE.center()
    d.detect(pos)
    reply(d, [CLOSE])
    c.mouse_press(event(pos))
    reply(d, [WINDOW, CLOSE], parents=True)
    c.mouse_release(event(pos))
    assert c.selection_pixels == CLOSE and not d._refresh_timer.isActive()


@pytest.mark.parametrize("kind", [50000, 50011, 50014, 50020])
@pytest.mark.parametrize("visual_first", [True, False])
def test_control_over_visual(detector, kind, visual_first):
    c, d = detector
    pos = CLOSE.center()
    cell = CLOSE.adjusted(-14, -5, 14, 5)
    screen = c._windows[0].frame.screen
    d._frames = {screen: c._windows[0].frame}
    grid = ((cell,),)
    target = (7, WINDOW.getRect()), screen
    d._grids[target] = grid if visual_first else ()
    d.detect(pos)
    provider = FakeAccessible(tree(), uia={7})
    provider._uia = FakeUiaTree({"window": [("leaf", CLOSE)]}, {"leaf": kind})
    path = provider.hit_path(7, *pos.toTuple())
    reply(d, path, control=provider.control)
    d._grids[target] = grid
    d.detect(pos)
    expected = cell if kind == 50020 else CLOSE
    assert c._snap_rect == expected
    assert bool(d.cells_at(pos)) == (kind == 50020)
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c.selection_pixels == (cell.adjusted(-1, -1, 0, 0) if kind == 50020 else CLOSE)


@pytest.mark.parametrize("kind", [50000, 50011, 50014])
def test_image_inside_action_beats_visual_grid(detector, kind):
    c, d = detector
    pos = CLOSE.center()
    cell = CLOSE.adjusted(-30, -10, 30, 10)
    screen = c._windows[0].frame.screen
    d._frames = {screen: c._windows[0].frame}
    d._grids[(7, WINDOW.getRect()), screen] = ((cell,),)
    d.detect(pos)
    assert d.pixels == cell
    provider = FakeAccessible(tree(), uia={7})
    provider._uia = FakeUiaTree({"window": [("action", CLOSE)], "action": [("icon", CLOSE.adjusted(3, 3, -3, -3))]},
                                {"action": kind, "icon": 50006})
    path = provider.hit_path(7, *pos.toTuple())
    assert provider.control == CLOSE and path == [CLOSE]
    reply(d, path, control=provider.control)
    assert d.pixels == CLOSE and not d.cells_at(pos)
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c.selection_pixels == CLOSE


@pytest.mark.parametrize("backend", ["native", "browser", "uia"])
@pytest.mark.parametrize("mode", ["window", "dialog", "only_dialog", "hidden", "empty", "photo", "panel", "text"])
def test_foreground_overlapping_controls(backend, mode):
    layer = QRect(10, 10, 780, 580)
    content = QRect(50, 40, 600, 460)
    small = QRect(100, 90, 35, 25)
    back = QRect(30, 20, 700, 500) if mode == "text" else small
    marked = mode in ("window", "dialog", "only_dialog", "hidden", "empty")
    target = back if marked else content
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (target, [])},
                              browsers={1} if backend == "browser" else (),
                              uia={1} if backend == "uia" else ())
    tree = provider._uia = FakeUiaTree({
        "window": [("back", back), ("layer", layer)],
        "layer": [] if mode == "empty" else [("content", content)],
    }, {"layer": 50032 if mode in ("window", "hidden") else 50033,
        "back": 50020 if mode == "text" else 50000, "content": 50006 if mode == "photo" else 50020})
    if mode in ("dialog", "only_dialog", "empty"):
        tree.dialogs.add("layer")
    if mode == "only_dialog":
        tree.tree["window"] = [("layer", layer)]
    if mode == "hidden":
        tree._offscreen.add("layer")
    provider._role = Mock(return_value={"photo": 40, "panel": 16, "text": 42}.get(mode, 43))
    path = provider.hit_path(1, *small.center().toTuple())
    if mode == "hidden":
        assert path == [back]
    else:
        assert path[-1] == (layer if mode == "empty" else content)
        assert back not in path and provider.control != back
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired)


@pytest.mark.parametrize("back_kind", [50032, 50033], ids=["window", "pane"])
def test_explicit_dialog_beats_smaller_sibling_and_reuses_properties(back_kind):
    dialog, image = QRect(50, 60, 400, 350), QRect(85, 110, 135, 80)
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (image, [])})
    tree = provider._uia = FakeUiaTree({
        "window": [("back", QRect(90, 100, 190, 120)), ("dialog", dialog)],
        "back": [("button", QRect(100, 110, 120, 40))],
        "dialog": [("image", image)],
    }, {"back": back_kind, "dialog": 50033, "image": 50006})
    tree.dialogs.add("dialog")
    for x in (150, 151):
        assert provider.hit_path(1, x, 130) == [dialog, image]
    assert sorted(tree.dialog_reads) == ["back", "dialog"]


@pytest.mark.parametrize("visible", ["button", "panel", "pattern", "borderless"])
def test_frozen_pixels_resolve_reversed_sibling_hit(desktop, monkeypatch, qapp, visible):
    panel = QRect(40, 50, 680, 470)
    button = QRect(150, 230, 100, 36) if visible == "borderless" else QRect(150, 230, 140, 60)
    expected, behind = (button, panel) if visible in ("button", "borderless") else (panel, button)
    hit = button if visible == "borderless" else behind
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (hit, [])})
    provider._uia = FakeUiaTree({"window": [("button", button), ("panel", panel)]},
                                {"button": 50000, "panel": 50020})
    monkeypatch.setattr(snap, "_try_init_msaa", lambda: provider)
    c = desktop()
    d = c._snap
    d._only_window = False
    frame = c.capture.frames[0]
    with QPainter(frame.pixmap) as p:
        p.fillRect(panel, QColor(T.LIGHT["foreground"]))
        if visible == "pattern":
            for y in range(70, 510, 13):
                p.fillRect(60, y, 640, 5, QColor(T.LIGHT["secondary"]))
        if visible == "button":
            p.fillRect(button, QColor(T.LIGHT["background"]))
        if visible == "borderless":
            p.setPen(QColor(T.LIGHT["background"]))
            p.drawText(button, Qt.AlignCenter, "OK")
    d.detect(button.center())
    settle(qapp, d)
    assert d.pixels == expected and behind not in d._chain
    c.mouse_press(event(button.center()))
    c.mouse_release(event(button.center()))
    assert c.selection_pixels == expected


@pytest.mark.parametrize("browser", [True, False])
def test_front_render_window_wins_even_when_content_fills_it(browser):
    provider = FakeAccessible({1: (WINDOW, [2]), 2: (CLOSE, [])}, browsers={1} if browser else ())
    provider.widgets = {1: [7, 8]}
    provider._user32.IsWindowVisible = lambda hwnd: True
    provider._user32.ScreenToClient = lambda *_: True
    provider._user32.ChildWindowFromPointEx = lambda hwnd, *_: {1: 5, 5: 8, 8: 8}[hwnd]
    tree = provider._uia = FakeUiaTree({7: [("back", CLOSE)], 8: [("front", WINDOW)]}, {"front": 50006})
    tree._root = Mock(side_effect=lambda hwnd: Mock(value=hwnd))
    assert provider.hit_path(1, *CLOSE.center().toTuple()) == [WINDOW]
    tree._root.assert_called_once_with(8)
    provider.close()
    assert sorted(provider.released) == sorted(provider.acquired)


@pytest.mark.parametrize("warm", [False, True])
def test_hung_render_child_never_enters_com(warm):
    provider = FakeAccessible({1: (WINDOW, [])}, browsers={1})
    provider.widgets[1] = [8, 9]
    provider._user32.IsWindowVisible = lambda hwnd: True
    probes = provider._user32.SendMessageTimeoutW = Mock(side_effect=lambda hwnd, *_: hwnd != 8)
    names = provider._read_name = Mock()
    provider._uia = FakeUiaTree({"window": [("button", CLOSE)]})
    roots = provider._uia._root = Mock(wraps=provider._uia._root)
    if warm:
        provider.warm(1, None)
    assert provider.hit_path(1, 115, 18) == [CLOSE]
    checked = [call.args[0] for call in probes.call_args_list]
    assert checked.count(8) == 1 and 9 in checked
    assert [call.args[0] for call in names.call_args_list] == [1, 9]
    roots.assert_called_once_with(9)
    provider.close()
    assert sorted(provider.acquired) == sorted(provider.released)


@pytest.mark.parametrize("preferred", [True, False])
def test_uia_when_msaa_unavailable(preferred):
    provider = FakeAccessible(tree(), uia={1} if preferred else ())
    provider._uia = FakeUiaTree({"window": [("button", CLOSE)]})
    failed = provider._oleacc.AccessibleObjectFromWindow = Mock(return_value=-1)
    provider._user32.SendMessageTimeoutW = Mock(return_value=0)
    assert provider.hit_path(1, 115, 18) == [] and not provider._uia.fetched
    provider._user32.SendMessageTimeoutW.return_value = 1
    assert provider.hit_path(1, 115, 18) == [CLOSE]
    assert failed.call_count == int(not preferred)


@pytest.mark.parametrize("kind", [0, 50030])
def test_uia_weak_wrappers_and_hidden_leaf(kind):
    uia = FakeUiaTree({"window": [("hidden", CLOSE), ("shell", CLOSE), ("empty", QRect())],
                       "empty": [("button", NEXT_TAB.united(CLOSE))]}, {"empty": 50033, "shell": kind})
    uia._offscreen = {"hidden"}
    assert uia.path(1, 115, 18) == [NEXT_TAB.united(CLOSE)]
    assert uia._leaf[1].value == "button"


def test_refresh_keeps_msaa_role_and_parent(detector):
    c, d = detector
    cell = CLOSE.adjusted(-14, -5, 14, 5)
    screen = c._windows[0].frame.screen
    d._frames = {screen: c._windows[0].frame}
    d._grids[(7, WINDOW.getRect()), screen] = ((cell,),)
    pos = CLOSE.center()
    d.detect(pos)
    assert d._active.check_role
    reply(d, [cell, CLOSE], control=CLOSE)
    d.step_level(1)
    assert c._snap_rect == cell and not d.cells_at(pos)
    d.detect(pos + QPoint(1, 0))
    assert d._active.check_role
    refined = CLOSE.adjusted(-1, 0, 0, 0)
    reply(d, [cell, refined], control=refined)
    assert c._snap_rect == cell
    d.step_level(-1)
    assert d.pixels == refined and not d.cells_at(pos)


def test_msaa_action_role_and_interrupt_release():
    provider = FakeAccessible(tree())
    provider.check_role = True
    assert provider.hit_path(1, 115, 18)[-1] == provider.control == CLOSE
    provider.interrupted = lambda: provider.calls >= 4
    provider.hit_path(1, 115, 18)
    assert provider.calls == 4
    provider.close()
    assert sorted(provider.acquired) == sorted(provider.released)


def test_uia_interrupted_batch_releases_partial_cache():
    uia = snap._UiaTree.__new__(snap._UiaTree)
    uia._condition = uia._request = None
    uia._types, uia._offscreen, uia._children = {}, set(), {}
    released, fetched = [], []

    def call(pointer, index, types, *args):
        out = args[-1]._obj
        if index == 8:
            out.value = 101
        elif index == 3:
            out.value = 80
        elif index == 4:
            out.value = args[0] + 1
            fetched.append(out.value)
        elif index == 75:
            out.right, out.bottom = 10, 10
        elif index == 53:
            out.value = 50000
        else:
            assert index == 70
            out.value = 1

    uia._call = call
    uia._release = lambda p: released.append(p.value)
    uia.interrupted = lambda: len(fetched) >= 32
    assert not uia._kids(ctypes.c_void_p(102))
    assert released == list(range(1, 33)) + [101]
    assert not uia._children and not uia._types and not uia._offscreen


def test_uia_cell_over_its_text():
    provider = FakeAccessible(tree(), uia={1})
    provider.processes[1] = "excel.exe"
    provider._uia = FakeUiaTree({"window": [("cell", WINDOW), ("hidden", NEXT_TAB)], "cell": [("text", CLOSE)]},
                                {"cell": 50029, "hidden": 50029, "text": 50020})
    provider._uia._offscreen = {"hidden"}
    provider.hit_path(1, 115, 18)
    assert provider.cells == (WINDOW,)


def test_warm_yields_to_real_point(qapp, monkeypatch):
    entered, release, done = Event(), Event(), Event()
    calls = []

    def warm(hwnd, cursor):
        calls.append(hwnd)
        if hwnd == 1:
            entered.set()
            release.wait(3)
        else:
            done.set()

    provider = Mock(warm=warm, hit_path=lambda *_: calls.append("hit") or [CLOSE], cells=(), one_off=False)
    provider.ancestors.return_value = None
    monkeypatch.setattr(snap, "_try_init_msaa", lambda: provider)
    worker = snap._Worker(Mock(), [(1, None), (2, None)])
    try:
        assert entered.wait(2)
        worker.submit(snap._Request(object(), (7, WINDOW.getRect()), (115, 18), 1))
        release.set()
        assert done.wait(2)
        assert calls == [1, "hit", 2]
    finally:
        release.set()
        worker.stop()


@pytest.mark.parametrize("shell", [[], [NEXT_TAB]])
def test_slow_hit_kept_and_empty_retry(detector, shell):
    c, d = detector
    d.detect(NEXT_TAB.topLeft())
    reply(d, shell, weak=bool(shell))
    assert 100 <= d._refresh_timer.interval() <= 151
    d.detect(NEXT_TAB.center())
    reply(d, [NEXT_TAB], elapsed_ms=350)
    assert c._snap_rect == NEXT_TAB
    count = d._worker.submit.call_count
    d.detect(NEXT_TAB.center() + QPoint(1, 0))
    assert d._worker.submit.call_count == count and c._snap_rect == NEXT_TAB


def test_4000_cells_reuse_index_and_fast_sweep(detector, monkeypatch):
    c, d = detector
    cells = tuple(QRect(x * 10, y * 12, 10, 12) for y in range(50) for x in range(80))
    d._cells[7, WINDOW.getRect()] = cells
    clock = [10.0]
    monkeypatch.setattr("capture.overlay.time.monotonic", lambda: clock[0])
    d.detect(cells[0].center())
    first = d.grid_at(cells[0].center())
    for cell in cells[1:100] + cells[-2:]:
        clock[0] += .008
        d.detect(cell.center())
        assert d.grid_at(cell.center()) is first
        assert d.pixels == cell and c._snap_shown == cell
    assert c._snap_anim.state() == c._snap_anim.State.Stopped


def test_coalesced_motion_and_immediate_press(detector):
    c, d = detector
    c._pick_pixel()
    move = c._windows[0].mouseMoveEvent
    for x in range(100, 200):
        move(event(QPoint(x, 20)))
    assert not d._worker.submit.called
    c._flush_move()
    assert d._point == (199, 20) and d._worker.submit.call_count == 1
    move(event(QPoint(250, 40)))
    c.mouse_press(event(CLOSE.center()))
    c._flush_move()
    assert d._point == CLOSE.center().toTuple() and d._worker.submit.call_count == 2


def test_reduced_motion(desktop, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    c = desktop()
    c._show_snap(CLOSE, pixels=CLOSE)
    target = CLOSE.translated(35, 0)
    c._show_snap(target, animate=True, pixels=target)
    assert c._snap_shown == target and c._snap_anim.duration() == 0


@pytest.mark.parametrize("action", ["cross", "stay", "click", "close", "reduced"])
def test_cross_gap_does_not_flash_parent(detector, action):
    c, d = detector
    c._snap_anim.setDuration(T.MOTION_SNAP)
    d.detect(CLOSE.center())
    reply(d, [CLOSE])
    c._snap_anim.setCurrentTime(T.MOTION_SNAP)
    if action == "reduced":
        c._snap_anim.setDuration(0)

    def brightness(point=QPoint(400, 300)):
        return render(c._windows[0], 1).pixelColor(point).lightness()

    dim = brightness()
    lit = brightness(CLOSE.center())
    d.detect(QPoint(133, 18))
    reply(d, [WINDOW])
    assert d.pixels == WINDOW
    assert c._shown_pixels == CLOSE and c._expand_wait.isActive() and brightness() == dim
    if action == "close":
        c.close()
        assert not c._expand_wait.isActive()
        return
    if action == "click":
        c.mouse_press(event(QPoint(133, 18)))
        c.mouse_release(event(QPoint(133, 18)))
        assert c.selection_pixels == WINDOW and not c._expand_wait.isActive()
        return
    if action in ("stay", "reduced"):
        QTest.qWait(T.SNAP_EXPAND_DELAY + 30)
        assert not c._expand_wait.isActive() and c._shown_pixels == WINDOW
        if action == "stay":
            c._snap_anim.setCurrentTime(30)
            mid = brightness()
            assert brightness(CLOSE.center()) == lit
            c._snap_anim.setCurrentTime(T.MOTION_SNAP)
            assert dim < mid < brightness()
        assert brightness() > dim and c._reveal_from is None
        return
    d.detect(NEXT_TAB.center())
    reply(d, [NEXT_TAB])
    c._snap_anim.setCurrentTime(T.MOTION_SNAP)
    assert c._shown_pixels == NEXT_TAB and not c._expand_wait.isActive() and brightness() == dim


def test_slow_crossing_keeps_parent_dim(detector):
    c, d = detector
    c._show_snap(CLOSE, pixels=CLOSE)
    for x in (150, 220, 290, 360):
        c.mouse_move(event(QPoint(x, 18)))
        reply(d, [WINDOW])
        QTest.qWait(T.SNAP_EXPAND_DELAY // 3)
        assert c._shown_pixels == CLOSE
    last = CLOSE.translated(300, 0)
    c.mouse_move(event(last.center()))
    reply(d, [last])
    assert c._shown_pixels == last and not c._expand_wait.isActive()


def test_snap_motion_isolated_and_immediate(detector, monkeypatch):
    c, d = detector
    c._snap_anim.setDuration(T.MOTION_SNAP)
    clock = [90.0]
    monkeypatch.setattr("capture.overlay.time.monotonic", lambda: clock[0])
    c._show_snap(CLOSE, pixels=CLOSE)
    for dx in (1, 2, 320):
        clock[0] += .3
        box = CLOSE.translated(dx, 0)
        c._show_snap(box, animate=True, pixels=box)
        assert c._snap_shown == box
    clock[0] += .3
    final = box.translated(40, 0)
    c._show_snap(final, animate=True, pixels=final)
    assert 100 <= c._snap_anim.duration() <= 140
    assert c._snap_shown != final
    c._snap_step(.5)
    d._windows = [(7, final)]
    d._only_window = True
    c.mouse_press(event(final.center()))
    c.mouse_release(event(final.center()))
    assert c.selection_pixels == final


def wheel(c, delta):
    c.wheel(SimpleNamespace(angleDelta=lambda: QPoint(0, delta)))


def test_first_tick_before_hit(detector):
    from tools.check_snap_hit import CELL, ROW, TEXT

    c, d = detector
    d.detect(CLOSE.center())
    reply(d, [CLOSE])
    c.queue_move(event(TEXT.center()))
    wheel(c, 120)
    reply(d, [ROW, CELL, TEXT])
    assert d.pixels == CELL


def test_first_tick_during_parent_walk(desktop, qapp, monkeypatch):
    from tools.check_snap_hit import CELL, ROW, TEXT, page

    provider = FakeAccessible(page(), deepest=True)
    entered, release = Event(), Event()
    call = provider._call

    def delayed(node, index, *args):
        if index == 7 and provider._id(node) == 8:
            entered.set()
            release.wait(3)
        return call(node, index, *args)

    provider._call = delayed
    monkeypatch.setattr(snap, "_try_init_msaa", lambda: provider)
    c = desktop()
    d = c._snap
    d._only_window = False
    d._frames = {}
    try:
        d.detect(TEXT.center())
        assert entered.wait(2)
        qapp.processEvents()
        assert d.pixels == TEXT
        wheel(c, 120)
        assert d.pixels == CELL
    finally:
        release.set()
        settle(qapp, d)
    assert d.pixels == CELL
    wheel(c, 120)
    assert d.pixels == ROW


def test_wheel_skips_nearly_identical_boxes(detector):
    from tools.check_snap_hit import CELL, TEXT

    c, d = detector
    d.detect(TEXT.center())
    reply(d, [CELL, TEXT.adjusted(-2, -2, 2, 2), TEXT])
    wheel(c, 120)
    assert d.pixels == CELL
    wheel(c, -120)
    assert d.pixels == TEXT


@pytest.mark.parametrize("action", ["stay", "reverse", "jitter", "leave", "press", "pause", "two"])
def test_first_tick_waits_only_for_the_right_parent(detector, action):
    from tools.check_snap_hit import CELL, ROW, TABLE, TEXT

    c, d = detector
    pos = TEXT.center()
    d.detect(pos)
    request = d._active
    reply(d, [TABLE, TEXT], more_parents=True)
    wheel(c, 240 if action == "two" else 120)
    assert d.pixels == TEXT
    if action == "reverse":
        wheel(c, -120)
    elif action == "jitter":
        d.detect(pos + QPoint(3, 0))
        assert d._worker.submit.call_count == 1
    elif action == "leave":
        d.detect(pos + QPoint(4, 0))
        reply(d, [ROW, CELL, TEXT])
    elif action == "press":
        c.mouse_press(event(pos))
        c.mouse_release(event(pos))
    elif action == "pause":
        d.pause()
    reply(d, [CELL, TEXT], request, parents=True, more_parents=True)
    waiting = action in ("stay", "jitter", "two")
    assert d.pixels == (CELL if waiting else TEXT)
    reply(d, [TABLE, ROW, CELL, TEXT], request, parents=True)
    if action == "press":
        assert c.selection_pixels == TEXT
    assert d.pixels == (ROW if action == "two" else CELL if waiting else TEXT)


def test_wheel_animation_does_not_change_hover_timing(detector):
    from tools.check_snap_hit import CELL, TEXT

    c, d = detector
    c._snap_anim.setDuration(T.MOTION_SNAP)
    d.detect(TEXT.center())
    reply(d, [CELL, TEXT])
    wheel(c, 120)
    assert c._snap_anim.duration() == 80 and not c._expand_wait.isActive()
    wheel(c, -120)
    assert c._snap_anim.duration() == 80
    d.detect(CLOSE.center())
    reply(d, [CLOSE])
    assert c._snap_anim.duration() == 120


def test_wheel_ticks_and_interruptible_motion(detector):
    from tools.check_snap_hit import CELL, ROW, TABLE, TEXT

    c, d = detector
    c._snap_anim.setDuration(T.MOTION_SNAP)
    pos = TEXT.center()
    d.detect(pos)
    reply(d, [TABLE, ROW, CELL, TEXT])
    c._show_snap(TEXT, pixels=TEXT)
    for delta in (15, 30, 0, 60):
        wheel(c, delta)
        assert d.pixels == TEXT
    wheel(c, 15)
    assert d.pixels == CELL and c._snap_from == TEXT
    assert c._snap_shown not in (TEXT, CELL)
    c._snap_anim.setCurrentTime(15)
    halfway = QRect(c._snap_shown)
    assert halfway != TEXT and halfway != CELL
    wheel(c, -120)
    assert c._snap_from == halfway and d.pixels == TEXT
    wheel(c, 240)
    assert d.pixels == ROW
    wheel(c, 120)
    assert d.pixels == TABLE
    wheel(c, -240)
    assert d.pixels == CELL
    wheel(c, -120)
    assert d.pixels == TEXT
    c.mouse_press(event(pos))
    assert c._snap_shown == TEXT
    c.mouse_release(event(pos))
    assert c.selection_pixels == TEXT and not c._click_timer.isActive()


def test_large_jump_emphasizes_target_without_travel(detector):
    c, d = detector
    c._snap_anim.setDuration(T.MOTION_SNAP)
    d.detect(CLOSE.center())
    reply(d, [CLOSE])
    assert c._shown_pixels == CLOSE and 0 < c._snap_emphasis <= 1
    first = render(c._windows[0], 1)
    c._snap_anim.setCurrentTime(T.MOTION_SNAP)
    assert c._shown_pixels == CLOSE and c._snap_emphasis == 0
    assert render(c._windows[0], 1) != first


def test_parent_path_reused_on_return_not_overwritten_by_late_packets(detector):
    from tools.check_snap_hit import CELL, ROW, TABLE, TEXT

    c, d = detector
    pos = TEXT.center()
    d.detect(pos)
    first = d._active
    reply(d, [TEXT])
    reply(d, [TABLE, ROW, CELL, TEXT], parents=True)
    d.detect(CLOSE.center())
    reply(d, [CLOSE])
    d.detect(pos)
    assert d._chain == [TEXT, CELL, ROW, TABLE, WINDOW]
    wheel(c, 120)
    reply(d, [TEXT])
    assert d.pixels == CELL
    reply(d, [WINDOW, TEXT], first, parents=True)
    assert d._chain == [TEXT, CELL, ROW, TABLE, WINDOW] and d.pixels == CELL


def test_mixed_scale_slide_in_physical_pixels(desktop):
    box = QRect(3800, 450, 95, 100)
    c = desktop((LEFT, RIGHT), box)
    c._snap_anim.setDuration(T.MOTION_SNAP)
    inner = box.adjusted(17, 13, -18, -17)
    logical = c._manager.physical_rect_to_logical
    c._show_snap(logical(inner), pixels=inner)
    c._show_snap(logical(box), animate=True, pixels=box)
    c._snap_anim.setCurrentTime(15)
    assert box.contains(c._shown_pixels) and c._shown_pixels.contains(inner)
    assert c._shown_pixels not in (inner, box)
    c.mouse_press(event(QPoint(3860, 500)))
    c.mouse_release(event(QPoint(3860, 500)))
    assert c.selection_pixels == box


def test_dark_grid(qapp):
    from capture.visual_grid import cell_pixels, visual_grids
    from tests.test_capture_grid import sheet, DARK
    image, cells = sheet(1, DARK, 2)
    image.invertPixels()
    (grid,) = visual_grids(image, QPoint(), image.rect())
    assert sorted(r.getRect() for r in grid) == sorted(r.getRect() for r in cells)
    frame = ScreenFrame(qapp.primaryScreen(), image.rect(), QPixmap.fromImage(image), QPoint())
    assert cell_pixels(frame, cells[0]) == cells[0].adjusted(-1, -1, 1, 1)
