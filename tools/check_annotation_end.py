"""离屏验收：标注被“结束”或“打断”时不丢东西、不出错。

- Esc、托盘退出、改做长截图共用一条确认规则：有未保存的标注或改过的识别文字先确认，取消就留下。
- 贴图上标注不显示长截图按钮（没有对应的屏幕区域可滚动）。
- 按住鼠标画到一半切工具：这一笔照常提交，新工具不会收到没按下过的拖动。
- 截图会话阶段（Phase）在框选、标注、长截图之间切换正确，长截图启动失败不会卡住后续截图。

用法：python -X utf8 tools/check_annotation_end.py。只用合成图和临时配置。
"""

import os
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication, QSpinBox, QToolButton
from PySide6.QtTest import QTest
from styles import tokens as T


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def sample():
    pixmap = QPixmap(400, 240)
    pixmap.fill(QColor(T.PAPER_BACKGROUND))
    return pixmap


def open_window(app, **options):
    from annotate import AnnotationWindow
    window = AnnotationWindow(sample(), QPoint(100, 100), "light", **options)
    window.show()
    flush(app)
    return window


def mouse(widget, kind, pos, buttons):
    button = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
    point = QPointF(pos)
    event = QMouseEvent(kind, point, QPointF(widget.mapToGlobal(pos)), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(widget, event)


def draw_rect(app, window, start=QPoint(20, 20), end=QPoint(120, 90)):
    viewport = window._canvas.viewport()
    window.select_tool("rect")
    mouse(viewport, QEvent.MouseButtonPress, start, Qt.LeftButton)
    mouse(viewport, QEvent.MouseMove, end, Qt.LeftButton)
    mouse(viewport, QEvent.MouseButtonRelease, end, Qt.NoButton)
    flush(app)


def check_save_continue(app, directory):
    window = open_window(app)
    draw_rect(app, window)
    path = str(directory / "shot.png")
    app.clipboard().setText("保留")
    with patch("export.image.QFileDialog.getSaveFileName", return_value=(path, "PNG (*.png)")):
        window._toolbar._buttons["save"].click()
    flush(app)
    assert window.isVisible() and window._canvas._undo.isClean()
    saved = QImage(path).convertToFormat(QImage.Format_ARGB32)
    assert saved == window._render().toImage().convertToFormat(QImage.Format_ARGB32)
    assert app.clipboard().text() == "保留"
    draw_rect(app, window, QPoint(165, 130), QPoint(250, 190))
    assert not window._canvas._undo.isClean() and window._canvas._undo.count() == 2
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        window.trigger_action("escape")
        assert confirm.called and window.isVisible()
    window.close()
    flush(app)


def check_longshot_confirm(app):
    # 没有标注：直接改做长截图，不打断。
    window = open_window(app)
    requested = []
    window.longshotRequested.connect(requested.append)
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        window.trigger_action("longshot")
        assert requested and not confirm.called, "没有标注时不该确认"
    window.close()
    flush(app)

    # 画过标注：先确认，取消就留在截图里，标注还在。
    window = open_window(app)
    requested = []
    window.longshotRequested.connect(requested.append)
    draw_rect(app, window)
    assert not window._canvas._undo.isClean()
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        window.trigger_action("longshot")
        assert confirm.called, "有标注时改做长截图必须先确认（原来直接丢掉标注）"
        assert "未保存的标注" in confirm.call_args.args[1]
        assert not requested and window.isVisible()
    with patch("annotate.window._confirm_exit", return_value=True):
        window.trigger_action("longshot")
        assert requested
    window.close()
    flush(app)


def check_escape_while_drawing(app):
    # 第一笔还没松开就按 Esc：这一笔算未保存的标注，要确认；取消后它留在撤销栈里。
    window = open_window(app)
    viewport = window._canvas.viewport()
    window.select_tool("rect")
    mouse(viewport, QEvent.MouseButtonPress, QPoint(20, 20), Qt.LeftButton)
    mouse(viewport, QEvent.MouseMove, QPoint(120, 90), Qt.LeftButton)
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        window.trigger_action("escape")
        assert confirm.called, "画第一笔时按 Esc 直接关掉了截图，没有确认"
    assert window.isVisible() and window._canvas._undo.count() == 1
    mouse(viewport, QEvent.MouseButtonRelease, QPoint(120, 90), Qt.NoButton)
    flush(app)
    assert window._canvas._undo.count() == 1, "松开鼠标不该再多一笔"
    window.close()
    flush(app)


def check_pin_annotation(app):
    import pin
    with patch("pin._auto_recognize"):
        window = pin.show_pin(sample())
    flush(app)
    pin._annotate(window)
    flush(app)
    annotation = window.annotation
    button = annotation._toolbar._buttons["longshot"]
    assert button.isHidden(), "贴图上标注时长截图按钮点了没反应，应当不显示"
    assert not annotation._toolbar._buttons["ocr"].isHidden()
    annotation.close()
    window._allow_close = True
    window.close()
    flush(app)


def check_exit_confirm(app):
    from annotate import confirm_discard_all
    clean = open_window(app)
    marked = open_window(app)
    draw_rect(app, marked)
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        assert not confirm_discard_all(), "托盘退出时有未保存标注要先确认，取消就不退出"
        assert confirm.call_count == 1 and marked.isVisible() and clean.isVisible()
    with patch("annotate.window._confirm_exit", return_value=True):
        assert confirm_discard_all()
    for window in (clean, marked):
        window.close()
    flush(app)
    assert confirm_discard_all(), "关掉的标注窗口不再参与确认"


def check_switch_while_drawing(app):
    errors = []
    previous = sys.excepthook
    sys.excepthook = lambda kind, value, trace: errors.append(value)
    try:
        window = open_window(app)
        canvas = window._canvas
        viewport = canvas.viewport()
        window.select_tool("rect")
        mouse(viewport, QEvent.MouseButtonPress, QPoint(20, 20), Qt.LeftButton)
        mouse(viewport, QEvent.MouseMove, QPoint(120, 90), Qt.LeftButton)
        # 按住鼠标时按 Shift+数字换工具。
        window.select_tool("ellipse")
        mouse(viewport, QEvent.MouseMove, QPoint(150, 120), Qt.LeftButton)
        mouse(viewport, QEvent.MouseButtonRelease, QPoint(150, 120), Qt.NoButton)
        flush(app)
        assert not errors, f"切工具后继续拖动出错：{errors!r}"
        marks = [item for item in canvas.scene().items() if item.flags() & item.GraphicsItemFlag.ItemIsSelectable]
        assert canvas._undo.count() == 1 and len(marks) == 1, \
            f"画到一半的矩形应提交为一条可撤销的标注（撤销栈 {canvas._undo.count()}，图元 {len(marks)}）"
        canvas.undo()
        marks = [item for item in canvas.scene().items() if item.flags() & item.GraphicsItemFlag.ItemIsSelectable]
        assert not marks, "撤销后不该残留半截图形"
        window.close()
        flush(app)
    finally:
        sys.excepthook = previous


def check_resize(app):
    for tool in ("rect", "ellipse", "line", "arrow", "pencil", "highlight", "mosaic", "brush"):
        window = open_window(app)
        canvas = window._canvas
        view = canvas.viewport()
        window.select_tool("mosaic" if tool == "brush" else tool)
        if tool in ("brush", "mosaic"):
            canvas.update_style("mosaic_shape", "brush" if tool == "brush" else "rect")
        a, b = QPoint(40, 40), QPoint(140, 100)
        mouse(view, QEvent.MouseButtonPress, a, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, b, Qt.LeftButton)
        mouse(view, QEvent.MouseButtonRelease, b, Qt.NoButton)
        if not canvas.selection_count:
            QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(90, 70))
        mark, = canvas._selected_marks()
        original = mark.sceneBoundingRect()
        before = canvas.render_to_pixmap().toImage()
        corner = original.bottomRight().toPoint() if tool in ("pencil", "highlight", "brush") else b
        mouse(view, QEvent.MouseButtonPress, corner, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, corner + QPoint(60, 30), Qt.LeftButton)
        if tool == "rect":
            window.select_tool("ellipse")
            mouse(view, QEvent.MouseMove, corner + QPoint(90, 50), Qt.LeftButton)
        mouse(view, QEvent.MouseButtonRelease, corner + QPoint(60, 30), Qt.NoButton)
        resized = mark.sceneBoundingRect()
        assert resized == original.adjusted(0, 0, 60, 30), (tool, original, resized)
        assert resized.topLeft() == original.topLeft() and canvas._undo.count() == 2, tool
        after = canvas.render_to_pixmap().toImage()
        if tool not in ("mosaic", "brush"):
            assert before != after, tool
        canvas.scene().clearSelection()
        assert canvas.render_to_pixmap().toImage() == after
        canvas.undo()
        assert mark.sceneBoundingRect() == original and canvas.render_to_pixmap().toImage() == before
        canvas.redo()
        assert mark.sceneBoundingRect() == resized and canvas.render_to_pixmap().toImage() == after
        canvas.clear_tool()
        start = QPoint(120, 40) if tool in ("rect", "ellipse") else QPoint(120, 85)
        mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton)
        mouse(view, QEvent.MouseMove, start + QPoint(10, 10), Qt.LeftButton)
        mouse(view, QEvent.MouseButtonRelease, start + QPoint(10, 10), Qt.NoButton)
        assert canvas._undo.count() == 3 and mark.pos() == QPointF(10, 10), tool
        canvas.undo()
        assert mark.pos().isNull()
        canvas.redo()
        assert mark.pos() == QPointF(10, 10)
        window.close()
        flush(app)


