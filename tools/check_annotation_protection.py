"""用独立的整图滤镜核对矩形打码、保存文件和离屏剪贴板。"""

from itertools import product
from math import floor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from check_annotation_end import drag, flush, mouse
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
from styles import apply_theme


def filtered(raw, mode):
    # 独立按整图算强度 10，不经过产品的裁剪、分块和变换。
    if mode == "pixel":
        y, x = np.ogrid[:raw.shape[0], :raw.shape[1]]
        return raw[np.minimum(y // 10 * 10 + 4, raw.shape[0] - 1), np.minimum(x // 10 * 10 + 4, raw.shape[1] - 1)]
    padded = np.pad(raw.astype(np.int32), ((10, 10), (10, 10), (0, 0)), mode="edge")
    horizontal = sum(padded[:, i:i + raw.shape[1]] for i in range(21))
    return (sum(horizontal[i:i + raw.shape[0]] for i in range(21)) // 441).astype(np.uint8)


def pixels(image):
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    return np.frombuffer(rgba.constBits(), np.uint8).reshape(rgba.height(), rgba.width(), 4).copy()


def start_flow(app, raw, ratio, mode):
    image = QImage(raw.data, raw.shape[1], raw.shape[0], QImage.Format_RGBA8888)
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(ratio)
    region = QRect(80, 90, 480, 300)
    frame = ScreenFrame(app.primaryScreen(), region, pm, region.topLeft())
    flow = ScreenshotFlow(app)
    with patch("capture.flow.capture_virtual_desktop", return_value=DesktopCapture([frame])):
        flow.start()
    flow._win._set_selection(region)
    flow._select_tool("mosaic")
    canvas = flow._ann._canvas
    canvas.update_style("mosaic_shape", "rect")
    canvas.update_style("mosaic_mode", mode)
    canvas.update_style("mosaic_strength", 10)
    flush(app)
    assert np.array_equal(pixels(canvas.scene_background().toImage()), raw)
    return flow


def save_png(app, canvas):
    app.clipboard().setText("before save")
    with TemporaryDirectory() as folder:
        path = Path(folder) / "masked.png"
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(str(path), "PNG (*.png)")) as choose:
            QTest.keyClick(canvas, Qt.Key_S, Qt.ControlModifier)
            choose.assert_called_once()
        saved = pixels(QImage(str(path)))
    assert app.clipboard().text() == "before save"
    assert canvas._undo.isClean() and not canvas._drawing
    return saved


def check_outputs(app, flow, expected, region=np.s_[:]):
    canvas = flow._ann._canvas
    saved = save_png(app, canvas)
    QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
    copied = pixels(app.clipboard().image())
    assert flow._ann is None
    errors = [int((result[region] != expected[region]).any(axis=2).sum()) for result in (saved, copied)]
    assert errors == [0, 0], errors
    assert np.array_equal(saved, copied)
    flush(app)


def window_pixels(window, ratio, *, grab=False):
    # 子控件 grab 会在新原点重画，取用户最后实际看到的顶层绘制缓冲。
    view = window._canvas.viewport()
    x, y = (int(n * ratio + 0.5) for n in view.mapTo(window, QPoint()).toTuple())
    right, bottom = (int(n * ratio + 0.5) for n in view.mapTo(window, QPoint(view.width(), view.height())).toTuple())
    image = window.grab().toImage() if grab else window.backingStore().paintDevice()
    return pixels(image.copy(x, y, right - x, bottom - y))


def masked(raw, effect, ratio, *boxes):
    result = raw.copy()
    for box in boxes:
        x, y, right, bottom = (int(n * ratio + 0.5) for n in box)
        result[y:bottom, x:right] = effect[y:bottom, x:right]
    return result


def check_drag_boundary(app, ratio, mode, raw, effect):
    # 已画出的中段仍在最终框内。最后一次输入和绘制分开，不能用旧画面决定松手点。
    for action in ("release", "move", "save", "undo", "far", "back"):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view, stack = canvas.viewport(), canvas._undo
        mouse(view, QEvent.MouseButtonPress, QPoint(60, 60), Qt.LeftButton)
        mouse(view, QEvent.MouseMove, QPoint(476, 62), Qt.LeftButton)
        QTest.qWait(40)
        last = window_pixels(flow._ann, ratio)
        core = np.s_[int(60 * ratio):int(61 * ratio), int(80 * ratio):int(456 * ratio)]
        assert np.array_equal(last[core], effect[core]) and np.any(last[core] != raw[core])
        end = QPoint(492 if action == "far" else 481, 62)
        if action in ("move", "save", "undo", "back"):
            mouse(view, QEvent.MouseMove, end, Qt.LeftButton)
        if action == "back":
            end = QPoint(460, 62)
        if action == "undo":
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
            assert (stack.index(), stack.count()) == (0, 1)
            mouse(view, QEvent.MouseButtonRelease, QPoint(100, 100), Qt.NoButton)
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        elif action != "save":
            mouse(view, QEvent.MouseButtonRelease, end, Qt.NoButton)
        expected = masked(raw, effect, ratio, (60, 60, 460 if action == "back" else 480, 62))
        check_outputs(app, flow, expected)
    print("PASS last paint, boundary release, interrupted and reversed drag", ratio, mode)


def check_window_mask(app, ratio, mode, raw, effect):
    def compare(expected, stage, selected=False):
        QTest.qWait(35)
        frame = window_pixels(window, ratio)
        grab = window_pixels(window, ratio, grab=True)
        assert np.array_equal(frame, grab), (stage, "backing store")
        difference = (frame != expected).any(2)
        if selected:
            # 虚线与四个控制柄会盖住边界。只排除这些装饰，仍查框内和框外。
            x, y, right, bottom = (int(n * ratio + 0.5) for n in box)
            pad = int(6 * ratio)
            for row, col in product((y, bottom), (x, right)):
                difference[row - pad:row + pad, col - pad:col + pad] = False
                difference[row - 2:row + 2, x:right] = False
                difference[y:bottom, col - 2:col + 2] = False
        assert not difference.any(), (ratio, mode, stage, difference.sum())

    for offset in range(4):
        flow = start_flow(app, raw, ratio, mode)
        window = flow._ann
        canvas = window._canvas
        view = canvas.viewport()
        compare(raw, "background")
        box = (60 + offset, 61 + offset, 400 + offset, 81 + offset)
        expected = masked(raw, effect, ratio, box)
        mouse(view, QEvent.MouseButtonPress, QPoint(*box[:2]), Qt.LeftButton)
        mouse(view, QEvent.MouseMove, QPoint(*box[2:]), Qt.LeftButton)
        compare(expected, ("preview", box))
        mouse(view, QEvent.MouseButtonRelease, QPoint(*box[2:]), Qt.NoButton)
        assert canvas.selection_count == 1
        compare(expected, "selected", True)
        if offset:
            drag(view, QPoint(160, 71), QPoint(165, 74))
            box = (65 + offset, 64 + offset, 405 + offset, 84 + offset)
            assert canvas._undo.undoText() == "移动标注"
            compare(masked(raw, effect, ratio, box), "moved", True)
            drag(view, QPoint(*box[2:]), QPoint(471, 289))
            assert canvas._undo.undoText() == "缩放标注"
            box = (*box[:2], 471, 289)
            expected = masked(raw, effect, ratio, box)
            compare(expected, "expanded", True)
        QTest.keyClick(canvas, Qt.Key_2, Qt.ShiftModifier)
        assert not canvas.selection_count
        compare(expected, ("deselected", box))
        check_outputs(app, flow, expected)
    flow = start_flow(app, raw, ratio, mode)
    window = flow._ann
    canvas = window._canvas
    boxes = ((0, 0, 61, 62), (401, 0, 480, 63), (0, 241, 62, 300), (402, 242, 480, 300))
    for start, end in (((61, 62), (-1, -1)), ((401, 63), (481, -1)),
                       ((62, 241), (-1, 301)), ((402, 242), (481, 301))):
        drag(canvas.viewport(), QPoint(*start), QPoint(*end))
    QTest.keyClick(canvas, Qt.Key_2, Qt.ShiftModifier)
    assert canvas._undo.count() == 4 and not canvas.selection_count
    expected = masked(raw, effect, ratio, *boxes)
    compare(expected, "corners")
    check_outputs(app, flow, expected)
    print("PASS window backing store and grab, move, resize, deselect and delivery", ratio, mode)


def check_scrolled_mask(app, ratio, mode):
    # 合成长图保留真实滚动条和窗口外框。滚动后按源图原点求当前可见的物理行。
    height = (app.primaryScreen().size().height() // 4 + 75) * 4
    raw = np.random.default_rng(77).integers(0, 256, (int(height * ratio), int(316 * ratio), 4), np.uint8)
    raw[:, :, 3] = 255
    image = QImage(raw.data, raw.shape[1], raw.shape[0], QImage.Format_RGBA8888)
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(ratio)
    flow = ScreenshotFlow(app)
    flow._longshot = SimpleNamespace(region=QRect(30, 30, 316, 200))
    flow._on_longshot_result(pm)
    flow._longshot = None
    window = flow._ann
    canvas = window._canvas
    view = canvas.viewport()
    window.select_tool("mosaic")
    canvas.update_style("mosaic_shape", "rect")
    canvas.update_style("mosaic_mode", mode)
    canvas.update_style("mosaic_strength", 10)
    flush(app)
    canvas.verticalScrollBar().setValue(147)
    drag(view, QPoint(61, 54), QPoint(302, 135))
    QTest.keyClick(canvas, Qt.Key_2, Qt.ShiftModifier)
    assert not canvas.selection_count
    expected = masked(raw, filtered(raw, mode), ratio, (61, 201, 302, 282))
    for scroll in (147, 148, 149, 150):
        canvas.verticalScrollBar().setValue(scroll)
        QTest.qWait(35)
        assert canvas.verticalScrollBar().value() == scroll
        y = view.mapTo(window, QPoint()).y()
        top = int(y * ratio + 0.5) - floor((y - scroll) * ratio + 0.5)
        frame = window_pixels(window, ratio)
        assert np.array_equal(frame, expected[top:top + len(frame)]), (ratio, mode, scroll, top)
        assert np.array_equal(frame, window_pixels(window, ratio, grab=True))
    check_outputs(app, flow, expected)
    print("PASS scrolled backing store, grab and whole image delivery", ratio, mode)


def check_thin_masks(app, ratio, mode, raw, effect):
    for span, vertical, reverse, outside in product((3, 4, 2, 1, 0), (False, True), (False, True), (False, True)):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view, stack = canvas.viewport(), canvas._undo
        limit = 300 if vertical else 480
        first, last = (limit - 60, 60) if reverse else (60, limit - 60)
        if outside:
            last = -12 if reverse else limit + 12
        start, end = QPoint(first, 60), QPoint(last, 60 + span)
        if vertical:
            start, end = start.transposed(), end.transposed()
        mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, end, Qt.LeftButton)
        # 只有零跨度退化为末端点按。其余长条直接检查原图内的全部像素。
        empty = outside and span == 0
        expected = raw.copy()
        if not empty:
            a, b = (end - QPoint(10, 10), end + QPoint(10, 10)) if span == 0 else (start, end)
            x1, x2 = sorted((max(0, a.x()), max(0, b.x())))
            y1, y2 = sorted((max(0, a.y()), max(0, b.y())))
            x1, y1, x2, y2 = (int(n * ratio + 0.5) for n in (x1, y1, x2, y2))
            expected[y1:y2, x1:x2] = effect[y1:y2, x1:x2]
            assert np.any(expected != raw)
        case = ratio, mode, start, end
        assert np.array_equal(pixels(view.grab().toImage()), expected), case
        assert stack.count() == 0 and canvas._drawing
        if reverse:
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
            assert stack.index() == 0 and stack.count() == int(not empty), case
            mouse(view, QEvent.MouseButtonRelease, QPoint(100, 100), Qt.NoButton)
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), raw)
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        elif vertical:
            QTest.keyClick(canvas, Qt.Key_2, Qt.ShiftModifier)
            assert not canvas._drawing
            mouse(view, QEvent.MouseButtonRelease, QPoint(100, 100), Qt.NoButton)
        elif outside:
            mouse(view, QEvent.MouseButtonRelease, end, Qt.NoButton)
        if not canvas._drawing:
            assert stack.count() == stack.index() == int(not empty), case
            assert stack.isClean() == empty
        check_outputs(app, flow, expected)
    print("PASS thin mask preview, history and delivery", ratio, mode)


