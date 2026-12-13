"""离屏功能回归：python -X utf8 tools/smoke_check.py。使用合成图片，不读取桌面或用户配置。"""
import os
import sys
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import ExitStack

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QKeyEvent, QMouseEvent, QPainter, QPixmap, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from annotate import AnnotationCanvas
from annotate.items import SerialMarkItem, TextMarkItem
from capture.longshot import ImageStitcher
from ocr import OCREngine, add_text_layer
from pin import PinWindow
from settings import SettingsDialog, get_settings
from styles import tokens as T
from styles import apply_theme

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)
if sys.platform == "win32":
    # Windows 的 offscreen 插件不自动枚举系统字体。
    for filename in ("arial.ttf", "msyh.ttc"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
errors = []
sys.excepthook = lambda kind, value, tb: errors.append(f"{kind.__name__}: {value}")


def flush():
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def sample(width=240, height=160, dpr=1):
    pm = QPixmap(width, height)
    pm.fill(QColor(T.LIGHT["background"]))
    with QPainter(pm) as painter:
        painter.fillRect(0, 0, width // 2, height, QColor(T.LIGHT["foreground"]))
    pm.setDevicePixelRatio(dpr)
    return pm


def high_dpi_canvas():
    for dpr in (1, 1.25, 1.5, 2):
        pm = sample(dpr=dpr)
        canvas = AnnotationCanvas(pm)
        assert canvas.scene().items()[0].sceneBoundingRect().size() == pm.deviceIndependentSize()
        out = canvas.render_to_pixmap()
        assert out.toImage().convertToFormat(QImage.Format_RGBA8888) == pm.toImage().convertToFormat(QImage.Format_RGBA8888), f"DPR={dpr}: screenshot pixels changed"
        canvas.deleteLater()
        flush()


def ocr_pixels():
    engine = OCREngine()
    previous = engine._engine
    seen = []
    def infer(arr, **kwargs):
        seen.append(arr.shape)
        return SimpleNamespace(boxes=np.array([[[0, 0], [20, 0], [20, 10], [0, 10]]] * 2),
                               txts=["hello", "world"], scores=np.array([0.9, 0.8]))
    engine._engine = infer
    try:
        for width in (100, 101, 102, 103):
            result = engine.recognize(sample(width, 40))
            assert result[0].text == "hello"
            assert seen[-1] == (40, width, 3)
    finally:
        engine._engine = previous


def offline_models():
    engine = OCREngine()
    previous = engine._engine
    engine._engine = None
    try:
        with patch("requests.sessions.Session.request", side_effect=AssertionError("OCR attempted network download")):
            engine._ensure()
            for key in ("Det", "Rec"):
                path = engine._engine.cfg[key].model_path
                assert path and Path(path).is_file(), f"{key}: repository model not configured"
            # 方向分类会把长英文行转 180° 识别成乱码，不加载。
            assert not engine._engine.use_cls
    finally:
        engine._engine = previous


def empty_polyline():
    c = AnnotationCanvas(sample())
    c.set_tool_by_id("polyline")
    c._tool.on_right_press(QPointF(10, 10), c._undo)
    assert c._undo.count() == 0
    c.deleteLater()


def text_undo():
    c = AnnotationCanvas(sample(640, 300))
    c.resize(640, 300)
    c.show()
    c.activateWindow()
    c.setFocus()
    c.set_tool_by_id("text")
    flush()
    QTest.mouseClick(c.viewport(), Qt.LeftButton, pos=c.mapFromScene(QPointF(40, 40)))
    QTest.keyClicks(c.viewport(), "hello")
    c.set_tool_by_id("rect")
    marks = [i for i in c.scene().items() if isinstance(i, TextMarkItem)]
    assert len(marks) == 1 and marks[0].toPlainText() == "hello", "text input failed"
    c.undo()
    assert not any(isinstance(i, TextMarkItem) for i in c.scene().items()), "typed text cannot be undone"
    c.redo()
    assert marks[0] in c.scene().items()
    c.close()
    c.deleteLater()


def serial_undo():
    c = AnnotationCanvas(sample())
    c.set_tool_by_id("serial")
    for x in (30, 90, 150):
        c._tool.on_press(c.scene(), QPointF(x, 40), c._undo)
        c._tool.on_release(QPointF(x, 40), c._undo)
    items = sorted((i for i in c.scene().items() if isinstance(i, SerialMarkItem)), key=lambda i: i.index)
    c.scene().clearSelection()
    items[1].setSelected(True)
    QTest.keyClick(c, Qt.Key_Delete)
    assert sorted(i.index for i in c.scene().items() if isinstance(i, SerialMarkItem)) == [1, 2]
    c.undo()
    assert [i.index for i in items] == [1, 2, 3], "undo leaves duplicate serial numbers"
    c.redo()
    assert sorted(i.index for i in c.scene().items() if isinstance(i, SerialMarkItem)) == [1, 2]
    c.scene().clearSelection()
    items[2].setSelected(True)
    c.update_style("serial_type", "letter")
    assert items[2].style.serial_type == "letter" and items[2]._label() == "B"
    c.undo()
    assert items[2].style.serial_type == "circle" and items[2]._label() == "2"
    c.deleteLater()
    c = AnnotationCanvas(sample())
    c.set_tool_by_id("serial")
    for x in (30, 90, 150, 200):
        if x == 200:
            c.undo()
        c._tool.on_press(c.scene(), QPointF(x, 40), c._undo)
        c._tool.on_release(QPointF(x, 40), c._undo)
    assert sorted(i.index for i in c.scene().items() if isinstance(i, SerialMarkItem)) == [1, 2, 3], "undo add skips serial"
    c.deleteLater()


def remove_undo_order():
    c = AnnotationCanvas(sample())
    c.set_tool_by_id("rect")
    c.update_style("fill", True)
    for x, color in ((20, "#ff0000"), (60, "#0000ff"), (100, "#00ff00")):
        c.update_style("color", QColor(color))
        c._tool.on_press(c.scene(), QPointF(x, 20), c._undo)
        c._tool.on_move(QPointF(x + 80, 120))
        c._tool.on_release(QPointF(x + 80, 120), c._undo)
    before = c.render_to_pixmap().toImage()
    marks = [i for i in c.scene().items(Qt.AscendingOrder) if hasattr(i, "style_keys")]
    for removed in ([marks[0]], [marks[0], marks[1]], [marks[0], marks[2]], [marks[2]]):
        # OCR 失效会单独销毁文字层；撤销时它已不在，不能被当成叠放邻居。
        layer = add_text_layer(c.scene(), [])
        c.scene().clearSelection()
        for item in removed:
            item.setSelected(True)
        QTest.keyClick(c, Qt.Key_Delete)
        c.scene().removeItem(layer)
        layer.deleteLater()
        flush()
        c.undo()
        assert c.render_to_pixmap().toImage() == before, "undo delete changed stacking order"
    c.deleteLater()


def fresh_mark_color():
    """刚画完自动选中的标注改色，要同时成为下一笔和其他工具的颜色；重新点选的旧标注只改自己。"""
    c = AnnotationCanvas(sample(320, 200))
    c.set_tool_by_id("rect")
    c.update_style("color", QColor(T.ANNOTATION_COLORS[0]))

    def draw(x):
        c._tool.on_press(c.scene(), QPointF(x, 20), c._undo)
        c._tool.on_move(QPointF(x + 40, 60))
        c._tool.on_release(QPointF(x + 40, 60), c._undo)
        return c._selected_marks()[0]

    blue, green = QColor(T.ANNOTATION_COLORS[3]), QColor(T.ANNOTATION_COLORS[2])
    first = draw(20)
    c.update_style("color", blue)
    assert first.style.color == blue and c.styles["rect"].color == blue, "刚画完改色没记成矩形的当前色"
    assert c.styles["arrow"].color == blue, "共用颜色没同步到其他工具"
    assert c.styles["highlight"].color == QColor(T.ANNOTATION_COLORS[-1]), "荧光笔应单独记色"
    second = draw(100)
    assert second.style.color == blue, "下一笔跳回了旧颜色"
    c.update_style("width", 6)
    assert c.styles["rect"].width == 6
    # 撤销再重做出来的标注不算刚画的，选中旧标注改色只改它自己。
    c.undo()
    c.undo()
    c.redo()
    assert c._selected_marks() == [second]
    c.update_style("color", green)
    assert second.style.color == green and c.styles["rect"].color == blue
    c.scene().clearSelection()
    first.setSelected(True)
    c.update_style("color", green)
    assert first.style.color == green and c.styles["rect"].color == blue
    c.deleteLater()


def text_live_style():
    c = AnnotationCanvas(sample(640, 300))
    c.resize(640, 300)
    c.show()
    c.activateWindow()
    c.setFocus()
    c.set_tool_by_id("text")
    flush()
    QTest.mouseClick(c.viewport(), Qt.LeftButton, pos=c.mapFromScene(QPointF(40, 200)))
    QTest.keyClicks(c.viewport(), "first")
    QTest.mouseClick(c.viewport(), Qt.LeftButton, pos=c.mapFromScene(QPointF(40, 40)))
    QTest.keyClicks(c.viewport(), "hi")
    c.update_style("font_size", 48)
    c.update_style("text_background", True)
    QTest.keyClicks(c.viewport(), "!")
    first, item = sorted((i for i in c.scene().items() if isinstance(i, TextMarkItem)), key=lambda i: -i.y())
    assert item.font().pointSize() == 48 and item.style.text_background, "style ignored while typing"
    assert first.font().pointSize() == 16 and c._tool._item is item, "style went to the previous text"
    cursor = QTextCursor(item.document())
    cursor.movePosition(QTextCursor.End)
    assert cursor.charFormat().font().pointSize() == 48 and item.toPlainText() == "hi!"
    c.set_tool_by_id("rect")
    c.undo()
    assert item.scene() is None and first.scene() is c.scene()
    c.redo()
    assert item.scene() is c.scene() and item.font().pointSize() == 48
    c.close()
    c.deleteLater()


def square_edge():
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    flow = ScreenshotFlow(app)
    geometry = app.primaryScreen().geometry()
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), geometry, sample(geometry.width(), geometry.height()),
                                       geometry.topLeft())])

    def drag(start, end, modifiers=Qt.ShiftModifier):
        win._snap_rect = QRect()
        for kind, pos, buttons, mods in ((QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.NoModifier),
                                         (QEvent.MouseMove, end, Qt.LeftButton, modifiers)):
            event = QMouseEvent(kind, QPointF(pos), QPointF(pos), Qt.LeftButton, buttons, mods)
            (win.mouse_press if kind == QEvent.MouseButtonPress else win.mouse_move)(event)
        win.mouse_release(QMouseEvent(QEvent.MouseButtonRelease, QPointF(end), QPointF(end),
                                      Qt.LeftButton, Qt.NoButton, modifiers))

    with patch("capture.flow.capture_virtual_desktop", return_value=shot):
        flow.start()
        win = flow._win
        corner = geometry.bottomRight() - QPoint(100, 50)
        drag(corner, corner + QPoint(90, 30))
        assert win._sel.width() == win._sel.height() == 51, win._sel
        # 拖左上角越过屏幕左缘：以右下角为锚点保持 1:1。
        drag(QPoint(100, 320), QPoint(180, 400))
        drag(QPoint(100, 320), QPoint(geometry.left() - 50, 350))
        assert win._sel == QRect(geometry.left(), 220, 181, 181), win._sel
        flow._win.cancelled.emit()
        flush()
    flow.deleteLater()