def drag(view, start, end, via=None):
    mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton)
    if via is not None:
        mouse(view, QEvent.MouseMove, via, Qt.LeftButton)
    mouse(view, QEvent.MouseMove, end, Qt.LeftButton)
    mouse(view, QEvent.MouseButtonRelease, end, Qt.NoButton)


def striped_canvas(app, tool):
    from annotate import AnnotationCanvas
    image = sample()
    with QPainter(image) as painter:
        for x in range(7, image.width(), 10):
            painter.fillRect(x, 0, 1, image.height(), T.GEMINI["light"]["text"])
    canvas = AnnotationCanvas(image)
    canvas.resize(image.size())
    canvas.show()
    canvas.set_tool_by_id("mosaic" if tool == "brush" else tool)
    if tool in ("mosaic", "brush"):
        canvas.update_style("mosaic_shape", "brush" if tool == "brush" else "rect")
    flush(app)
    return canvas


def check_redone_strokes(app):
    from capture import DesktopCapture, ScreenFrame, ScreenshotFlow

    image = sample()
    with QPainter(image) as painter:
        for x in range(0, image.width(), 3):
            painter.fillRect(x, 0, 1, image.height(), T.GEMINI["light"]["text"])
    region = QRect(QPoint(100, 100), image.size())
    capture = DesktopCapture([ScreenFrame(app.primaryScreen(), region, image, region.topLeft())])
    with patch("capture.flow.capture_virtual_desktop", return_value=capture):
        cases = (("mosaic", "pixel", None), ("mosaic", "blur", None), ("pencil", "", None),
                 ("highlight", "", None), ("mosaic", "pixel", "mosaic"),
                 ("mosaic", "pixel", "pencil"), ("mosaic", "pixel", "highlight"))
        for (tool, mode, switch_to), at_corner in product(cases, (False, True)):
            flow = ScreenshotFlow(app)
            flow.start()
            flow._win._set_selection(region)
            flow._select_tool(tool)
            canvas = flow._ann._canvas
            if tool == "mosaic":
                canvas.update_style("mosaic_shape", "rect" if switch_to else "brush")
                canvas.update_style("mosaic_mode", mode)
            flush(app)
            check_next_stroke(app, canvas, at_corner, switch_to)
            assert flow._ann is None
            flush(app)
            print("PASS redo then draw and copy", tool, mode, switch_to, "corner" if at_corner else "inside")