def check_side_clip(app, ratio, mode, raw, effect):
    for vertical in (False, True):
        flow = start_flow(app, raw, ratio, mode)
        view = flow._ann._canvas.viewport()
        start, end = QPoint(60, 1), QPoint(249, -1)
        if vertical:
            start, end = start.transposed(), end.transposed()
        mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, end, Qt.LeftButton)
        first, last, width = (int(n * ratio + 0.5) for n in (60, 249, 1))
        area = np.s_[first:last, :width] if vertical else np.s_[:width, first:last]
        expected = raw.copy()
        expected[area] = effect[area]
        assert np.array_equal(pixels(view.grab().toImage()), expected)
        check_outputs(app, flow, expected)
    print("PASS long masks clipped along the side", ratio, mode)


def check_brush_tail(app, ratio, mode, raw, effect):
    for release in (320, 510, 70):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        canvas.update_style("mosaic_shape", "brush")
        canvas.update_style("mosaic_size", 8)
        view = canvas.viewport()
        mouse(view, QEvent.MouseButtonPress, QPoint(70, 140), Qt.LeftButton)
        if release != 70:
            mouse(view, QEvent.MouseMove, QPoint(306, 140), Qt.LeftButton)
        mouse(view, QEvent.MouseButtonRelease, QPoint(release, 140), Qt.NoButton)
        x1, y1, x2, y2 = (int(n * ratio + 0.5) for n in (69, 139, max(71, release), 141))
        assert canvas._undo.count() == 1
        check_outputs(app, flow, effect, np.s_[y1:y2, x1:x2])
    print("PASS brush tail, outside release and dot", ratio, mode)