def pin_geometry():
    p = PinWindow(sample(400, 200, 2))
    p.show()
    flush()
    assert p._content.width() == 200 and p._content.height() == 100, "pin uses physical size as logical size"
    assert p.height() - p._content.height() == p.width() - p._content.width(), "pin frame is not uniform"
    p.zoom(2)
    assert p._content.width() == 400 and p._content.height() == 200
    p._allow_close = True
    p.close()
    p.deleteLater()


def longshot_pixels():
    rng = np.random.default_rng(12)
    arr = rng.integers(0, 256, (600, 200, 3), dtype=np.uint8)
    source = QPixmap.fromImage(QImage(arr.data, 200, 600, arr.strides[0], QImage.Format_RGB888).copy())
    for dpr in (1, 1.25, 1.5, 2):
        first, second = source.copy(0, 0, 200, 400), source.copy(0, 200, 200, 400)
        first.setDevicePixelRatio(dpr)
        second.setDevicePixelRatio(dpr)
        stitch = ImageStitcher()
        assert stitch.feed(first)
        assert stitch.feed(second)
        assert stitch.height == 600, f"DPR={dpr}: stitched height {stitch.height}, expected 600"
        result = stitch.result.toImage()
        result.setDevicePixelRatio(1)
        assert result == source.toImage(), "overlap changed pixels"
        stitch.feed(second)
        assert stitch.height == 600, "unchanged frame appended again"


def cancelled_settings():
    with TemporaryDirectory() as folder:
        s = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        s.setValue("theme", "light")
        s.sync()
        apply_theme(app, "light")
        with patch("settings.dialog.get_settings", return_value=s), patch("settings.dialog._write_autostart") as write:
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            dialog.resize(640, 440)
            dialog.show()
            flush()
            view = dialog._view
            nav = view.quickWindow().activeFocusItem()
            assert dialog.windowFlags() & Qt.WindowStaysOnTopHint
            assert nav.objectName() == "nav0"
            QTest.keyClick(view, Qt.Key_Tab)
            assert dialog._theme.hasActiveFocus()
            dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
            assert app.property("theme_mode") == "dark" and s.value("theme") == "light"
            QTest.keyClick(view, Qt.Key_Backtab)
            assert nav.hasActiveFocus() and nav.property("visualFocus")
            for row in range(1, 7):
                QTest.keyClick(view, Qt.Key_Down)
                flush()
                assert view.quickWindow().activeFocusItem().objectName() == f"nav{row}"
                assert dialog._root.property("page") == row
            QTest.keyClick(view, Qt.Key_Up)
            QTest.keyClick(view, Qt.Key_Up)
            QTest.keyClick(view, Qt.Key_Tab)
            assert dialog._hotkeys["screenshot"].hasActiveFocus()
            QTest.keyClick(view, Qt.Key_Escape)
            assert dialog.isVisible() and not dialog._hotkeys["screenshot"].hasActiveFocus()
            QTest.keyClick(view, Qt.Key_Escape)
            flush()
            assert not dialog.isVisible() and dialog.result() == QDialog.Rejected
            assert s.value("theme") == "light", "cancel persisted theme"
            assert app.property("theme_mode") == "light" and s.allKeys() == ["theme"]
            write.assert_not_called()
            dialog.deleteLater()

            dialog = SettingsDialog()
            dialog.show()
            flush()
            assert dialog._item("save").property("primary")
            QTest.keyClick(dialog._view, Qt.Key_Return)
            assert dialog.result() == QDialog.Accepted and s.contains("image_format")
            dialog.deleteLater()


def message_dialogs():
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QPlainTextEdit
    from ui import ask_confirmation, MessageDialog

    with patch("ui.motion.motion_enabled", return_value=False):
        dialog = MessageDialog(None, "退出截图", "未保存的标注将丢失。", checkbox_text="不再提醒",
                               confirm_text="丢弃标注", destructive=True)
        dialog.show()
        flush()
        assert dialog.windowOpacity() == 1 and dialog.windowFlags() & Qt.WindowStaysOnTopHint
        assert dialog.findChild(QPlainTextEdit) is None
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        assert buttons["丢弃标注"].property("class") == "destructive"
        assert buttons["取消"].isDefault() and buttons["取消"].hasFocus()
        QTest.keyClick(app.focusWidget(), Qt.Key_Return)
        assert not dialog.isVisible() and dialog.result() == QDialog.Rejected
        dialog.deleteLater()

    QTimer.singleShot(0, lambda: QTest.keyClick(app.activeModalWidget(), Qt.Key_Enter))
    assert not ask_confirmation(None, "确认操作", "未保存的标注将丢失。", confirm_text="丢弃", destructive=True)
    failures = "\n".join(f"{'folder/' * 20}{i}.pdf 无法读取" for i in range(60))
    dialog = MessageDialog(None, "部分文件已跳过", failures)
    dialog.show()
    for mode in ("dark", "light"):
        apply_theme(app, mode)
        flush()
        details = dialog.findChild(QPlainTextEdit)
        assert dialog.height() < 440 and dialog.width() <= 640 and details.isReadOnly()
        assert details.toPlainText() == failures and details.verticalScrollBar().maximum() > 0
        assert not details.horizontalScrollBar().maximum()
        details.verticalScrollBar().setValue(details.verticalScrollBar().maximum())
        assert dialog.findChild(QPushButton).isVisible()
    dialog.close()
    dialog.deleteLater()