def check_next_stroke(app, canvas, at_corner, switch_to):
    view = canvas.viewport()
    old_area = QRect(38, 86, 28, 8)

    def history(redo, expected):
        modifiers = Qt.ControlModifier | Qt.ShiftModifier if redo else Qt.ControlModifier
        QTest.keyClick(canvas, Qt.Key_Z, modifiers)
        flush(app)
        assert canvas.render_to_pixmap().toImage() == expected

    original = canvas.render_to_pixmap().toImage()
    if switch_to:
        drag(view, QPoint(35, 70), QPoint(150, 100))
        assert canvas.selection_count == 1
    else:
        drag(view, QPoint(35, 90), QPoint(150, 90))
        assert not canvas.selection_count
    first, = [item for item in canvas.scene().items() if hasattr(item, "style_keys")]
    bounds = first.sceneBoundingRect()
    masked = canvas.render_to_pixmap().toImage()
    assert masked.copy(old_area) != original.copy(old_area)
    history(False, original)
    if switch_to == "mosaic":
        canvas.update_style("mosaic_shape", "brush")
    elif switch_to:
        canvas.window().select_tool(switch_to)
    history(True, masked)
    start = bounds.bottomRight().toPoint() if at_corner else QPoint(115, 90)
    drag(view, start, QPoint(240, 90))
    both = canvas.render_to_pixmap().toImage()
    assert both.copy(old_area) == masked.copy(old_area) and both != masked
    assert first.sceneBoundingRect() == bounds
    assert len([item for item in canvas.scene().items() if hasattr(item, "style_keys")]) == 2
    for _ in range(2):
        history(False, masked)
        history(False, original)
        history(True, masked)
        assert not canvas.selection_count
        history(True, both)
        assert not canvas.selection_count

    # 主动选择仍允许拖动和缩放，撤销两次后复制必须保留原遮挡。
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(80, 90))
    assert canvas._selected_marks() == [first]
    drag(view, QPoint(80, 90), QPoint(80, 120))
    moved = first.sceneBoundingRect()
    assert moved == bounds.translated(0, 30)
    corner = moved.bottomRight().toPoint()
    drag(view, corner, corner + QPoint(40, 20))
    assert first.sceneBoundingRect() == moved.adjusted(0, 0, 40, 20)
    QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
    assert first.sceneBoundingRect() == moved
    history(False, both)
    app.clipboard().clear()
    QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
    assert app.clipboard().image() == both


def check_restored_masks(app, folder):
    from capture import DesktopCapture, ScreenFrame, ScreenshotFlow

    image = QPixmap(420, 260)
    image.fill(T.PAPER_BACKGROUND)
    with QPainter(image) as painter:
        for x in range(0, image.width(), 4):
            painter.fillRect(x, 0, 2, image.height(), T.GEMINI["light"]["text"])
    region = QRect(QPoint(100, 100), image.size())
    capture = DesktopCapture([ScreenFrame(app.primaryScreen(), region, image, region.topLeft())])
    area = QRect(37, 125, 18, 12)
    path = folder / "masked.png"
    for mode, tool, corner in product(("pixel", "blur"), ("brush", "pencil", "highlight", "fill"), (False, True)):
        flow = ScreenshotFlow(app)
        with patch("capture.flow.capture_virtual_desktop", return_value=capture):
            flow.start()
        flow._win._set_selection(region)
        flow._select_tool("mosaic")
        window = flow._ann
        canvas = window._canvas
        view, stack = canvas.viewport(), canvas._undo
        canvas.update_style("mosaic_mode", mode)
        if tool == "fill":
            canvas.update_style("mosaic_shape", "brush")
            window.select_tool("rect")
            canvas.update_style("fill_mode", "fill")
        else:
            canvas.update_style("mosaic_shape", "rect")
        flush(app)
        drag(view, QPoint(30, 84), QPoint(162, 145))
        first, = canvas._selected_marks()
        bounds = first.sceneBoundingRect()
        masked = canvas.render_to_pixmap().toImage()
        assert masked.copy(area) != image.toImage().copy(area)
        if tool == "fill":
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
            window.select_tool("mosaic")
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        else:
            QTest.keyClick(canvas, Qt.Key_Delete)
            if tool == "brush":
                canvas.update_style("mosaic_shape", "brush")
            else:
                window.select_tool(tool)
            QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
        assert (stack.index(), stack.count()) == (1, 1 if tool == "fill" else 2)
        if corner:
            drag(view, QPoint(162, 145), QPoint(62, 103))
        else:
            drag(view, QPoint(124, 110), QPoint(307, 110))
        assert (stack.index(), stack.count(), stack.undoText()) == (2, 2, "添加标注")
        old, new = [i for i in canvas.scene().items(Qt.AscendingOrder) if hasattr(i, "style_keys")]
        assert old is first and old.sceneBoundingRect() == bounds
        assert new.tool_id == ("mosaic" if tool in ("brush", "fill") else tool)
        both = canvas.render_to_pixmap().toImage()
        assert both != masked and both.copy(area) == masked.copy(area)
        QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
        assert canvas.render_to_pixmap().toImage() == masked
        QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert not canvas.selection_count and canvas.render_to_pixmap().toImage() == both
        app.clipboard().setText("before save")
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(str(path), "PNG (*.png)")) as save:
            QTest.keyClick(canvas, Qt.Key_S, Qt.ControlModifier)
            save.assert_called_once()
        saved = QImage(str(path)).convertToFormat(QImage.Format_RGB32)
        path.unlink()
        assert app.clipboard().text() == "before save" and saved == both.convertToFormat(QImage.Format_RGB32)
        QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
        assert flow._ann is None and app.clipboard().image().convertToFormat(QImage.Format_RGB32) == saved
        flush(app)
        print("PASS restored mask, PNG and clipboard", mode, tool, corner)