def check_expand(app, ratio, mode, raw, effect):
    def reference(a, b):
        x1, y1 = (int(n * ratio + 0.5) for n in a.toTuple())
        x2, y2 = (int(n * ratio + 0.5) for n in b.toTuple())
        result = raw.copy()
        result[y1:y2, x1:x2] = effect[y1:y2, x1:x2]
        return result

    right, step = (154, 3) if ratio == 1.25 else (137, 4)
    for start, end, delta in (
        (QPoint(117, 48), QPoint(right, 160), QPoint(-step, 0)),
        (QPoint(48, 117), QPoint(160, right), QPoint(0, -step)),
        (QPoint(12, 12), QPoint(266, 239), QPoint(-12, -12)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(40, -48)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(40, 64)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(-117, 64)),
    ):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view = canvas.viewport()
        corner = QPoint(end.x() if delta.x() > 0 else start.x(), end.y() if delta.y() > 0 else start.y())
        a = start + QPoint(min(delta.x(), 0), min(delta.y(), 0))
        b = end + QPoint(max(delta.x(), 0), max(delta.y(), 0))
        before, after = reference(start, end), reference(a, b)
        drag(view, a, b)
        assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), after)
        canvas.undo()
        drag(view, start, end)
        for _ in range(2):
            drag(view, corner, corner + delta)
            assert canvas._undo.undoText() == "缩放标注"
            canvas.undo()
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), before)
            canvas.redo()
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), after)
            canvas.undo()
        canvas.redo()
        check_outputs(app, flow, after)
    print("PASS expanded masks, fixed edges, corners, tiles, history and exports", ratio, mode)