def real_ocr():
    pm = QPixmap(601, 180)
    pm.fill(QColor(T.LIGHT["background"]))
    with QPainter(pm) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.setFont(QFont("Arial", 26))
        painter.drawText(20, 60, "GridStruct 123")
        painter.drawText(20, 120, "Hello World")
    with patch("requests.sessions.Session.request", side_effect=AssertionError("network access during OCR")):
        result = OCREngine().recognize(pm)
    assert [r.text for r in result] == ["GridStruct 123", "Hello World"], [r.text for r in result]


def all_tools():
    from annotate import TOOL_CLASSES
    for name in TOOL_CLASSES:
        if name == "text":
            continue  # text_undo 通过实际键盘事件覆盖。
        c = AnnotationCanvas(sample(640, 300))
        c.set_tool_by_id(name)
        tool = c._tool
        tool.on_press(c.scene(), QPointF(40, 40), c._undo)
        tool.on_move(QPointF(160, 100))
        tool.on_release(QPointF(160, 100), c._undo)
        if name == "polyline":
            tool.on_press(c.scene(), QPointF(160, 100), c._undo)
            tool.on_right_press(QPointF(160, 100), c._undo)
        rendered = c.render_to_pixmap()
        assert not rendered.isNull()
        if name != "eraser":
            assert c._undo.count() == 1, name
            c.undo()
            assert len(c.scene().items()) == 1, name
            c.redo()
            assert len([item for item in c.scene().items() if item.parentItem() is None]) == 2, name
        c.deleteLater()
        flush()


def eraser_removes_marks():
    """橡皮擦碰到哪条删哪条，原图像素不变，松开一次可撤销。"""
    c = AnnotationCanvas(sample(640, 300))
    before = c.render_to_pixmap().toImage()
    c.set_tool_by_id("pencil")
    for y in (60, 200):
        c._tool.on_press(c.scene(), QPointF(40, y), c._undo)
        c._tool.on_move(QPointF(300, y))
        c._tool.on_release(QPointF(300, y), c._undo)
    marks = [item for item in c.scene().items() if hasattr(item, "style_keys")]
    assert len(marks) == 2
    c.set_tool_by_id("eraser")
    c._tool.on_press(c.scene(), QPointF(150, 20), c._undo)
    c._tool.on_move(QPointF(150, 100))
    assert sum(item.isVisible() for item in marks) == 1, "拖动时被擦到的标注没有先隐藏"
    c._tool.on_release(QPointF(150, 100), c._undo)
    left = [item for item in c.scene().items() if hasattr(item, "style_keys")]
    assert len(left) == 1
    assert c._undo.count() == 3
    c.set_tool_by_id("eraser")
    c._tool.on_press(c.scene(), QPointF(500, 280), c._undo)
    c._tool.on_release(QPointF(500, 280), c._undo)
    assert c._undo.count() == 3, "没擦到东西也进了撤销栈"
    c.undo()
    assert len([item for item in c.scene().items() if hasattr(item, "style_keys")]) == 2
    c.undo()
    c.undo()
    assert c.render_to_pixmap().toImage() == before, "撤销全部后原图被改动"
    c.deleteLater()
    flush()


def empty_shapes():
    for name in ("rect", "ellipse"):
        c = AnnotationCanvas(sample())
        c.set_tool_by_id(name)
        c._tool.on_press(c.scene(), QPointF(20, 20), c._undo)
        c._tool.on_release(QPointF(20, 20), c._undo)
        assert c._undo.count() == 0 and len(c.scene().items()) == 1, name
        c.deleteLater()


def scroll_sampling():
    from capture import LongShotFlow
    from capture.longshot import LongShotBar
    from PySide6.QtCore import QObject, Signal
    flow = LongShotFlow(app, lambda pm: None)
    flow._bar = LongShotBar()
    flow._bar.move(1000, 1000)
    flow._screen_region = QRect(0, 0, 400, 400)
    before, after = sample(200, 200), sample(200, 200)
    after.fill(QColor(T.LIGHT["foreground"]))
    flow._last_frame = before
    flow._toggle_capture()
    def append_frame(frame):
        flow._last_frame = frame
        return True
    with patch.object(flow, "_grab", side_effect=[before, after, after]) as grab, \
         patch.object(flow, "_append_frame", side_effect=append_frame) as append, \
         patch.object(flow._manager, "cursor_position", return_value=QPoint(100, 100)):
        flow._on_wheel(-120)
        timer_id = flow._sample_timer.timerId()
        for _ in range(10):
            flow._on_wheel(-120)
            assert flow._sample_timer.timerId() == timer_id, "continuous wheel postponed capture"
        assert grab.call_count == 0, "capture ran inside wheel handler"
        flow._sample_frame()
        assert append.call_count == 0, "unchanged frame appended"
        flow._sample_frame()
        assert append.call_count == 1, "intermediate changed frame lost"
        flow._sample_frame()
        assert append.call_count == 1, "duplicate frame appended"
    class Source(QObject):
        wheel = Signal(int)
    source = Source()
    source.wheel.connect(flow._on_wheel, Qt.QueuedConnection)
    source.wheel.emit(-120)
    flow._cleanup()
    flush()
    assert not flow._sample_timer.isActive(), "stale wheel restarted finished session"
    flow.deleteLater()
    result = []
    flow = LongShotFlow(app, result.append)
    flow._bar = LongShotBar()
    white = QPixmap(200, 200)
    white.fill(QColor(T.LIGHT["background"]))
    flow._last_frame = white
    flow._stitcher.feed(white)
    flow._toggle_capture()
    with patch.object(flow, "_grab", return_value=white):
        flow._finish()
        assert not result, "finish delivered before returning to the event loop"
        flush()
    assert result[0].height() == 200, "finish appended unchanged blank frame"
    assert not flow._stitcher.feed(white), "blank repeated frame appended"
    flow.deleteLater()


def screenshot_lifecycle():
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    flow = ScreenshotFlow(app)
    source = sample(800, 600)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(-800, 0, 800, 600), source, QPoint(-800, 0))])
    copied = []
    clipboard = SimpleNamespace(setPixmap=lambda pixmap: copied.append(QPixmap(pixmap)))
    with patch("capture.flow.capture_virtual_desktop", return_value=shot), \
         patch("capture.flow.QApplication.clipboard", return_value=clipboard):
        for _ in range(3):
            flow.start()
            flow._win._sel = QRect(-760, 50, 300, 200)
            flow._win.confirm()
            window = flow._ann
            assert window._canvas.viewport().mapToGlobal(QPoint()) == QPoint(-760, 50)
            window._on_action("confirm")
            flush()
            assert (copied[-1].toImage().convertToFormat(QImage.Format_RGBA8888)
                    == source.copy(40, 50, 300, 200).toImage().convertToFormat(QImage.Format_RGBA8888))
            assert flow._ann is None and flow._win is None
        flow.start()
        flow._win._sel = QRect(-760, 50, 300, 200)
        QTest.keyClick(flow._win._windows[0], Qt.Key_Return)
        flush()
        assert flow._ann is None and flow._win is None, "Enter did not complete capture"
        flow.start()
        flow._win.cancelled.emit()
        flush()
        assert flow._win is None
        flow.start()
        flow._win._windows[0].close()
        flush()
        assert flow._win is None, "window-manager close left capture session active"
        flow.start()
        flow._win._sel = QRect(-760, 50, 300, 200)
        flow._win.confirm()
        flow._ann.close()
        flush()
        assert flow._ann is None, "window-manager close left annotation session active"
    flow.deleteLater()


