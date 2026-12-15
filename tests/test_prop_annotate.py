"""#106 分数像素遮罩、缩放固定点、标注历史与浮动工具条。"""

from contextlib import contextmanager
from itertools import product
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from annotate import AnnotationCanvas, FloatPanel, MarkStyle
from annotate.canvas import _handles, _ResizeMark
from annotate.commands import MoveMarksCommand
from annotate.items import (
    ArrowMarkItem, LineMarkItem, MosaicMarkItem, PencilMarkItem, RectMarkItem, SerialMarkItem,
    TextMarkItem, _mosaic, _mosaic_tile,
)
from annotate.options import ToolOptions
from styles import tokens as T


@contextmanager
def closing(widget):
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QApplication.processEvents()


@contextmanager
def canvas_for(source):
    with TemporaryDirectory() as folder:
        prefs = QSettings(f"{folder}/settings.ini", QSettings.IniFormat)
        with patch("annotate.canvas.get_settings", return_value=prefs), \
             patch("annotate.toolbar.get_settings", return_value=prefs), \
             closing(AnnotationCanvas(source)) as canvas:
            canvas.styles["mosaic"].mosaic_shape = "rect"
            yield canvas


def marks(scene):
    return [item for item in scene.items(Qt.AscendingOrder) if hasattr(item, "style_keys")]


def striped(w, h):
    source = QPixmap(w, h)
    source.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(source) as painter:
        ink = QColor(T.LIGHT["foreground"])
        for x in range(0, w, 3):
            painter.fillRect(x, 0, 1, h, ink)
        for y in range(0, h, 5):
            painter.fillRect(0, y, w, 1, ink)
    return source