def check_active_selection(app):
    canvas = striped_canvas(app, "mosaic")
    view, scene, stack = canvas.viewport(), canvas.scene(), canvas._undo
    a, b = QPoint(90, 100), QPoint(285, 108)
    corner = QPoint(160, 140)
    drag(view, QPoint(24, 64), corner)
    first, = canvas._selected_marks()
    drag(view, QPoint(225, 62), QPoint(365, 155))
    second, = canvas._selected_marks()
    canvas.undo()
    canvas.set_tool_by_id("pencil")
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, a)
    changes = []

    def observe():
        changes.append(canvas._selected_marks())

    labels = []

    def menu(delete):
        popup = app.activePopupWidget()
        labels.append(popup.actions()[0].text())
        if delete:
            QTest.mouseClick(popup, Qt.LeftButton, pos=popup.actionGeometry(popup.actions()[0]).center())
        else:
            QTest.keyClick(popup, Qt.Key_Escape)

    selection = scene.selectionChanged.connect(observe)
    index = stack.indexChanged.connect(observe)
    canvas.redo()
    assert changes and all(items == [first] for items in changes)
    for delete in (False, True):
        QTimer.singleShot(0, lambda: menu(delete))
        QTest.mouseClick(view, Qt.RightButton, pos=b)
        assert (second.scene() is None) == delete
        assert canvas._selected_marks() == [first]
    for _ in range(2):
        canvas.undo()
        assert second.scene() is scene
        canvas.redo()
        assert second.scene() is None
    canvas.undo()
    assert all(items == [first] for items in changes)
    scene.selectionChanged.disconnect(selection)
    stack.indexChanged.disconnect(index)
    assert labels == ["删除此标注", "删除此标注"]
    canvas.update_style("mosaic_strength", 20)
    assert first.style.mosaic_strength == 20 and second.style.mosaic_strength != 20
    canvas.undo()
    assert canvas._selected_marks() == [first]
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, b)
    assert set(canvas._selected_marks()) == {first, second}
    QTest.mousePress(view, Qt.LeftButton, Qt.ControlModifier, b)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ControlModifier, b + QPoint(25, 0))
    assert canvas._selected_marks() == [first] and first.pos().isNull()
    for delete in (False, True):
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, b)
        QTimer.singleShot(0, lambda: menu(delete))
        QTest.mouseClick(view, Qt.RightButton, pos=QPoint(180, 200))
        assert labels.pop() == "删除选中标注\tDelete / Backspace"
        if not delete:
            assert set(canvas._selected_marks()) == {first, second}
            QTest.keyClick(canvas, Qt.Key_Backspace)
        assert first.scene() is None and second.scene() is None
        canvas.undo()
        assert first.scene() is scene and second.scene() is scene and not canvas.selection_count
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, a)
    QTest.mousePress(view, Qt.LeftButton, Qt.ControlModifier, corner)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ControlModifier, QPoint(28, 68))
    assert first.sceneBoundingRect().size().toSize().toTuple() == (4, 4)
    assert canvas._selected_marks() == [first]
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(26, 66))
    assert not canvas.selection_count
    drag(view, QPoint(26, 66), a)
    assert stack.undoText() == "添加标注"
    canvas.close()
    print("PASS surviving selection, menu dismissal and deletion, Ctrl toggle and handle drag")


def check_restored_text_and_serial(app):
    canvas = striped_canvas(app, "text")
    view = canvas.viewport()
    QTest.mouseClick(view, Qt.LeftButton, pos=QPoint(24, 64))
    app.clipboard().setText("MASK ALPHA")
    QTest.keyClick(canvas, Qt.Key_V, Qt.ControlModifier)
    canvas.set_tool_by_id("rect")
    text, = [item for item in canvas.scene().items() if hasattr(item, "style_keys")]
    point = canvas.mapFromScene(text.sceneBoundingRect().center())
    QTest.mouseDClick(view, Qt.LeftButton, pos=point)
    QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(canvas, Qt.Key_Backspace)
    canvas.set_tool_by_id("pencil")
    assert text.scene() is None
    # 清空文字的宏包含删除，撤销宏和重做粘贴都不能把旧文字交给画笔移动。
    canvas.undo()
    assert text.toPlainText() == "MASK ALPHA" and not canvas.selection_count
    canvas.undo()
    assert text.scene() is None
    canvas.redo()
    assert text.scene() is canvas.scene() and not canvas.selection_count
    canvas.set_tool_by_id("serial")
    QTest.mouseClick(view, Qt.LeftButton, pos=QPoint(280, 100))
    serial, = canvas._selected_marks()
    number = canvas.scene().property("serial_next")
    canvas.undo()
    canvas.set_tool_by_id("eraser")
    canvas.redo()
    assert not canvas.selection_count and canvas.scene().property("serial_next") == number
    drag(view, QPoint(280, 100), QPoint(284, 100))
    assert serial.scene() is None
    canvas.undo()
    assert serial.scene() is canvas.scene() and not canvas.selection_count
    canvas.close()
    print("PASS text macro, paste, serial counter and eraser after replay")