def check_nearby_handles(app, ratio, mode, raw, effect):
    for left in (88, 92):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view = canvas.viewport()
        drag(view, QPoint(left, 95), QPoint(286, 190))
        mask, = canvas._selected_marks()
        box = mask.sceneBoundingRect()
        flow._ann.select_tool("arrow")
        canvas.update_style("arrow_type", "curve")
        drag(view, QPoint(30, 35), QPoint(161, 89))
        arrow, = canvas._selected_marks()
        control = arrow.control_point
        flow._ann.select_tool("pencil")
        for p in (QPoint(207, 160), QPoint(30, 35)):
            QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, p)
        assert set(canvas._selected_marks()) == {arrow, mask}
        # 两柄重合的命中区内分别落在两侧。等距时，画面上层命中的箭头胜出。
        for x in (left - 6, left - 7, left - 8, (82 + left) // 2, left - 1, left):
            point = QPoint(x, 95)
            curve = x <= (82 + left) // 2
            mouse(view, QEvent.MouseMove, point, Qt.NoButton)
            assert view.cursor().shape() == (Qt.SizeAllCursor if curve else Qt.SizeFDiagCursor)
            drag(view, point, point + QPoint(12, 0))
            assert arrow.control_point == control + QPoint(12 if curve else 0, 0)
            assert mask.sceneBoundingRect() == (box if curve else box.adjusted(12, 0, 0, 0))
            canvas.undo()
            assert arrow.control_point == control and mask.sceneBoundingRect() == box
        point = QPoint(left - 7, 95)
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert canvas._selected_marks() == [mask]
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(30, 35))
        QTest.mousePress(view, Qt.LeftButton, Qt.AltModifier, point)
        QTest.mouseMove(view, point + QPoint(16, 0))
        QTest.mouseRelease(view, Qt.LeftButton, Qt.AltModifier, point + QPoint(16, 0))
        assert canvas._undo.undoText() == "添加标注" and mask.sceneBoundingRect() == box
        canvas.undo()
        for p in (QPoint(207, 160), QPoint(30, 35)):
            QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, p)
        drag(view, point, point + QPoint(53, 0))
        canvas.undo()
        canvas.redo()
        assert canvas._undo.undoText() == "调整箭头曲线" and mask.sceneBoundingRect() == box
        x1, y1, x2, y2 = (int(n * ratio + 0.5) for n in (left, 106, 286, 190))
        check_outputs(app, flow, effect, np.s_[y1:y2, x1:x2])
    print("PASS nearest mixed handles and protected pixels", ratio, mode)