def frozen_overlay_escape():
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    from PySide6.QtGui import QUndoCommand

    flow = ScreenshotFlow(app)
    source = sample(800, 600)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(0, 0, 800, 600), source, QPoint())])
    settings = get_settings()
    previous_confirm = settings.value("capture/confirm_exit")
    settings.setValue("capture/confirm_exit", True)

    def open_annotation():
        flow.start()
        flow._win._sel = QRect(30, 30, 300, 200)
        flow._win.confirm()
        flush()
        assert flow._win._frozen and flow._ann is not None
        return flow._ann

    def escape_from_overlay():
        # 点击选区外后焦点会回到冻结遮罩，不能只验证标注窗口自身的 Esc。
        overlay = flow._win._windows[0]
        overlay.activateWindow()
        overlay.setFocus()
        flush()
        assert overlay.hasFocus()
        QTest.keyClick(overlay, Qt.Key_Escape)
        flush()

    try:
        with patch("capture.flow.capture_virtual_desktop", return_value=shot), \
             patch("annotate.window.MessageDialog") as dialog:
            open_annotation()
            escape_from_overlay()
            assert flow._win is None and flow._ann is None and not dialog.called

            window = open_annotation()
            window._canvas._undo.push(QUndoCommand("unsaved mark"))
            dialog.return_value.exec.return_value = QDialog.Rejected
            escape_from_overlay()
            assert dialog.call_count == 1 and flow._ann is window and flow._win._frozen
            dialog.return_value.exec.return_value = QDialog.Accepted
            dialog.return_value.checkbox.isChecked.return_value = False
            escape_from_overlay()
            assert dialog.call_count == 2 and flow._win is None and flow._ann is None

            for tool_id in ("text", "polyline"):
                window = open_annotation()
                window.select_tool(tool_id)
                canvas = window._canvas
                canvas._tool.on_press(canvas.scene(), QPointF(20, 20), canvas._undo)
                if tool_id == "text":
                    canvas._tool._item.setPlainText("pending text")
                else:
                    canvas._tool.on_press(canvas.scene(), QPointF(90, 70), canvas._undo)
                dialog.reset_mock()
                dialog.return_value.exec.return_value = QDialog.Rejected
                if tool_id == "text":
                    # 同 PixPin：输入中的 Esc 也是关闭，不能被文字框吃掉只结束编辑。
                    canvas._tool._item.setFocus()
                    QTest.keyClick(canvas.viewport(), Qt.Key_Escape)
                    flush()
                else:
                    escape_from_overlay()
                # 一次 Esc 就进入退出确认；正在编辑的内容先提交，取消确认后仍在。
                assert flow._ann is window and canvas._tool._item is None and dialog.call_count == 1
                assert not canvas._undo.isClean(), f"{tool_id}: Escape discarded the edit"
                dialog.return_value.exec.return_value = QDialog.Accepted
                escape_from_overlay()
                assert flow._win is None and flow._ann is None

            settings.setValue("capture/confirm_exit", False)
            window = open_annotation()
            window._canvas._undo.push(QUndoCommand("unsaved mark"))
            dialog.reset_mock()
            escape_from_overlay()
            assert not dialog.called and flow._win is None and flow._ann is None, "不再提醒 ignored"
    finally:
        flow.cancel()
        flow.deleteLater()
        if previous_confirm is None:
            settings.remove("capture/confirm_exit")
        else:
            settings.setValue("capture/confirm_exit", previous_confirm)
        flush()


def pin_missing_fields():
    import json
    import pin
    from pin import data_directory
    directory = data_directory() / "pins"
    session = directory / "session.json"
    directory.mkdir(parents=True, exist_ok=True)
    state = {"id": "a" * 32, "kind": "text", "text": "recovery sample", "x": 0, "y": 0,
             "scale": 1.0, "opacity": 1.0, "topmost": False, "click_through": False}

    def close_restored():
        for window in list(pin._open_pins):
            window._allow_close = True
            window.close()
        QTest.qWait(180)
        flush()

    try:
        with patch("pin.ask_confirmation", return_value=False) as ask:
            for missing in ("topmost", "click_through"):
                session.write_text(json.dumps({"version": 1, "pins": [{k: v for k, v in state.items() if k != missing}]}))
                assert not pin.restore_pins() and ask.called, f"missing {missing} accepted"
                assert not pin._restoring and pin._restore_failed
                pin._restore_failed = False
            # 旧会话只缺 locked 仍要恢复。
            session.write_text(json.dumps({"version": 1, "pins": [state]}))
            ask.reset_mock()
            assert pin.restore_pins() and not ask.called
        restored = next(w for w in pin._open_pins if w.pin_id == state["id"])
        assert not restored._locked
        close_restored()

        # 混合正常、缺图和缺字段记录：正常贴图恢复，坏记录隔离，原会话完整备份。
        good = {**state, "id": "b" * 32, "text": "good pin"}
        no_image = {**state, "id": "c" * 32, "kind": "image", "dpr": 1.0}
        broken = {k: v for k, v in {**state, "id": "d" * 32}.items() if k != "opacity"}
        original = json.dumps({"version": 1, "pins": [good, no_image, broken]})
        for choice in (False, True):
            for old in directory.glob("session-backup-*.json"):
                old.unlink()
            session.write_text(original)
            with patch("pin.ask_confirmation", return_value=choice) as ask, patch("pin.logging.warning") as log:
                assert not pin.restore_pins()
            message = ask.call_args.args[2]
            assert "贴图记录有 2 处未能恢复" in message and "保留备份并继续" in message, message
            assert "opacity" not in message and no_image["id"] not in message
            assert "图片缺失" in log.call_args.args[1] and "opacity" in log.call_args.args[1]
            assert [w.pin_id for w in pin._open_pins] == [good["id"]]
            backups = list(directory.glob("session-backup-*.json"))
            assert len(backups) == 1 and backups[0].read_text() == original
            assert pin._restore_failed is not choice
            QTest.qWait(350)
            saved = json.loads(session.read_text())
            if choice:
                assert [p["id"] for p in saved["pins"]] == [good["id"]], "continue did not resume autosave"
            else:
                assert session.read_text() == original, "paused restore overwrote session"
            pin._restore_failed = False
            close_restored()
    finally:
        session.unlink()
        for old in directory.glob("session-backup-*.json"):
            old.unlink()
        pin._restore_failed = False


def pin_lifecycle():
    from pin import show_pin, _open_pins
    count = len(_open_pins)
    w = show_pin(sample())
    assert len(_open_pins) == count + 1
    w._allow_close = True
    w.close()
    QTest.qWait(180)
    flush()
    assert len(_open_pins) == count, "closed pin remains retained"


def longshot_lifecycle():
    from capture import LongShotFlow, DesktopCapture, ScreenFrame
    result = []
    flow = LongShotFlow(app, result.append)
    source = sample(800, 600)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(-800, 0, 800, 600), source, QPoint(-800, 0))])
    with patch("capture.longshot.capture_virtual_desktop", return_value=shot), \
         patch("capture.wheelhook.WheelHook.start", return_value=True), \
         patch.object(flow, "_grab", side_effect=AssertionError("first frame captured overlay")):
        flow.start()
        overlay = flow._win
        flow.start()
        assert flow._win is overlay, "duplicate longshot session"
        flow._win._sel = QRect(-780, 30, 300, 200)
        QTest.keyClick(flow._win._windows[0], Qt.Key_Return)
        assert flow._last_frame.toImage() == source.copy(20, 30, 300, 200).toImage()
        flow._toggle_capture()
        flow._sample_timer.start()
        flow._bar.close()
        flush()
        assert flow._bar is None and flow._hook is None and not flow._sample_timer.isActive()
        flow.start()
        flow._win._sel = QRect(-780, 30, 300, 200)
        QTest.keyClick(flow._win._windows[0], Qt.Key_Return)
        assert not flow._bar._finish_button.isEnabled()
        flow._finish()
        assert not result, "unstarted longshot delivered a result"
        flow._toggle_capture()
        flow._finish()
        flush()
        assert len(result) == 1 and result[0].size() == source.copy(20, 30, 300, 200).size()
    flow.deleteLater()