def check_empty_mosaic(app):
    canvas = striped_canvas(app, "mosaic")
    view = canvas.viewport()
    original = canvas.render_to_pixmap().toImage()
    background = canvas.scene().items()
    for via, end in ((QPoint(102, 230), QPoint(100, 280)), (QPoint(100, 10), QPoint(100, -40)),
                     (QPoint(10, 42), QPoint(-40, 40)), (QPoint(390, 40), QPoint(440, 40))):
        drag(view, QPoint(100, 40), end, via)
        assert canvas.scene().items() == background and not canvas.selection_count, end
        assert canvas._undo.count() == 0 and canvas.render_to_pixmap().toImage() == original
    for via, end, box in ((QPoint(102, 230), QPoint(102, 280), (100, 40, 2, 200)),
                          (QPoint(10, 42), QPoint(-40, 42), (0, 40, 100, 2))):
        drag(view, QPoint(100, 40), end, via)
        strip, = canvas._selected_marks()
        assert strip.sceneBoundingRect().getRect() == box and canvas._undo.index() == 1
        canvas.undo()
        assert canvas.scene().items() == background and canvas.render_to_pixmap().toImage() == original
    drag(view, QPoint(4, 4), QPoint(50, 60))
    mark, = canvas._selected_marks()
    assert mark.sceneBoundingRect().getRect() == (4, 4, 46, 56) and canvas._undo.count() == 1
    masked = canvas.render_to_pixmap().toImage()
    assert masked.pixelColor(17, 30) != original.pixelColor(17, 30)
    assert masked.pixelColor(57, 30) == original.pixelColor(57, 30)
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == original
    # 在撤销后误拖到画布外，也不能冲掉可重做的有效打码。
    drag(view, QPoint(100, 40), QPoint(100, 280))
    assert canvas._undo.index() == 0 and canvas._undo.count() == 1
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == masked
    assert canvas._selected_marks() == [mark]
    # 小方块还有一部分留在画布内时应保留裁剪结果。
    drag(view, QPoint(100, 40), QPoint(100, 245))
    clipped, = canvas._selected_marks()
    assert clipped.sceneBoundingRect().getRect() == (90, 235, 20, 5)
    assert canvas.render_to_pixmap().toImage().pixelColor(97, 237) != original.pixelColor(97, 237)
    canvas.close()
    flush(app)


def check_stationary_drag(canvas, start):
    view, stack = canvas.viewport(), canvas._undo
    original = canvas.render_to_pixmap().toImage()
    assert stack.isClean() and stack.canRedo() and stack.redoText() == "修改标注属性"
    for via in (None, start - QPoint(18, 12)):
        QTest.mousePress(view, Qt.LeftButton, pos=start)
        if via is not None:
            QTest.mouseMove(view, via)
        # 最后一段只有释放事件，预览仍要回到按下时的几何。
        QTest.mouseRelease(view, Qt.LeftButton, pos=start)
        assert (stack.index(), stack.count(), stack.cleanIndex()) == (1, 2, 1)
        assert stack.isClean() and stack.canRedo() and stack.redoText() == "修改标注属性"
        assert canvas.render_to_pixmap().toImage() == original


def check_strip_drag(canvas, bottom):
    mark, = canvas._selected_marks()
    before, transform = mark.sceneBoundingRect(), mark.transform()
    start = canvas.mapFromScene(before.topLeft())
    canvas._undo.setClean()
    canvas.update_style("mosaic_strength", 11)
    canvas.undo()
    check_stationary_drag(canvas, start)
    assert mark.sceneBoundingRect() == before and mark.transform() == transform
    canvas.redo()
    assert mark.style.mosaic_strength == 11
    canvas.undo()
    view = canvas.viewport()
    inward = QPoint(0, 1) if bottom else QPoint(1, 0)
    for distance in (1, 9):
        drag(view, start, start + inward * distance)
        assert mark.transform() == transform and canvas._undo.isClean()
        assert canvas._undo.redoText() == "修改标注属性"
    delta = QPoint(-15, 0) if bottom else QPoint(0, -15)
    for via in (None, start - QPoint(13, 14)):
        QTest.mousePress(view, Qt.LeftButton, pos=start)
        if via is not None:
            QTest.mouseMove(view, via)
        QTest.mouseRelease(view, Qt.LeftButton, pos=start + delta)
        assert mark.sceneBoundingRect() == before.adjusted(delta.x(), delta.y(), 0, 0)
        assert canvas._undo.undoText() == "缩放标注"
        canvas.undo()
        assert mark.transform() == transform and mark.sceneBoundingRect() == before
        canvas.redo()
        assert mark.sceneBoundingRect() == before.adjusted(delta.x(), delta.y(), 0, 0)
        canvas.undo()
    drag(view, start, start - inward)
    assert mark.sceneBoundingRect() == before.adjusted(-inward.x(), -inward.y(), 0, 0)
    canvas.undo()