def check_endpoints(app, ratio, mode, raw):
    flow = start_flow(app, raw, ratio, mode)
    canvas = flow._ann._canvas
    view = canvas.viewport()
    drag(view, QPoint(92, 95), QPoint(286, 190))
    mask, = canvas._selected_marks()
    box = mask.sceneBoundingRect()
    for tool, offset in (("line", 0), ("arrow", 6)):
        flow._ann.select_tool(tool)
        if tool == "arrow":
            canvas.update_style("arrow_type", "line")
        tip = QPoint(92 - offset, 95)
        QTest.mousePress(view, Qt.LeftButton, Qt.AltModifier, tip)
        QTest.mouseRelease(view, Qt.LeftButton, Qt.AltModifier, QPoint(220, 36))
        line, = canvas._selected_marks()
        assert line.tool_id == tool
        flow._ann.select_tool("highlight")
        for point in (QPoint(207, 160), QPoint(220, 36)):
            QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert set(canvas._selected_marks()) == {mask, line}
        mouse(view, QEvent.MouseMove, tip, Qt.NoButton)
        assert view.cursor().shape() == Qt.SizeBDiagCursor
        QTest.mousePress(view, Qt.LeftButton, Qt.ControlModifier, tip)
        QTest.mouseRelease(view, Qt.LeftButton, Qt.ControlModifier, tip + QPoint(20, 0))
        assert line._p1 == tip + QPoint(20, 0) and mask.sceneBoundingRect() == box
        canvas.undo()
        assert line._p1 == tip
        canvas.undo()
    flow.cancel()
    flush(app)