def save_failure():
    from annotate import AnnotationWindow
    w = AnnotationWindow(sample(), QPoint())
    app.clipboard().setText("preserve")
    with TemporaryDirectory() as folder:
        missing = str(Path(folder) / "missing" / "shot.png")
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(missing, "PNG (*.png)")), \
             patch("export.image.show_message") as warning:
            w.trigger_action("save")
            assert warning.call_count == 1
            assert app.clipboard().text() == "preserve"
    w.close()
    w.deleteLater()


def toolbar_stability():
    from annotate import AnnotationWindow
    geo = app.primaryScreen().availableGeometry()
    # 右缘宽面板和上下换侧的临界位置，能发现只测屏幕上下两端遗漏的主条跳位。
    positions = (QPoint(geo.left() + 250, geo.top() + 40),
                 QPoint(geo.left() + 250, geo.bottom() - 120),
                 QPoint(geo.right() - 249, geo.top() + 300),
                 QPoint(geo.left() + 300, geo.bottom() - 194))
    for pos in positions:
        w = AnnotationWindow(sample(200, 100), pos)
        w.show()
        flush()
        spots = set()
        for tool in ("rect", "text", "arrow", "serial", "pencil", "mosaic", "eraser", "line", "rect"):
            w.select_tool(tool)
            flush()
            w._toolbar._slide.stop()
            w._position_toolbar()
            flush()
            bar = w._toolbar._button_row
            spots.add(w._toolbar._buttons["geo"].mapToGlobal(QPoint()).toTuple())
            options = w._toolbar._options
            right_margin = w._toolbar._root_layout.contentsMargins().right()
            if (not options.isHidden()
                    and bar.mapToGlobal(QPoint()).x() + options.width() + right_margin - 1 <= geo.right()):
                # 连同窗口右侧留白都放得下时，二级面板贴主条左缘；宽面板之后不能残留上一次的左移。
                assert options.mapToGlobal(QPoint()).x() == bar.mapToGlobal(QPoint()).x(), (tool, pos)
            if not options.isHidden() and bar.mapToGlobal(QPoint()).y() < w.y():
                # 主条在选区上方时，二级面板应在主条上方，不能盖住截图。
                assert not QRect(options.mapToGlobal(QPoint()), options.size()).intersects(w.geometry()), (tool, pos)
        assert len(spots) == 1, f"toolbar buttons moved: {spots}"
        assert geo.contains(w._toolbar.geometry()), (w._toolbar.geometry(), geo)
        w.close()
        w.deleteLater()
    flush()


def exit_confirmation():
    from annotate import AnnotationWindow
    from PySide6.QtGui import QUndoCommand
    settings = get_settings()
    with patch("annotate.window.MessageDialog") as dialog:
        # 新配置默认允许直接退出，即使有未保存的标注。
        settings.remove("capture/confirm_exit")
        w = AnnotationWindow(sample(), QPoint())
        w._canvas._undo.push(QUndoCommand("mark"))
        w.trigger_action("cancel")
        assert not dialog.called and w._ended
        settings.setValue("capture/confirm_exit", True)
        # 没有标注时直接退出，不打断。
        w = AnnotationWindow(sample(), QPoint())
        w.trigger_action("cancel")
        assert not dialog.called and w._ended
        # 有未保存的标注时确认；勾选不再提醒后记住。
        w = AnnotationWindow(sample(), QPoint())
        w._canvas._undo.push(QUndoCommand("mark"))
        dialog.return_value.exec.return_value = QDialog.Accepted
        dialog.return_value.checkbox.isChecked.return_value = True
        w.trigger_action("cancel")
        assert dialog.call_count == 1 and w._ended
        assert dialog.call_args.kwargs["destructive"] is True
        assert not settings.value("capture/confirm_exit", True, type=bool)
        w = AnnotationWindow(sample(), QPoint())
        w._canvas._undo.push(QUndoCommand("mark"))
        w.trigger_action("cancel")
        assert dialog.call_count == 1 and w._ended, "不再提醒 ignored"
    settings.remove("capture/confirm_exit")
    flush()


def hotkey_settings():
    from tray import HOTKEY_DEFAULTS, parse_hotkey
    assert parse_hotkey("Ctrl+1") == (0x2, 0x31)
    assert parse_hotkey("Ctrl+Alt+S") == (0x2 | 0x1, 0x53)
    assert parse_hotkey("F1") == (0, 0x70) and parse_hotkey("Print") == (0, 0x2C)
    for bad in ("S", "Shift+S", "Ctrl+Alt+Space", ""):
        try:
            parse_hotkey(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} accepted")
    with TemporaryDirectory() as folder:
        s = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.dialog.get_settings", return_value=s), \
             patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
             patch("settings.dialog._write_autostart") as autostart, patch("settings.dialog.show_message") as warning:
            # 新组合被占用：设置窗口不关，配置保持原值。
            dialog = SettingsDialog(apply_hotkeys=lambda texts: "占用")
            dialog._hotkeys["screenshot"].setKeySequence("Ctrl+Shift+A")
            dialog._autostart.setChecked(True)
            dialog._save()
            assert warning.called and dialog.result() == 0 and s.value("hotkey/screenshot") is None
            assert not autostart.called, "热键冲突不能提前写入自启设置"
            applied = []
            dialog._apply_hotkeys = lambda texts: applied.append(dict(texts))
            autostart.side_effect = OSError("denied")
            dialog._save()
            assert applied == [{"screenshot": "Ctrl+Shift+A", "document": "", "selection": "Alt+T", "pin": "Alt+2"}, HOTKEY_DEFAULTS]
            assert "longshot" not in dialog._hotkeys, "长截图只在截图工具条里，不该有全局热键"
            assert s.value("hotkey/screenshot") is None
            autostart.side_effect = None
            applied = []
            dialog._apply_hotkeys = lambda texts: applied.append(texts)
            # 识别文档的热键可选：空着合法，设了也不能和截图撞。
            assert dialog._check_hotkeys()
            dialog._hotkeys["document"].setKeySequence("Ctrl+Shift+A")
            assert not dialog._check_hotkeys() and dialog._root.property("hotkeyError")
            dialog._hotkeys["document"].setKeySequence("Ctrl+Alt+D")
            dialog._save()
            assert applied == [{"screenshot": "Ctrl+Shift+A", "document": "Ctrl+Alt+D", "selection": "Alt+T", "pin": "Alt+2"}]
            assert s.value("hotkey/screenshot") == "Ctrl+Shift+A"
            assert s.value("hotkey/document") == "Ctrl+Alt+D"
            dialog._hotkeys["document"].clear()
            assert dialog._check_hotkeys()
            applied.clear()
            dialog._save()
            assert applied == [{"screenshot": "Ctrl+Shift+A", "document": "", "selection": "Alt+T", "pin": "Alt+2"}]
            dialog.deleteLater()
            if sys.platform == "win32":
                applied.clear()
                autostart.side_effect = OSError("synthetic registry failure")
                dialog = SettingsDialog(apply_hotkeys=lambda texts: applied.append(texts))
                dialog._hotkeys["screenshot"].setKeySequence("Ctrl+Shift+B")
                dialog._save()
                assert applied == [{"screenshot": "Ctrl+Shift+B", "document": "", "selection": "Alt+T", "pin": "Alt+2"},
                                   {"screenshot": "Ctrl+Shift+A", "document": "", "selection": "Alt+T", "pin": "Alt+2"}]
                assert dialog.result() == 0 and s.value("hotkey/screenshot") == "Ctrl+Shift+A"
                dialog.deleteLater()