def check_curve_drag(app):
    canvas = striped_canvas(app, "arrow")
    canvas.update_style("arrow_type", "curve")
    view = canvas.viewport()
    drag(view, QPoint(30, 35), QPoint(161, 89))
    mark, = canvas._selected_marks()
    before = mark.control_point
    center = canvas.mapFromScene(mark.mapToScene(before))
    canvas._undo.setClean()
    canvas.update_style("width", mark.style.width + 1)
    canvas.undo()
    for start in (center, center + QPoint(2, 1)):
        check_stationary_drag(canvas, start)
        assert mark.control_point == before
    delta = QPoint(12, -7)
    QTest.mousePress(view, Qt.LeftButton, pos=start)
    QTest.mouseMove(view, start + QPoint(5, 9))
    QTest.mouseRelease(view, Qt.LeftButton, pos=start + delta)
    assert mark.control_point == before + delta
    canvas.undo()
    assert mark.control_point == before
    canvas.redo()
    assert mark.control_point == before + delta
    # 连续工具混选后，拖动箭头圆点只能调曲线，不应带走同组选中的遮罩。
    canvas.set_tool_by_id("mosaic")
    canvas.update_style("mosaic_shape", "rect")
    drag(view, QPoint(240, 110), QPoint(365, 186))
    mask, = canvas._selected_marks()
    bounds = mask.sceneBoundingRect()
    area = QRect(354, 121, 10, 50)
    masked = canvas.render_to_pixmap().toImage().copy(area)
    assert masked != canvas.scene_background().toImage().copy(area)
    canvas.set_tool_by_id("pencil")
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(30, 35))
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(280, 145))
    assert set(canvas._selected_marks()) == {mark, mask}
    drag(view, start + delta, start)
    assert mask.sceneBoundingRect() == bounds and mark.control_point == before
    assert canvas._undo.undoText() == "调整箭头曲线"
    assert canvas.render_to_pixmap().toImage().copy(area) == masked
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, start)
    assert canvas._selected_marks() == [mask]
    canvas.close()
    print("PASS curve handle offset, return, release, history and mixed selection")


def check_fractional_mosaic(app):
    from annotate import AnnotationCanvas

    # 两种缩放下，最后一格分别从 210 或 175 开始，对应物理坐标 262.5。
    image = QPixmap(263, 263)
    image.fill(T.PAPER_BACKGROUND)
    with QPainter(image) as painter:
        for i in range(0, 263, 3):
            painter.fillRect(i, 0, 1, 263, T.GEMINI["light"]["text"])
            painter.fillRect(0, i, 263, 1, T.GEMINI["light"]["text"])
        painter.fillRect(0, 180, 90, 83, T.PAPER_BACKGROUND)
        painter.fillRect(180, 0, 83, 90, T.PAPER_BACKGROUND)
    for (dpr, edge), mode, bottom in product(((1.25, 210), (1.5, 175)), ("pixel", "blur"), (True, False)):
        image.setDevicePixelRatio(dpr)
        canvas = AnnotationCanvas(image)
        canvas.resize(image.deviceIndependentSize().toSize())
        canvas.show()
        canvas.set_tool_by_id("mosaic")
        canvas.update_style("mosaic_shape", "rect")
        canvas.update_style("mosaic_mode", mode)
        canvas.update_style("mosaic_strength", 10)
        view = canvas.viewport()
        original = canvas.render_to_pixmap().toImage()
        background = canvas.scene().items()
        # 同一越界终点，非零宽长条要裁到原图，零宽点按则单独核对末端半像素。
        for offset in (0, 1, -1):
            end = edge + 10 + offset
            if bottom:
                drag(view, QPoint(130, 45), QPoint(132, end), QPoint(131, edge - 2))
            else:
                drag(view, QPoint(45, 130), QPoint(end, 132), QPoint(edge - 2, 131))
            strip, = canvas._selected_marks()
            box = strip.sceneBoundingRect()
            assert (box.width() if bottom else box.height()) == 2
            assert (box.bottom() if bottom else box.right()) == 263 / dpr
            assert canvas.render_to_pixmap().toImage() != original
            canvas.undo()
            assert canvas.render_to_pixmap().toImage() == original
        drag(view, QPoint(20, 22), QPoint(90, 90))
        masked = canvas.render_to_pixmap().toImage()
        region = QRect(50, 50, 30, 30)
        assert masked.copy(region) != original.copy(region)
        for offset in (0, 1, -1):
            canvas.undo()
            assert canvas.render_to_pixmap().toImage() == original and canvas._undo.canRedo()
            end = edge + 10 + offset
            if bottom:
                drag(view, QPoint(130, 45), QPoint(130, end), QPoint(131, edge - 2))
            else:
                drag(view, QPoint(45, 130), QPoint(end, 130), QPoint(edge - 2, 131))
            output = canvas.render_to_pixmap().toImage()
            if offset >= 0:
                assert output == original and canvas.scene().items() == background, (dpr, mode, bottom, offset)
                assert not canvas.selection_count and canvas._undo.canRedo()
                assert canvas._undo.index() == 0 and canvas._undo.count() == 1
                canvas.redo()
                assert canvas.render_to_pixmap().toImage() == masked
            else:
                strip = QRect(0, 262, 263, 1) if bottom else QRect(262, 0, 1, 263)
                assert output.copy(strip) != original.copy(strip)
                assert canvas.selection_count == 1 and not canvas._undo.canRedo()
        check_strip_drag(canvas, bottom)
        # 纯色区有实际覆盖，即使导出外观不变也要能选中、撤销和重做。
        canvas.undo()
        if bottom:
            drag(view, QPoint(30, 45), QPoint(30, edge + 9))
        else:
            drag(view, QPoint(45, 30), QPoint(edge + 9, 30))
        assert canvas.render_to_pixmap().toImage() == original
        assert canvas.selection_count == canvas._undo.index() == 1
        canvas.undo()
        assert canvas.scene().items() == background
        canvas.redo()
        assert canvas.selection_count == 1 and canvas.render_to_pixmap().toImage() == original
        check_strip_drag(canvas, bottom)
        canvas.close()
        flush(app)
        print("PASS fractional edge and undo", dpr, mode, "bottom" if bottom else "right")