def check_held_strokes(app, ratio, mode, raw, effect):
    # 先造有重做分支的历史，新手势尚未释放就执行命令，最后一次释放故意落在别处。
    for tool, action in product(("pencil", "highlight", "brush", "rect", "mosaic", "eraser", "polyline"),
                                ("undo", "redo", "cancel")):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view, stack = canvas.viewport(), canvas._undo
        drag(view, QPoint(32, 54), QPoint(286, 190))
        mask, = canvas._selected_marks()
        stack.setClean()
        drag(view, QPoint(320, 64), QPoint(380, 120))
        canvas.undo()
        pending = stack.command(1)
        if tool == "brush":
            canvas.update_style("mosaic_shape", "brush")
        elif tool != "mosaic":
            flow._ann.select_tool(tool)
        start = QPoint(50, 230)
        end = {"rect": start + QPoint(2, 1), "mosaic": QPoint(50, 312),
               "highlight": start}.get(tool, QPoint(180, 240))
        valid = tool in ("pencil", "brush")
        mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, end, Qt.LeftButton)
        if tool == "polyline":
            mouse(view, QEvent.MouseButtonRelease, end, Qt.NoButton)
        if action == "cancel":
            with patch("annotate.window._confirm_exit", return_value=False) as confirm:
                if not valid:
                    # 让上笔也未保存，取消退出后还能检查无效落笔没有覆盖重做。
                    stack.resetClean()
                QTest.keyClick(canvas, Qt.Key_Escape)
                confirm.assert_called_once()
        elif action == "redo" and mode == "pixel":
            QTest.keyClick(canvas, Qt.Key_Y, Qt.ControlModifier)
        else:
            mods = Qt.ControlModifier | Qt.ShiftModifier if action == "redo" else Qt.ControlModifier
            QTest.keyClick(canvas, Qt.Key_Z, mods)
        count = 2 if valid and action != "undo" else 1
        for released in (False, True):
            if released:
                mouse(view, QEvent.MouseButtonRelease, QPoint(250, 270), Qt.NoButton)
            assert mask.scene() is canvas.scene() and not canvas._drawing, (tool, action)
            assert (stack.index(), stack.count()) == (count, 2), (tool, action)
            assert len([i for i in canvas.scene().items() if hasattr(i, "style_keys")]) == count
            if not valid:
                assert stack.command(1) is pending and stack.canRedo()
        if count == 2:
            canvas.undo()
        if valid or action != "cancel":
            assert stack.isClean()
        canvas.redo()
        assert stack.index() == 2 and mask.scene() is canvas.scene()
        x1, y1, x2, y2 = (int(n * ratio + 0.5) for n in (32, 54, 286, 190))
        check_outputs(app, flow, effect, np.s_[y1:y2, x1:x2])
    print("PASS held gestures, invalid strokes, undo, redo and cancel", ratio, mode)