def capture_settings_defaults():
    from capture import DesktopCapture, ScreenFrame, ScreenShotWindow
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(0, 0, 240, 160), sample(), QPoint())])
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)), \
         patch("settings.dialog._read_autostart", return_value=None), patch("settings.dialog._write_autostart"):
        # 空便携配置不会触发从本机注册表的首次迁移。
        Path(folder, "settings.ini").touch()
        for saved in (False, True):
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            assert dialog._guides.isChecked() == saved and dialog._confirm_exit.isChecked() == saved
            assert dialog._snap_only.isChecked() == saved and dialog._same_color.isChecked() != saved
            assert dialog._hotkey_texts()["screenshot"] == ("Ctrl+Alt+S" if saved else "Ctrl+1")
            overlay = ScreenShotWindow(shot)
            assert overlay._guides == saved and overlay._snap._only_window == saved
            overlay.close()
            overlay.deleteLater()
            if saved:
                dialog._reset_hotkeys()
                assert dialog._hotkey_texts()["screenshot"] == "Alt+1"
                assert get_settings().value("hotkey/screenshot") == "Ctrl+Alt+S"
            else:
                # 模拟旧版本已保存的设置，重开时应保留每一项。
                dialog._guides.setChecked(True)
                dialog._confirm_exit.setChecked(True)
                dialog._snap_only.setChecked(True)
                dialog._same_color.setChecked(False)
                dialog._hotkeys["screenshot"].setKeySequence("Ctrl+Alt+S")
            dialog._save()
            dialog.deleteLater()
        assert get_settings().value("hotkey/screenshot") == "Alt+1"


def saved_settings():
    import settings.dialog as settings_module
    with TemporaryDirectory() as folder:
        s = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        s.setValue("theme", "light")
        with patch("settings.dialog.get_settings", return_value=s), \
             patch("settings.dialog._write_autostart") as autostart:
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
            dialog._img_fmt.setCurrentIndex(dialog._img_fmt.findData("jpg"))
            dialog._save()
            assert s.value("theme") == "dark" and s.value("image_format") == "jpg"
            assert app.property("theme_mode") == "dark"
            if sys.platform == "win32":
                assert autostart.call_count == 1
                cmd = settings_module._autostart_command()
                assert "pythonw.exe" in cmd and str(Path(__file__).resolve().parents[1] / "main.py") in cmd
            dialog.deleteLater()
        from annotate import AnnotationWindow
        w = AnnotationWindow(sample(), QPoint())
        destination = str(Path(folder) / "saved.jpg")
        with patch("export.image.get_settings", return_value=s), \
             patch("export.image.QFileDialog.getSaveFileName", return_value=(destination, "JPG (*.jpg)")) as choose:
            app.clipboard().setText("preserve")
            w.trigger_action("save")
            assert app.clipboard().text() == "preserve", "save replaced clipboard"
            assert re.search(r"GridStruct-V2_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d\.jpg$", choose.call_args.args[2])
            assert not QImage(destination).isNull()
            action = next(button for button in app.allWidgets()
                          if isinstance(button, QPushButton) and button.text() == "复制路径" and button.isVisible())
            assert action.window().windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert action.window().testAttribute(Qt.WA_ShowWithoutActivating)
            action.click()
            assert app.clipboard().text() == destination
        w.close()
        w.deleteLater()


def canvas_mouse_events():
    from annotate import AnnotationWindow
    from pin import _open_pins
    w = AnnotationWindow(sample(640, 320), QPoint())
    w.show()
    flush()
    c = w._canvas
    for name in ("rect", "ellipse", "arrow", "line", "pencil", "highlight", "mosaic", "serial"):
        w._on_tool(name)
        p1, p2 = c.mapFromScene(QPointF(30, 30)), c.mapFromScene(QPointF(120, 90))
        QTest.mouseMove(c.viewport(), p1)
        QTest.mousePress(c.viewport(), Qt.LeftButton, pos=p1)
        move = QMouseEvent(QEvent.MouseMove, QPointF(p2), QPointF(c.viewport().mapToGlobal(p2)),
                           Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(c.viewport(), move)
        QTest.mouseRelease(c.viewport(), Qt.LeftButton, pos=p2)
        assert not errors, errors
        c.undo()
    count = len(_open_pins)
    w._on_action("pin")
    assert len(_open_pins) == count + 1 and not w.isVisible()
    _open_pins[-1]._allow_close = True
    _open_pins[-1].close()
    w.deleteLater()


def capture_loupe_leave():
    # 鼠标移到工具条上时遮罩收不到移动事件，放大镜不能卡在工具条边缘。
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    flow = ScreenshotFlow(app)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(0, 0, 800, 600), sample(800, 600), QPoint())])
    with patch("capture.flow.capture_virtual_desktop", return_value=shot):
        flow.start()
        flush()
        overlay = flow._win._windows[0]
        overlay.loupe.pick(QPoint(100, 100), QPoint(100, 100))
        assert overlay.loupe.isVisible()
        QApplication.sendEvent(overlay, QEvent(QEvent.Leave))
        assert not overlay.loupe.isVisible(), "capture loupe stayed after pointer left the overlay"
        # 回到遮罩的真实移动事件必须重新显示放大镜，不能只验证手动 pick。
        position = QPointF(120, 100)
        move = QMouseEvent(QEvent.MouseMove, position, position,
                           Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        QApplication.sendEvent(overlay, move)
        assert overlay.loupe.isVisible(), "capture loupe did not return with pointer"
        previous_format = overlay.loupe._format
        # QTest.keyClick 对修饰键会合成额外按键，直接发送一次按下/松开。
        QApplication.sendEvent(overlay, QKeyEvent(QEvent.KeyPress, Qt.Key_Shift, Qt.ShiftModifier))
        QApplication.sendEvent(overlay, QKeyEvent(QEvent.KeyRelease, Qt.Key_Shift, Qt.NoModifier))
        assert overlay.loupe._format != previous_format
        QTest.keyClick(overlay, Qt.Key_C)
        assert app.clipboard().text() == overlay.loupe.color_text
        assert flow._win is None, "copying the color must end capture"
        flush()
    flow.deleteLater()


def toolbar_keyboard_redo():
    from annotate import AnnotationWindow
    window = AnnotationWindow(sample(640, 320), QPoint())
    window.show()
    window.select_tool("rect")
    flush()
    canvas, toolbar = window._canvas, window._toolbar
    assert "undo" in toolbar._buttons
    assert not {"redo", "more", "pipette", "magnifier"}.intersection(toolbar._buttons)
    assert "Ctrl+Y" in toolbar._buttons["undo"].toolTip()
    canvas._tool.on_press(canvas.scene(), QPointF(30, 30), canvas._undo)
    canvas._tool.on_release(QPointF(170, 90), canvas._undo)
    assert canvas._undo.index() == 1
    # 撤销按钮是唯一历史按钮；键盘重做仍须走窗口的事件分发。
    QTest.mouseClick(toolbar._buttons["undo"], Qt.LeftButton)
    assert canvas._undo.index() == 0 and canvas._undo.canRedo()
    QTest.keyClick(canvas.viewport(), Qt.Key_Y, Qt.ControlModifier)
    assert canvas._undo.index() == 1 and not canvas._undo.canRedo()
    QTest.keyClick(canvas.viewport(), Qt.Key_Z, Qt.ControlModifier)
    assert canvas._undo.index() == 0
    QTest.keyClick(toolbar, Qt.Key_Y, Qt.ControlModifier)
    assert canvas._undo.index() == 1
    canvas._undo.setClean()
    window.close()
    flush()


def toolbar_group_shortcuts():
    from capture import DesktopCapture, ScreenFrame, ScreenshotFlow

    flow = ScreenshotFlow(app)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(0, 0, 640, 320), sample(640, 320), QPoint())])
    with TemporaryDirectory() as folder, patch("capture.flow.capture_virtual_desktop", return_value=shot):
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        settings.setValue("annotation/geo_tool", "ellipse")
        with patch("annotate.toolbar.get_settings", return_value=settings):
            try:
                flow.start()
                flow._win._sel = QRect(0, 0, 600, 300)
                # 框选时还没有画布，首按必须记住用户上次选的椭圆。
                QTest.keyClick(flow._win._windows[0], Qt.Key_1, Qt.ShiftModifier)
                window = flow._ann
                canvas, panel = window._canvas, window._toolbar
                assert canvas.tool_id == "ellipse"
                groups = (("geo", ("rect", "ellipse")), ("pen", ("pencil", "highlight")),
                          ("lines", ("arrow", "line", "polyline")), ("text", ("text",)),
                          ("serial", ("serial",)), ("mosaic", ("mosaic",)), ("eraser", ("eraser",)))
                for number, (group, members) in enumerate(groups, 1):
                    key = Qt.Key(Qt.Key_0 + number)
                    for tool in (*members, members[0]):
                        QTest.keyClick(canvas.viewport(), key, Qt.ShiftModifier)
                        assert canvas.tool_id == panel.selected_tool() == tool, (number, tool, canvas.tool_id)
                        assert f"Shift+{number}" in panel._buttons[group].toolTip()
                    if len(members) > 1:
                        actions = panel._carets[number - 1].menu().actions()
                        assert all(f"Shift+{number}" in action.text() for action in actions)
                # 菜单和快捷键共用所选成员；切走再回来先选回折线，再按才轮到箭头。
                panel._carets[2].menu().actions()[2].trigger()
                QTest.keyClick(panel, Qt.Key_5, Qt.ShiftModifier)
                QTest.keyClick(panel, Qt.Key_NumberSign, Qt.ShiftModifier)
                assert canvas.tool_id == "polyline"
                QTest.keyClick(panel, Qt.Key_3, Qt.ShiftModifier)
                assert canvas.tool_id == "arrow"
                for key in (Qt.Key_8, Qt.Key_9):
                    QTest.keyClick(canvas.viewport(), key, Qt.ShiftModifier)
                    assert canvas.tool_id == "arrow"
                # Windows 键盘布局可能给数字键不同字符，优先采用物理数字键对应的虚拟键码。
                event = QKeyEvent(QEvent.KeyPress, Qt.Key_Ampersand, Qt.ShiftModifier, 0, 0x32, 0, "&")
                QApplication.sendEvent(canvas.viewport(), event)
                assert canvas.tool_id == "pencil"
                QTest.keyClick(canvas.viewport(), Qt.Key_4, Qt.ShiftModifier)
                QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=canvas.mapFromScene(QPointF(40, 40)))
                QTest.keyClick(canvas.viewport(), Qt.Key_Exclam, Qt.ShiftModifier)
                assert canvas.tool_id == "text" and canvas.scene().focusItem().toPlainText() == "!"
            finally:
                flow.cancel()
                flow.deleteLater()
                flush()