def check_tiny_handles(app):
    for tool in ("rect", "ellipse", "line", "arrow", "mosaic", "brush"):
        canvas = striped_canvas(app, tool)
        view = canvas.viewport()
        start, end = QPoint(40, 40), QPoint(140, 100)
        drag(view, start, end)
        if tool == "brush":
            QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(90, 70))
        mark, = canvas._selected_marks()
        line = tool in ("line", "arrow")

        def points():
            if line:
                return mark.mapToScene(mark._p1).toPoint(), mark.mapToScene(mark._p2).toPoint()
            rect = mark.mapRectToScene(mark._rect) if tool in ("rect", "ellipse") else mark.sceneBoundingRect()
            return tuple(p.toPoint() for p in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()))

        original = points()
        before = canvas.render_to_pixmap().toImage()
        for index, corner in enumerate(original):
            opposite = (index + len(original) // 2) % len(original)
            fixed = original[opposite]
            dx = 4 if corner.x() > fixed.x() else -4
            dy = 0 if line else (4 if corner.y() > fixed.y() else -4)
            small = fixed + QPoint(dx, dy)
            # 四角拖过对角会停在最小尺寸，线段则允许直接反向。
            drag(view, corner, small if line else fixed - QPoint(dx, dy))
            tiny = points()
            assert tiny[index] == small and tiny[opposite] == fixed, (tool, index, tiny)
            reduced = canvas.render_to_pixmap().toImage()
            assert reduced != before
            drag(view, small, corner)
            assert points() == original, (tool, index, points(), original)
            assert canvas.render_to_pixmap().toImage() == before
            for action, expected, image in ((canvas.undo, tiny, reduced), (canvas.undo, original, before),
                                            (canvas.redo, tiny, reduced), (canvas.redo, original, before)):
                action()
                assert points() == expected and canvas.render_to_pixmap().toImage() == image, (tool, index)
        if line:
            drag(view, end, QPoint(10, 10))
            assert points() == (start, QPoint(10, 10))
            canvas.undo()
            assert points() == original
            canvas.redo()
            assert points() == (start, QPoint(10, 10))
        canvas.close()
        flush(app)


def check_mosaic_sampling(app):
    from annotate import AnnotationCanvas
    image = sample()
    with QPainter(image) as painter:
        painter.fillRect(200, 0, 200, 240, T.GEMINI["light"]["text"])
        painter.fillRect(290, 0, 1, 240, T.PAPER_BACKGROUND)
    image.setDevicePixelRatio(1.5)
    for shape in ("brush", "rect"):
        canvas = AnnotationCanvas(image)
        canvas.resize(image.deviceIndependentSize().toSize())
        canvas.show()
        canvas.set_tool_by_id("mosaic")
        canvas.update_style("mosaic_shape", shape)
        canvas.update_style("mosaic_mode", "pixel")
        view = canvas.viewport()
        original = canvas.render_to_pixmap().toImage()
        # 从白区移到深色区，拖动后只能遮住深色区的细白线，不能把原来的白块搬过来。
        for a, b in ((QPoint(20, 40), QPoint(80, 80)), (QPoint(50, 60), QPoint(190, 60))):
            mouse(view, QEvent.MouseButtonPress, a, Qt.LeftButton)
            mouse(view, QEvent.MouseMove, b, Qt.LeftButton)
            mouse(view, QEvent.MouseButtonRelease, b, Qt.NoButton)
            if not canvas.selection_count:
                QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(50, 60))
        result = canvas.render_to_pixmap().toImage()
        assert result.pixelColor(290, 90) == QColor(T.GEMINI["light"]["text"])
        assert result.pixelColor(75, 90) == QColor(T.PAPER_BACKGROUND)
        canvas.undo()
        assert canvas.render_to_pixmap().toImage() == original, shape
        canvas.close()
        flush(app)


def check_compact_options(app):
    window = open_window(app)
    canvas, options = window._canvas, window._options
    for tool in ("rect", "ellipse", "line", "polyline", "arrow", "pencil", "highlight"):
        window.select_tool(tool)
        flush(app)
        buttons = [b for b in options.findChildren(QToolButton) if b.isVisible()]
        assert len([b for b in buttons if b.objectName() == "Swatch"]) == 7
        width = next(s for s in options.findChildren(QSpinBox) if s.toolTip() == "粗细")
        before = width.value()
        wheel = QWheelEvent(QPointF(10, 10), QPointF(), QPoint(), QPoint(0, 120), Qt.NoButton,
                            Qt.NoModifier, Qt.NoScrollPhase, False)
        app.sendEvent(canvas.viewport(), wheel)
        assert width.value() == canvas.style.width == before + 1
        assert all(b.height() == width.height() == 32 for b in buttons)
        assert all(b.width() == 32 for b in buttons if b.objectName() in ("Segment", "MoreOptions", "Swatch"))
        if tool in ("rect", "ellipse"):
            fill = next(b for b in buttons if b.accessibleName() == "描边")
            for value in ("fill", "both", "outline"):
                QTest.mouseClick(fill, Qt.LeftButton)
                assert canvas.style.fill_mode == value
    window.select_tool("serial")
    flush(app)
    start = next(b for b in options.findChildren(QToolButton) if b.accessibleName() == "起始编号")
    for value in (0, 1):
        QTest.mouseClick(start, Qt.LeftButton)
        assert canvas.style.serial_start == value and start.text() == f"从 {value}"
        QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=QPoint(50 + value * 120, 60))
        assert canvas._selected_marks()[0].index == value
    window.close()
    flush(app)