def check_menu_release(app, ratio, mode, raw, effect):
    class MouseTrace(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                releases.append(watched)
            if watched is view and event.type() == QEvent.MouseMove and not event.buttons():
                hovering.append(event.pos())
            return False

    for tool, held in product(("mosaic", "serial", "pencil"), (False, True)):
        flow = start_flow(app, raw, ratio, mode)
        window = flow._ann
        canvas = window._canvas
        view, stack = canvas.viewport(), canvas._undo
        handle = window.windowHandle()

        def point(x, y):
            return view.mapTo(window, QPoint(x, y))

        def marks():
            return [m for m in canvas.scene().items(Qt.AscendingOrder) if hasattr(m, "style_keys")]

        drag(view, QPoint(54, 54), QPoint(160, 150))
        first, = marks()
        saved = masked(raw, effect, ratio, (54, 54, 160, 150))
        assert np.array_equal(save_png(app, canvas), saved)
        window.select_tool(tool)
        releases, hovering, menus = [], [], []
        trace = MouseTrace()
        view.installEventFilter(trace)

        def cancel():
            menu = app.activePopupWidget()
            menus.append(menu)
            menu.installEventFilter(trace)
            if not held:
                # 由 Qt 决定左键松手的收件方，不能把事件直接送回画布。
                pos = handle.mapFromGlobal(menu.mapToGlobal(QPoint(1, 1)))
                QTest.mouseRelease(handle, Qt.LeftButton, pos=pos)
            QTest.keyClick(menu, Qt.Key_Escape)

        QTest.mousePress(handle, Qt.LeftButton, pos=point(305, 180))
        second = marks()[-1]
        QTest.mouseMove(handle, point(90, 80))
        QTimer.singleShot(20, cancel)
        QTest.mousePress(handle, Qt.RightButton, pos=point(90, 80))
        QTest.mouseRelease(handle, Qt.RightButton, pos=point(90, 80))
        assert len(menus) == 1 and isinstance(menus[0], QMenu)
        assert marks() == [first, second] and first not in canvas._selected_marks()
        if held:
            assert not releases and stack.isClean() and canvas._drawing
            QTest.mouseMove(handle, point(100, 85))
            QTest.mouseRelease(handle, Qt.LeftButton, pos=point(100, 85))
            assert releases == [view]
        else:
            assert releases == menus
        assert (stack.index(), stack.count(), stack.isClean()) == (2, 2, False) and not canvas._drawing
        hovering.clear()
        QTest.mouseMove(handle, point(350, 235))
        assert hovering == [QPoint(350, 235)]
        if tool == "mosaic":
            a = (100, 85) if held else (90, 80)
            expected = masked(saved, effect, ratio, (*a, 305, 180))
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), expected)
        QTest.mousePress(handle, Qt.LeftButton, pos=point(350, 235))
        QTest.mouseMove(handle, point(398, 262))
        QTest.mouseRelease(handle, Qt.LeftButton, pos=point(398, 262))
        view.removeEventFilter(trace)
        order = [first, second, marks()[-1]]
        images = {0: raw, 1: saved}
        if tool == "mosaic":
            images.update({2: expected, 3: masked(expected, effect, ratio, (350, 235, 398, 262))})
        for index in (3, 2, 1, 0, 1, 2, 3):
            if stack.index() != index:
                mods = Qt.ControlModifier if index < stack.index() else Qt.ControlModifier | Qt.ShiftModifier
                QTest.keyClick(canvas, Qt.Key_Z, mods)
            assert (stack.index(), stack.count(), stack.isClean()) == (index, 3, index == 1)
            assert marks() == order[:index]
            image = pixels(canvas.render_to_pixmap().toImage())
            assert np.array_equal(image, images.setdefault(index, image))
        check_outputs(app, flow, images[3])
    print("PASS popup release, held cancel, hover, next stroke and replay", ratio, mode)