def drawing_interaction():
    from annotate import AnnotationWindow
    from PySide6.QtWidgets import QToolButton, QSpinBox

    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        window = AnnotationWindow(sample(640, 320), QPoint())
        window.show()
        canvas = window._canvas
        flush()

        def stroke(start, end, double_click=False):
            p1, p2 = canvas.mapFromScene(QPointF(*start)), canvas.mapFromScene(QPointF(*end))
            if double_click:
                QTest.mouseDClick(canvas.viewport(), Qt.LeftButton, pos=p1)
            else:
                QTest.mousePress(canvas.viewport(), Qt.LeftButton, pos=p1)
            move = QMouseEvent(QEvent.MouseMove, QPointF(p2), QPointF(canvas.viewport().mapToGlobal(p2)),
                               Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            QApplication.sendEvent(canvas.viewport(), move)
            QTest.mouseRelease(canvas.viewport(), Qt.LeftButton, pos=p2)
            flush()

        for name in ("pencil", "highlight", "mosaic"):
            window.select_tool(name)
            if name == "mosaic":
                canvas.update_style("mosaic_shape", "brush")
            before = canvas._undo.count()
            stroke((60, 60), (200, 60))
            stroke((120, 60), (210, 100))
            assert canvas._undo.count() == before + 2, f"{name} 第二笔移动了已有标注"
            stroke((120, 60), (240, 120), double_click=True)
            assert canvas._undo.count() == before + 3, f"{name} 快速第二笔被双击事件吞掉"
            assert canvas.selection_count == 0
            position = canvas.mapFromScene(QPointF(170, 60))
            QTest.mouseClick(canvas.viewport(), Qt.LeftButton, Qt.ControlModifier, pos=position)
            flush()
            assert canvas.selection_count == 1
            original = canvas.styles[name].width
            selected = canvas._selected_marks()[0]
            if name != "mosaic":
                canvas.update_style("width", original + 3)
                assert selected.style.width == original + 3 and canvas.styles[name].width == original
            # 落下一笔即退出对象编辑，仍用工具原来的默认样式。
            before = canvas._undo.count()
            stroke((80, 200), (260, 220))
            assert canvas.tool_id == name and canvas.selection_count == 0 and canvas._undo.count() == before + 1
            assert canvas.styles[name].width == original
            # 每种工具独立验收，避免命中此前工具留下的重叠笔迹。
            while canvas._undo.canUndo():
                canvas.undo()
            canvas._undo.clear()

        window.select_tool("rect")
        flush()
        options = window._options
        controls = {b.toolTip(): b for b in options.findChildren(QToolButton)}
        width = next(b for b in options.findChildren(QSpinBox) if b.toolTip() == "粗细")
        row = [controls["当前颜色，点击自定义"], width, controls["椭圆 (Shift+1 循环切换)"], controls["更多选项"]]
        x = [widget.mapTo(options, QPoint()).x() for widget in row]
        assert all(a < b for a, b in zip(x, x[1:])), x
        window._toolbar.activateWindow()
        controls["椭圆 (Shift+1 循环切换)"].setFocus()
        flush()
        QTest.mouseClick(controls["椭圆 (Shift+1 循环切换)"], Qt.LeftButton)
        flush()
        assert canvas.tool_id == "ellipse" and canvas.hasFocus() and app.activeWindow() is window

        window.select_tool("arrow")
        flush()
        swatch = next(button for button in window._options.findChildren(QToolButton)
                      if button.toolTip() == "蓝")
        window._toolbar.activateWindow()
        swatch.setFocus()
        flush()
        QTest.mouseClick(swatch, Qt.LeftButton)
        flush()
        assert canvas.hasFocus() and app.activeWindow() is window, "色块操作未归还画布焦点"
        spin = window._options.findChild(QSpinBox)
        window._toolbar.activateWindow()
        spin.setFocus()
        flush()
        QTest.keyClick(spin, Qt.Key_Return)
        flush()
        assert canvas.hasFocus() and app.activeWindow() is window, "数值提交未归还画布焦点"
        window._toolbar.activateWindow()
        spin.setFocus()
        flush()
        size = next(widget for widget in window._options.findChildren(QSpinBox) if widget is not spin)
        QTest.mouseClick(size, Qt.LeftButton)
        flush()
        assert size.hasFocus(), "数字框切换时抢走了新控件的焦点"
        size.selectAll()
        QTest.keyClicks(size, "28")
        QTest.keyClick(size, Qt.Key_Return)
        flush()
        assert canvas.style.arrow_size == 28 and canvas.hasFocus()
        picker = next(button for button in window._options.findChildren(QToolButton)
                      if button.menu() is not None and button.objectName() != "MoreOptions")
        menu = picker.menu()
        window._toolbar.activateWindow()
        menu.popup(picker.mapToGlobal(QPoint(0, picker.height())))
        flush()
        current = app.focusWidget()
        assert current.objectName() == "PickerItem"
        before = canvas.style.arrow_type
        QTest.keyClick(current, Qt.Key_Down)
        QTest.keyClick(app.focusWidget(), Qt.Key_Return)
        flush()
        assert canvas.style.arrow_type != before and canvas.hasFocus() and not menu.isVisible()
        menu.popup(picker.mapToGlobal(QPoint(0, picker.height())))
        flush()
        before = canvas.style.arrow_type
        QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
        flush()
        assert window.isVisible() and canvas.style.arrow_type == before and canvas.hasFocus()
        canvas.update_style("line_style", "dash")
        remembered = canvas.style.arrow_type
        window.trigger_action("undo")
        assert canvas.hasFocus()
        window._toolbar.set_manual_position(QPoint(100, 100))
        window.close()
        window.deleteLater()
        flush()

        reopened = AnnotationWindow(sample(640, 320), QPoint())
        reopened.select_tool("arrow")
        assert reopened._canvas.style.arrow_type == remembered and reopened._canvas.style.line_style == "dash"
        assert reopened._canvas.selection_count == 0 and reopened._ocr_selected_text == ""
        assert reopened._toolbar.manual_position() is None
        reopened.close()
        reopened.deleteLater()
        flush()


def ocr_copy_text():
    from ocr import OCRResult, OCRResultDialog
    dialog = OCRResultDialog([OCRResult(QRect(), "plain text", 0.99)])
    cursor = dialog.text_pane._text.textCursor()
    cursor.select(QTextCursor.Document)
    dialog.text_pane._text.setTextCursor(cursor)
    # 复制选中交给输入框自带的 Ctrl+C，窗口不再单设按钮。
    dialog.text_pane._text.copy()
    assert app.clipboard().text() == "plain text"
    dialog.text_pane._copy_all()
    assert app.clipboard().text() == "plain text"
    dialog.deleteLater()


def ocr_selection_paint():
    from PySide6.QtWidgets import QGraphicsScene, QGraphicsView
    from PySide6.QtGui import QTextCursor
    from ocr import OCRResult
    plain = QPixmap(240, 60)
    plain.fill(QColor(128, 128, 128))
    scene = QGraphicsScene()
    scene.addPixmap(plain)
    layer = add_text_layer(scene, [OCRResult(QRect(10, 10, 200, 30), "Recognized text", .9)])
    view = QGraphicsView(scene)
    view.setFrameShape(QGraphicsView.NoFrame)
    view.resize(240, 60)
    view.show()
    item = layer.childItems()[0]
    cursor = item.textCursor()
    cursor.select(QTextCursor.Document)
    item.setTextCursor(cursor)
    item.setFocus()
    flush()
    image = view.grab().toImage()
    colors = {image.pixel(x, y) for x in range(12, 200) for y in range(14, 36)}
    # 只叠半透明底色时选区内是均匀色块；重画了识别文字就会出现字形的抗锯齿像素。
    assert len(colors) <= 2, f"selection repainted glyphs: {len(colors)} colors"
    view.close()
    view.deleteLater()


def ocr_confirm_selection():
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    from ocr import OCRResult

    source = sample(800, 600)
    shot = DesktopCapture([ScreenFrame(app.primaryScreen(), QRect(0, 0, 800, 600), source, QPoint())])
    flow = ScreenshotFlow(app)
    with patch("capture.flow.capture_virtual_desktop", return_value=shot):
        for action, select, change_tool in (("confirm", True, False), ("confirm", False, False),
                                            ("copy", True, False), ("confirm", True, True),
                                            ("ctrl-c", True, False), ("ctrl-c", False, False),
                                            ("return", True, False), ("enter", True, False),
                                            ("return", False, False), ("enter", False, False)):
            flow.start()
            flow._win._sel = QRect(30, 30, 300, 200)
            flow._win.confirm()
            window = flow._ann
            window._show_text_layer([OCRResult(QRect(20, 20, 220, 30), "Recognized text 123", .99)])
            flush()
            if select:
                item = window._text_layer.childItems()[0]
                window._canvas.setFocus()
                item.setFocus()
                QTest.keyClick(window._canvas.viewport(), Qt.Key_Home, Qt.ControlModifier)
                for _ in range(10):
                    QTest.keyClick(window._canvas.viewport(), Qt.Key_Right, Qt.ShiftModifier)
                assert "复制选中文字" in window._toolbar._buttons["confirm"].toolTip()
            if change_tool:
                window.select_tool("arrow")
            # 键盘确认也要走真实视口及 ScreenshotFlow 回调，避免只验证按钮而漏掉图片覆盖文字。
            if action == "ctrl-c":
                QTest.keyClick(window._canvas.viewport(), Qt.Key_C, Qt.ControlModifier)
            elif action in ("return", "enter"):
                key = Qt.Key_Return if action == "return" else Qt.Key_Enter
                QTest.keyClick(window._canvas.viewport(), key)
            elif action == "copy":
                window.trigger_action("copy")
            else:
                window._toolbar._buttons[action].click()
            flush()
            mime = app.clipboard().mimeData()
            if action == "ctrl-c" and select:
                # 选字时 Ctrl+C 只复制文字，截图会话继续。
                assert app.clipboard().text() == "Recognized" and not mime.hasImage()
                assert flow._ann is window and window.isVisible(), "Ctrl+C 复制选中文字后不应结束截图"
                window._toolbar._buttons["cancel"].click()
                flush()
            elif select and not change_tool and action != "copy":
                assert app.clipboard().text() == "Recognized" and not mime.hasImage(), f"{action} 覆盖了 OCR 选中文字"
            else:
                assert mime.hasImage(), "普通确认或明确复制图片动作被改成了文字复制"
            assert flow._win is None and flow._ann is None, "确认后截图会话未清理"
    flow.deleteLater()
    flush()


def render_windows():
    from annotate import AnnotationWindow
    from ocr import OCRResult, OCRResultDialog
    from capture.longshot import LongShotBar
    from ui import MessageDialog
    folder = Path(__file__).resolve().parents[1] / ".local-run" / "smoke"
    folder.mkdir(parents=True, exist_ok=True)
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        annotation = AnnotationWindow(sample(640, 320), QPoint(), mode)
        windows = {"annotation": annotation, "toolbar": annotation._toolbar,
                   "settings": SettingsDialog(),
                   "ocr": OCRResultDialog([OCRResult(QRect(0, 0, 40, 20), "合成识别结果 Sample 123", 0.99)]),
                   "pin": PinWindow(sample(400, 200, 2)), "longshot": LongShotBar(),
                   "message": MessageDialog(None, "达到长截图上限", "已达到长截图上限（29000 px），请点击「完成截图」。",
                                            checkbox_text="下次不再提示")}
        for name, window in windows.items():
            window.show()
            flush()
            assert window.grab().save(str(folder / f"{name}-{mode}.png"))
        annotation.select_tool("arrow")
        flush()
        assert annotation._options.grab().save(str(folder / f"options-drawing-{mode}.png"))
        canvas = annotation._canvas
        canvas._tool.on_press(canvas.scene(), QPointF(30, 30), canvas._undo)
        canvas._tool.on_release(QPointF(170, 90), canvas._undo)
        flush()
        assert annotation._options.grab().save(str(folder / f"options-editing-{mode}.png"))
        for window in windows.values():
            if isinstance(window, PinWindow):
                window._allow_close = True
            window.close()
            window.deleteLater()
        flush()


if __name__ == "__main__":
    checks = [toolbar_group_shortcuts, eraser_removes_marks, high_dpi_canvas, ocr_pixels, offline_models, empty_polyline,
              text_undo, serial_undo, remove_undo_order, fresh_mark_color, text_live_style, square_edge, pin_missing_fields,
              pin_geometry, longshot_pixels, cancelled_settings, message_dialogs,
              real_ocr, all_tools, empty_shapes, scroll_sampling, screenshot_lifecycle, frozen_overlay_escape, pin_lifecycle, save_failure,
              longshot_lifecycle, toolbar_stability, exit_confirmation, hotkey_settings, capture_settings_defaults, saved_settings, canvas_mouse_events, capture_loupe_leave, toolbar_keyboard_redo, drawing_interaction, ocr_copy_text, ocr_selection_paint, ocr_confirm_selection, render_windows]
    failures = []
    with TemporaryDirectory() as folder, ExitStack() as isolated:
        directory = Path(folder)
        settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
        settings.setValue("config_version", 1)
        settings.sync()
        # 生产模块已迁到便携配置；验收仍只读写临时目录，不迁移用户注册表。
        isolated.enter_context(patch("settings.storage.data_directory", return_value=directory))
        isolated.enter_context(patch("pin.data_directory", return_value=directory))
        isolated.enter_context(patch("settings.dialog._read_autostart", return_value=False))
        try:
            for check in checks:
                errors.clear()
                try:
                    check()
                    flush()
                    assert not errors, errors
                except Exception as exc:
                    failures.append(check.__name__)
                    print(f"FAIL {check.__name__}: {type(exc).__name__}: {exc}", flush=True)
                else:
                    print(f"PASS {check.__name__}", flush=True)
        finally:
            # 脚本不运行 app.exec()，显式触发后台 OCR 服务的退出收尾。
            app.aboutToQuit.emit()
    print(f"RESULT: {len(checks) - len(failures)}/{len(checks)} passed", flush=True)
    sys.exit(bool(failures))