class _FakeLongshot(QObject):
    """只记录状态的长截图：不抓屏、不装钩子。"""
    controlsShown = Signal()
    closed = Signal()

    def __init__(self, starts=True):
        super().__init__()
        self.active = False
        self.starts = starts
        self.region = QRect()

    @property
    def is_active(self):
        return self.active

    def start(self):
        self.active = self.starts

    def start_region(self, _capture, rect, physical_rect=None):
        self.region = QRect(rect)
        self.region_pixels = physical_rect
        self.active = self.starts

    def cancel(self):
        if self.active:
            self.active = False
            self.closed.emit()


def check_flow_phases(app):
    from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
    from capture.flow import Phase
    def shot():
        # 和真实截图一样每次重新取屏幕对象，离屏平台上旧的 QScreen 包装可能已失效。
        screen = app.primaryScreen()
        geometry = screen.geometry()
        picture = QPixmap(geometry.size())
        picture.fill(QColor("#ffffff"))
        return DesktopCapture([ScreenFrame(screen, geometry, picture, geometry.topLeft())])

    flow = ScreenshotFlow(app)
    longshot = _FakeLongshot()
    flow._longshot = longshot
    longshot.closed.connect(flow._longshot_closed)
    with patch("capture.flow.capture_virtual_desktop", side_effect=shot):
        flow.start()
        assert flow._phase is Phase.SELECTING
        flow._win._set_selection(QRect(100, 100, 300, 200))
        flow._trigger_action("longshot")
        flush(app)
        assert flow._phase is Phase.LONGSHOT and longshot.active and flow._win is None
        flow.start()
        assert flow._win is None, "长截图进行中不能再开新截图"
        # 长截图完成：先关长截图、再开标注窗口。
        longshot.active = False
        longshot.closed.emit()
        flow._on_longshot_result(sample())
        flush(app)
        assert flow._phase is Phase.ANNOTATING
        flow.start()
        assert flow._win is None, "长图标注时不能再开新截图"
        # 长图标注里有标注再点长截图：取消就留下，确认才重来。
        draw_rect(app, flow._ann)
        with patch("annotate.window._confirm_exit", return_value=False):
            flow._ann.trigger_action("longshot")
        assert flow._phase is Phase.ANNOTATING and flow._ann is not None
        with patch("annotate.window._confirm_exit", return_value=True):
            flow._ann.trigger_action("longshot")
        flush(app)
        assert flow._phase is Phase.LONGSHOT_PENDING and flow._ann is None
        flow._longshot_timer.stop()
        flow.start_pending_longshot()
        assert flow._phase is Phase.LONGSHOT and longshot.active
        flow.cancel()
        flush(app)
        assert flow._phase is Phase.IDLE and not longshot.active
        # 长截图没能启动（控制条无法排除等）：阶段回到空闲，不卡住之后的截图。
        longshot.starts = False
        flow.start_longshot()
        assert flow._phase is Phase.IDLE
        flow.start()
        assert flow._phase is Phase.SELECTING
        flow.cancel()
        flush(app)
        assert flow._phase is Phase.IDLE and flow._win is None
    flow.deleteLater()
    flush(app)


def main():
    app = QApplication.instance() or QApplication([])
    from styles import apply_theme
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, \
            patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            check_save_continue(app, Path(folder))
            check_longshot_confirm(app)
            check_escape_while_drawing(app)
            check_pin_annotation(app)
            check_exit_confirm(app)
            check_switch_while_drawing(app)
            check_resize(app)
            with TemporaryDirectory() as strokes, patch("settings.storage.data_directory", return_value=Path(strokes)):
                (Path(strokes) / "settings.ini").touch()
                check_redone_strokes(app)
                check_fractional_mosaic(app)
                check_curve_drag(app)
                check_restored_masks(app, Path(strokes))
                check_active_selection(app)
                check_restored_text_and_serial(app)
            check_empty_mosaic(app)
            check_tiny_handles(app)
            check_mosaic_sampling(app)
            check_compact_options(app)
            check_flow_phases(app)
        finally:
            app.aboutToQuit.emit()
    print("PASS: Esc / tray exit / longshot share one confirm rule for unsaved annotations")
    print("PASS: Esc while the first stroke is still held counts that stroke as unsaved")
    print("PASS: pin annotation hides the longshot button")
    print("PASS: switching tools mid-stroke commits the stroke, no stray item, no error")
    print("PASS: resize / move / interrupt / undo / redo / export, mosaic sampling, compact options")
    print("PASS: empty mosaic on four edges, continued masking, tiny corners and endpoints, reversal and history")
    print("PASS: session phases: select -> longshot -> annotate -> longshot again -> idle; failed start never sticks")


if __name__ == "__main__":
    main()