def check_pending_deletion(app, ratio, mode, raw, effect):
    for tool, target in (("text", "old"), ("text", "cancel"), ("empty", "old"),
                         ("serial", "old"), ("serial", "new"), ("serial", "cancel")):
        flow = start_flow(app, raw, ratio, mode)
        window = flow._ann
        canvas = window._canvas
        view, stack = canvas.viewport(), canvas._undo

        def marks():
            return [item for item in canvas.scene().items(Qt.AscendingOrder) if hasattr(item, "style_keys")]

        drag(view, QPoint(54, 54), QPoint(160, 150))
        mask, = marks()
        stack.setClean()
        window.select_tool("serial" if tool == "serial" else "text")
        origin = QPoint(305, 180)
        point = origin if target == "new" else QPoint(90, 80)
        if tool == "serial":
            QTest.mousePress(view, Qt.LeftButton, pos=origin)
            QTest.mouseMove(view, point)
        else:
            QTest.mouseClick(view, Qt.LeftButton, pos=origin)
            if tool == "text":
                app.clipboard().setText("Test")
                QTest.keyClick(canvas, Qt.Key_V, Qt.ControlModifier)
        first, pending = marks()
        assert first is mask and stack.index() == 1 and stack.isClean()
        labels = []

        def choose():
            menu = app.activePopupWidget()
            action = menu.actions()[0]
            labels.append(action.text())
            if target == "cancel":
                QTest.keyClick(menu, Qt.Key_Escape)
            else:
                QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

        QTimer.singleShot(0, choose)
        QTest.mouseClick(view, Qt.RightButton, pos=point)
        assert labels == ["删除此标注"]
        if target == "cancel":
            assert stack.isClean() and marks() == [mask, pending]
        else:
            assert stack.undoText() == "删除标注" and stack.index() == (2 if tool == "empty" else 3)
        if tool == "serial":
            QTest.mouseRelease(view, Qt.LeftButton, pos=point)
        QTest.mouseClick(window._toolbar._buttons["mosaic"], Qt.LeftButton)
        states = [[], [mask]]
        if tool != "empty":
            states.append([mask, pending])
        if target != "cancel":
            states.append([item for item in states[-1] if item is not (pending if target == "new" else mask)])
        count = len(states) - 1
        images = {}
        x1, y1, x2, y2 = (int(n * ratio + 0.5) for n in (54, 54, 160, 150))
        area = np.s_[y1:y2, x1:x2]
        for _ in range(2):
            for index in (*range(count, -1, -1), *range(1, count + 1)):
                if index != stack.index():
                    modifiers = Qt.ControlModifier if index < stack.index() else Qt.ControlModifier | Qt.ShiftModifier
                    QTest.keyClick(canvas, Qt.Key_Z, modifiers)
                assert (stack.index(), stack.count(), stack.isClean()) == (index, count, index == 1)
                assert marks() == states[index], (tool, target, index)
                image = pixels(canvas.render_to_pixmap().toImage())
                assert np.array_equal(image[area], (effect if mask in states[index] else raw)[area])
                if index == 0:
                    assert np.array_equal(image, raw)
                assert np.array_equal(image, images.setdefault(index, image))
        check_outputs(app, flow, images[count])
    print("PASS menu deletion during text and serial, layer order and replay", ratio, mode)


def main():
    app = QApplication([])
    assert app.platformName() == "offscreen"
    try:
        for ratio, mode in product(sorted({1.25, 1.5, app.primaryScreen().devicePixelRatio()}), ("blur", "pixel")):
            with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
                (Path(folder) / "settings.ini").touch()
                apply_theme(app, "dark" if mode == "blur" else "light")
                shape = (int(300 * ratio), int(480 * ratio), 4)
                raw = np.random.default_rng(103).integers(0, 256, shape, np.uint8)
                raw[:, :, 3] = 255
                effect = filtered(raw, mode)
                if ratio == app.primaryScreen().devicePixelRatio():
                    check_menu_release(app, ratio, mode, raw, effect)
                    check_pending_deletion(app, ratio, mode, raw, effect)
                    check_drag_boundary(app, ratio, mode, raw, effect)
                    check_window_mask(app, ratio, mode, raw, effect)
                    check_scrolled_mask(app, ratio, mode)
                    check_thin_masks(app, ratio, mode, raw, effect)
                    check_side_clip(app, ratio, mode, raw, effect)
                    check_brush_tail(app, ratio, mode, raw, effect)
                check_held_strokes(app, ratio, mode, raw, effect)
                check_endpoints(app, ratio, mode, raw)
                check_nearby_handles(app, ratio, mode, raw, effect)
                check_expand(app, ratio, mode, raw, effect)
    finally:
        app.aboutToQuit.emit()


if __name__ == "__main__":
    main()