def check_painted_mask(item, source, pixels):
    # 在透明底上单独画遮罩，直接对比每个像素的覆盖情况，包括与原图同色的区域。
    image = QImage(source.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    image.setDevicePixelRatio(source.devicePixelRatio())
    with patch("annotate.items._tiles", {}), QPainter(image) as painter:
        item.paint(painter, None, None)
    image.setDevicePixelRatio(1)
    expected = QImage(source.size(), QImage.Format_Alpha8)
    expected.fill(0)
    with QPainter(expected) as painter:
        painter.fillRect(pixels, QColor(T.PAPER_BACKGROUND))
    assert image.convertToFormat(QImage.Format_Alpha8) == expected


def covered_pixels(rect, source):
    # 逐个检查物理像素中心，Qt 恰好半格时边界向右下舍入。
    dpr = source.devicePixelRatio()
    xs = [x for x in range(source.width()) if rect.left() * dpr < x + .5 <= rect.right() * dpr]
    ys = [y for y in range(source.height()) if rect.top() * dpr < y + .5 <= rect.bottom() * dpr]
    return QRect(xs[0], ys[0], len(xs), len(ys)) if xs and ys else QRect()


@settings(max_examples=30)
@given(dpr=st.sampled_from([1, 1.25, 1.5, 1.75, 2]), w=st.integers(60, 310), h=st.integers(60, 310),
       start=st.tuples(st.integers(-15, 90), st.integers(-15, 90)),
       end=st.tuples(st.integers(-35, 325), st.integers(-35, 325)))
@example(dpr=1.25, w=263, h=263, start=(130, 45), end=(132, 220))
@example(dpr=1.25, w=263, h=263, start=(130, 45), end=(130, 220))
@example(dpr=1.25, w=263, h=263, start=(130, 45), end=(130, 219))
@example(dpr=1.5, w=263, h=263, start=(45, 130), end=(185, 130))
@example(dpr=1.5, w=263, h=263, start=(45, 130), end=(184, 130))
@example(dpr=1.5, w=263, h=263, start=(45, 130), end=(186, 132))
def test_mask_clip_and_history(qapp, dpr, w, h, start, end):
    source = striped(w, h)
    source.setDevicePixelRatio(dpr)
    with canvas_for(source) as canvas:
        canvas.set_tool_by_id("mosaic")
        tool, scene, stack = canvas._tool, canvas.scene(), canvas._undo
        tool.on_press(scene, QPointF(5, 5), stack)
        tool.on_release(QPointF(25, 25), stack)
        previous, = marks(scene)
        canvas.undo()
        a, b = QPointF(*start), QPointF(*end)
        tool.on_press(scene, a, stack)
        item = tool._item
        tool.on_move(b)
        area = QRectF(a, b).normalized()
        if area.isEmpty() or max(area.width(), area.height()) < 4:
            # 默认强度的点按实际覆盖 20×20 逻辑像素。
            area = QRectF(b.x() - 10, b.y() - 10, 20, 20)
        pixels = covered_pixels(area, source)
        preview = item.boundingRect()
        check_painted_mask(item, source, pixels)
        tool.on_release(b, stack)
        if pixels.isEmpty():
            assert preview.isEmpty() and not marks(scene) and stack.index() == 0
            canvas.redo()
            assert marks(scene) == [previous]
        else:
            assert preview == area.intersected(scene.sceneRect()) == item.boundingRect()
            assert item.pixel_rect(preview) == pixels and source.rect().contains(pixels)
            assert marks(scene) == [item] and stack.index() == 1 and not stack.canRedo()
            canvas.undo()
            assert not marks(scene)
            canvas.redo()
            assert marks(scene) == [item] and item.pixel_rect(item.boundingRect()) == pixels


@given(strength=st.integers(3, 19), mode=st.sampled_from(["pixel", "blur"]))
@example(strength=10, mode="pixel")
@settings(max_examples=20)
def test_tile_seams(qapp, strength, mode):
    # 整图边缘取完整格，内部的 256px 分界则刻意落在一格中间。
    size = (256 // strength + 2) * strength
    source = striped(size, size)
    whole = _mosaic(source, mode, strength)
    with patch("annotate.items._tiles", {}):
        for x, y in product(range(2), repeat=2):
            tile = _mosaic_tile(source, mode, strength, x, y)
            expected = whole.copy(QRect(256 * x, 256 * y, 256, 256).intersected(source.rect()))
            assert tile.toImage() == expected.toImage()


def shape(kind, width, height):
    style = MarkStyle()
    style.mosaic_shape = "rect"
    style.arrow_type = "curve"
    a, b = QPointF(10.5, 12), QPointF(10.5 + width, 12 + height)
    if kind in ("line", "arrow"):
        item = ArrowMarkItem(style) if kind == "arrow" else LineMarkItem(style)
        item.set_line(a, b)
        if kind == "arrow":
            item.set_control_point(QPointF(20, 31))
    elif kind == "pencil":
        item = PencilMarkItem(style)
        item.move_to(a)
        item.line_to(b)
    else:
        item = RectMarkItem(style) if kind == "rect" else MosaicMarkItem(style, QPixmap(120, 120))
        item.set_rect(QRectF(a, b))
    item.setPos(5, -2.5)
    return item


def geometry(item):
    return (_handles(item), item.transform(), item.pos(), getattr(item, "control_point", None))


@settings(max_examples=25)
@given(kind=st.sampled_from(["rect", "mosaic", "arrow", "line", "pencil"]),
       width=st.integers(1, 64), height=st.integers(4, 64), index=st.integers(0, 3),
       path=st.lists(st.tuples(st.integers(-90, 90), st.integers(-90, 90)), min_size=1, max_size=9))
@example(kind="mosaic", width=1, height=32, index=0, path=[(15, 45), (-20, 5), (8, 0)])
@example(kind="rect", width=2, height=6, index=3, path=[(100, -10), (-10, -20)])
@example(kind="arrow", width=5, height=12, index=0, path=[(5, 11), (-8, -22)])
def test_resize_returns_to_start(qapp, kind, width, height, index, path):
    item = shape(kind, width, height)
    original = geometry(item)
    points = original[0]
    index %= len(points)
    opposite = (index + len(points) // 2) % len(points)
    start, fixed = points[index], points[opposite]
    resize = _ResizeMark(item, index, start)
    for dx, dy in path:
        resize.preview(start + QPointF(dx, dy))
        current = _handles(item)
        assert (current[opposite] - fixed).manhattanLength() < 1e-6
        span = current[index] - fixed
        if len(points) == 2:
            assert span.x() ** 2 + span.y() ** 2 >= 16
        else:
            for old, new in zip((start - fixed).toTuple(), span.toTuple()):
                assert old * new > 0 and abs(new) >= min(abs(old), 4) - 1e-6
            if kind == "mosaic":
                assert item.transform().isIdentity()
    final = geometry(item)
    resize.undo()
    assert geometry(item) == original
    resize.redo()
    assert geometry(item) == final
    resize.preview(start)
    assert geometry(item) == original


def rich_text(item):
    # Qt 会合并相邻同样式的 span，核对每个字符实际使用的字体和颜色。
    cursor = item.textCursor()
    result = []
    for index, char in enumerate(item.toPlainText(), 1):
        cursor.setPosition(index)
        fmt = cursor.charFormat()
        result.append((char, fmt.font(), fmt.foreground(), fmt.textOutline()))
    return result


def snapshot(scene):
    items = marks(scene)
    assert all(item.isVisible() for item in items)
    indices = [item.index for item in items if isinstance(item, SerialMarkItem)]
    assert indices == list(range(1, len(indices) + 1))
    next_index = scene.property("serial_next")
    if indices or next_index is not None:
        assert next_index == len(indices) + 1
    return next_index, {
        item: (geometry(item), vars(item.style).copy(), getattr(item, "index", None),
               rich_text(item) if isinstance(item, TextMarkItem) else None)
        for item in items
    }


def draw(canvas, kind, step):
    canvas.set_tool_by_id(kind)
    tool = canvas._tool
    start = QPointF(25 + step % 5 * 40, 35)
    tool.on_press(canvas.scene(), start, canvas._undo)
    item = tool._item
    if kind == "text":
        item.setHtml("<b>A</b><i>B</i>")
        tool.finish(canvas._undo)
    else:
        tool.on_release(start + QPointF(36, 40), canvas._undo)
    return item


def interrupt(canvas, action):
    canvas.set_tool_by_id("rect")
    view = canvas.viewport()
    start = canvas.mapFromScene(12, 110)
    end = start + (QPoint(1, 1) if action == "invalid" else QPoint(40, 15))
    QTest.mousePress(view, Qt.LeftButton, Qt.AltModifier, start)
    item = canvas._tool._item
    QTest.mouseMove(view, end)
    if action == "invalid":
        canvas.undo()
    elif action == "esc":
        QTest.keyClick(canvas, Qt.Key_Escape)
    else:
        canvas.set_tool_by_id("pencil")
    assert not canvas._drawing
    QTest.mouseRelease(view, Qt.LeftButton, pos=end)
    return item


TOOLS = ("serial", "rect", "ellipse", "arrow", "text", "mosaic")
ACTIONS = (*TOOLS, "move", "style", "resize", "delete", "multi", "erase", "undo", "redo",
           "esc", "switch", "invalid")


def change(canvas, order, action, step):
    scene, stack = canvas.scene(), canvas._undo
    if action in TOOLS:
        return [*order, draw(canvas, action, step)]
    if action in ("esc", "switch"):
        return [*order, interrupt(canvas, action)]

    item = order[step % len(order)]
    if action in ("delete", "multi"):
        targets = [item] if action == "delete" else order[::2]
        canvas._delete_marks(targets)
        return [mark for mark in order if mark not in targets]
    if action == "erase":
        canvas.set_tool_by_id("eraser")
        tool = canvas._tool
        tool.on_press(scene, QPointF(0, 35), stack)
        end = QPointF(275, 35)
        tool.on_move(end)
        hidden = [mark for mark in order if not mark.isVisible()]
        tool.on_release(end, stack)
        assert all(mark.isVisible() for mark in hidden)
        return [mark for mark in order if mark not in hidden]
    if action == "move":
        before = {mark: mark.pos() for mark in order[::2]}
        after = {mark: point + QPointF(3, 1) for mark, point in before.items()}
        stack.push(MoveMarksCommand(before, after))
        assert all(mark.pos() == pos for mark, pos in after.items())
    elif action == "style":
        scene.clearSelection()
        item.setSelected(True)
        key = {"text": "font_size", "serial": "serial_size", "mosaic": "mosaic_strength"}.get(
            item.tool_id, "width")
        if isinstance(item, ArrowMarkItem):
            key = "arrow_type"
            value = "line" if item.control_point is not None else "curve"
        else:
            value = getattr(item.style, key) + 1
        canvas.update_style(key, value)
        assert getattr(item.style, key) == value
    elif action == "resize":
        index = 1 if isinstance(item, ArrowMarkItem) else 2
        start = _handles(item)[index]
        command = _ResizeMark(item, index, start)
        command.preview(start + QPointF(6, 8))
        stack.push(command)
        assert _handles(item)[index] == start + QPointF(6, 8)
    return order


@settings(max_examples=25)
@given(actions=st.lists(st.sampled_from(ACTIONS), min_size=5, max_size=20))
@example(actions=["serial", "rect", "serial", "mosaic", "serial", "multi", "undo", "delete", "redo"])
@example(actions=["arrow", "resize", "style", "undo", "redo", "text", "style", "move", "erase", "undo", "redo"])
@example(actions=["mosaic", "invalid", "switch", "undo", "redo", "esc", "delete", "undo"])
@example(actions=["text", "style", "arrow", "resize", "serial", "serial", "delete", "undo"])
def test_annotation_history(qapp, actions):
    with canvas_for(striped(280, 150)) as canvas:
        canvas.styles["arrow"].arrow_type = "curve"
        canvas.resize(280, 150)
        canvas.show()
        scene, stack = canvas.scene(), canvas._undo
        history = [snapshot(scene)]
        cursor = 0
        # 先走含分支的历史，再逐步退到底、重做到顶。字典比较不含顺序，单独检查叠放。
        replay = ["undo"] * len(actions) + ["redo"] * len(actions)
        for step, action in enumerate(actions + replay):
            order = list(history[cursor][1])
            if action == "undo":
                canvas.undo()
                cursor = max(0, cursor - 1)
            elif action == "redo":
                canvas.redo()
                cursor = min(len(history) - 1, cursor + 1)
            elif action == "invalid":
                interrupt(canvas, action)
            else:
                if not order and action not in TOOLS:
                    action = "serial"
                expected = change(canvas, order, action, step)
                assert marks(scene) == expected
                if action != "erase" or expected != order:
                    cursor += 1
                    history[cursor:] = [snapshot(scene)]
            assert (stack.index(), stack.count()) == (cursor, len(history) - 1)
            assert marks(scene) == list(history[cursor][1])
            assert snapshot(scene) == history[cursor]


@settings(max_examples=20)
@given(screen=st.sampled_from([(640, 480), (1280, 600), (1024, 819), (2560, 1440)]),
       x=st.integers(0, 100), y=st.integers(0, 100),
       tools=st.lists(st.sampled_from(["text", "rect", "serial", "arrow", "mosaic", "eraser"]),
                      min_size=2, max_size=4, unique=True))
@example(screen=(1024, 819), x=100, y=91, tools=["text", "rect", "mosaic"])
@example(screen=(640, 480), x=100, y=100, tools=["text", "rect", "serial", "mosaic"])
def test_panel_anchor(qapp, screen, x, y, tools):
    w, h = screen
    geo = QRect(0, 0, w, h)
    region = QRect((w - 185) * x // 100, (h - 149) * y // 100, 185, 149)
    display = SimpleNamespace(availableGeometry=lambda: geo)
    with canvas_for(striped(185, 149)) as canvas, \
         patch("ui.motion.motion_enabled", return_value=False), \
         patch("annotate.toolbar.QGuiApplication.screenAt", return_value=display), \
         closing(FloatPanel()) as panel:
        panel.set_options_widget(ToolOptions(canvas))
        panel.toolSelected.connect(canvas.set_tool_by_id)
        canvas.toolChanged.connect(panel.mark_tool)
        # 与 AnnotationWindow 一致，在控件重新布局后定位。
        canvas.optionsChanged.connect(
            lambda _: QTimer.singleShot(0, panel, lambda: panel.set_position_near(region)))
        panel.set_position_near(region)
        panel.show()
        qapp.processEvents()
        for manual in (False, True):
            if manual:
                panel.move(w - panel.width(), h // 3)
                panel.keep_position()
            origin = panel._button_row.mapToGlobal(QPoint())
            for tool in tools:
                panel.set_tool(tool)
                qapp.processEvents()
                assert panel.selected_tool() == tool and panel._options.isVisible()
                assert geo.contains(panel.geometry())
                assert panel._button_row.mapToGlobal(QPoint()) == origin


@settings(max_examples=20)
@given(kind=st.sampled_from(["serial", "text", "empty"]), target_new=st.booleans(),
       start=st.integers(1, 15))
@example(kind="serial", target_new=True, start=1)
@example(kind="empty", target_new=False, start=1)
@example(kind="text", target_new=False, start=1)
def test_delete_during_edit(qapp, kind, target_new, start):
    with canvas_for(striped(280, 150)) as canvas:
        canvas.styles["serial"].serial_start = start
        canvas.resize(280, 150)
        canvas.show()
        scene, stack = canvas.scene(), canvas._undo
        mask = draw(canvas, "mosaic", 0)
        canvas.set_tool_by_id("serial" if kind == "serial" else "text")
        point = canvas.mapFromScene(180, 75)
        QTest.mousePress(canvas.viewport(), Qt.LeftButton, pos=point)
        pending = canvas._tool._item
        if kind != "serial":
            QTest.mouseRelease(canvas.viewport(), Qt.LeftButton, pos=point)
            if kind == "text":
                pending.setPlainText("校对")
        assert marks(scene) == [mask, pending] and stack.index() == 1
        target = pending if target_new else mask
        canvas._delete_marks([target])
        if kind == "serial":
            QTest.mouseRelease(canvas.viewport(), Qt.LeftButton, pos=point)

        states = [[], [mask]]
        if kind != "empty":
            states.append([mask, pending])
        if target in states[-1]:
            states.append([mark for mark in states[-1] if mark != target])
        assert stack.count() == len(states) - 1
        canvas.set_tool_by_id("pencil")
        for i in [*reversed(range(len(states))), *range(1, len(states))]:
            stack.setIndex(i)
            assert marks(scene) == states[i]
            if kind == "serial":
                assert scene.property("serial_next") == (None if i < 2 else start + (pending in states[i]))
                if pending in states[i]:
                    assert pending.index == start
            if i == 1:
                assert not mask.isSelected()


@settings(max_examples=20)
@given(left=st.integers(86, 94), delta=st.integers(1, 50), curve=st.booleans())
@example(left=88, delta=12, curve=True)
@example(left=92, delta=12, curve=False)
def test_nearby_curve_and_mask_handles(qapp, left, delta, curve):
    with canvas_for(striped(320, 210)) as canvas:
        canvas.resize(320, 210)
        canvas.show()
        canvas.styles["arrow"].arrow_type = "curve"
        canvas.set_tool_by_id("mosaic")
        canvas._tool.on_press(canvas.scene(), QPointF(left, 95), canvas._undo)
        canvas._tool.on_release(QPointF(286, 190), canvas._undo)
        mask, = marks(canvas.scene())
        canvas.set_tool_by_id("arrow")
        canvas._tool.on_press(canvas.scene(), QPointF(30, 35), canvas._undo)
        canvas._tool.on_release(QPointF(161, 89), canvas._undo)
        _, arrow = marks(canvas.scene())
        canvas.set_tool_by_id("pencil")
        mask.setSelected(True)
        arrow.setSelected(True)
        before = snapshot(canvas.scene())
        box, control = mask.sceneBoundingRect(), arrow.control_point
        point = canvas.mapFromScene(control if curve else box.topLeft())
        end = point + QPoint(delta, 0)
        QTest.mousePress(canvas.viewport(), Qt.LeftButton, pos=point)
        QTest.mouseMove(canvas.viewport(), end)
        QTest.mouseRelease(canvas.viewport(), Qt.LeftButton, pos=end)
        assert arrow.control_point == (control + QPointF(delta, 0) if curve else control)
        assert mask.sceneBoundingRect() == (box if curve else box.adjusted(delta, 0, 0, 0))
        after = snapshot(canvas.scene())
        canvas.undo()
        assert snapshot(canvas.scene()) == before
        canvas.redo()
        assert snapshot(canvas.scene()) == after
