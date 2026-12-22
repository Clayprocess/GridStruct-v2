"""框选和标注时把焦点留在画布，验证第一次悬停就能显示工具提示。"""

import json
import os
import subprocess
import sys
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QAbstractAnimation, QEvent, QEventLoop, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QCursor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QToolTip

from annotate import FloatPanel
from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
from ocr import OCRState
from styles import apply_theme
from styles import tokens as T


def first_hover(editor, panel, group):
    QCursor.setPos(editor.screen().availableGeometry().bottomRight() - QPoint(2, 2))
    QTest.qWait(T.MOTION_BASE + 50)
    editor.activateWindow()
    assert QTest.qWaitForWindowActive(editor, 3000), "截图窗口未激活"
    assert QApplication.activeWindow() is editor
    assert not QToolTip.isVisible()
    button = panel._buttons[group]
    location = button.mapToGlobal(button.rect().center())
    hit = QApplication.widgetAt(location)
    assert hit is button, f"按钮在 {location} 被遮挡：{hit}"
    # Windows runner 可能不投递 SetCursorPos 产生的消息；向窗口投递移动，再由 Qt 命中按钮并计时。
    QCursor.setPos(location)
    # 离屏高 DPI 下 setPos 另投递一次物理坐标移动。先派发它，再由 QTest 发送目标窗口的逻辑坐标。
    QApplication.processEvents()
    QTest.mouseMove(panel.windowHandle(), panel.mapFromGlobal(location))
    deadline = monotonic() + 4
    while not QToolTip.isVisible() and monotonic() < deadline:
        QTest.qWait(40)
    assert QToolTip.isVisible() and QToolTip.text() == button.toolTip(), (
        button.toolTip(), QToolTip.text(), button.underMouse(), QCursor.pos(), location)
    assert QApplication.activeWindow() is editor, "工具提示抢走了画布焦点"


def check_recognition_buttons(panel):
    for key, hint, icon in (("ocr", "快捷识别 (O)", "scan-text"), ("table", "工作台 (W)", "sidebar")):
        button = panel._buttons[key]
        assert button.toolTip() == button.accessibleName() == hint
        assert panel._icon_names[key] == icon and not button.icon().isNull()


def check_record_handoff(app):
    def geometry(panel):
        def bounds(widget):
            return QRect(widget.mapToGlobal(QPoint()), widget.size())

        return bounds(panel._button_row), [(key, bounds(button)) for key, button in panel._buttons.items()
                                           if not button.isHidden()]

    region = QRect(120, 65, 320, 150)
    for enabled, action in product((True, False), ("ocr", "geo")):
        flow = ScreenshotFlow(app)
        with patch.object(app, "record_flow", create=True) as recorder, \
                patch("annotate.window.OCRController.start") as start:
            if not enabled:
                app.record_flow = None
            try:
                flow.start()
                flow._win._set_selection(region, region)
                old = flow._panel
                before = geometry(old)
                assert ("record" in old._buttons) == enabled
                original_show = FloatPanel.show
                first = []

                def show(panel):
                    first.append(geometry(panel))
                    original_show(panel)

                with patch.object(FloatPanel, "show", show):
                    QTest.mouseClick(old._buttons[action], Qt.LeftButton)
                assert first == [before], first
                ann = flow._ann
                panel = ann._toolbar
                assert geometry(panel) == before, (before, geometry(panel))
                if action == "ocr":
                    start.assert_called_once()
                    ann._ocr._set_state(OCRState.RECOGNIZING, "正在识别")
                QTest.qWait(T.MOTION_BASE + 20)
                assert geometry(panel) == before, (before, geometry(panel))
                print("PASS handoff", enabled, action, before[0], dict(before[1])["ocr"], dict(before[1])["confirm"])
                if enabled:
                    if action == "geo":
                        ann._canvas._undo.resetClean()
                    with patch.object(ann, "_ocr_edited", return_value=action == "ocr"), \
                            patch("annotate.window._confirm_exit", side_effect=[False, True]) as confirm:
                        panel._buttons["record"].click()
                        recorder.start_region.assert_not_called()
                        assert ann.isVisible() and panel.isVisible()
                        panel._buttons["record"].click()
                        assert confirm.call_count == 2
                    assert flow.idle and not panel.isVisible()
                    recorder.start_region.assert_called_once_with(region, region)
            finally:
                flow.cancel()
                app.processEvents()


def check_fast_handoff(app, screen):
    area = screen.availableGeometry()
    pixels = QPixmap(area.size())
    pixels.fill()
    capture = DesktopCapture([ScreenFrame(screen, area, pixels, area.topLeft())])
    region = QRect(area.center().x() - 160, area.bottom() - 160, 320, 150)
    for animate in (True, False):
        with patch("capture.flow.capture_virtual_desktop", return_value=capture), \
                patch("ui.motion.motion_enabled", return_value=animate):
            flow = ScreenshotFlow(app)
            try:
                flow.start()
                flow._win._set_selection(region)
                panel = flow._panel
                if not animate:
                    panel.set_manual_position(area.topLeft() + QPoint(20, 90))
                    panel.set_position_near(panel._near)
                origin = panel._button_row.mapToGlobal(QPoint())
                panel._buttons["geo"].click()
                toolbar = flow._ann._toolbar
                assert toolbar.windowOpacity() == 1 and toolbar._button_row.mapToGlobal(QPoint()) == origin
                flow._ann._position_toolbar()
                if animate:
                    mask = toolbar._options.mask()
                    assert not mask.isEmpty() and not mask.intersects(toolbar._options.rect())
                    toolbar._slide.setCurrentTime(toolbar._slide.duration() // 2)
                    assert toolbar._options.mask().intersects(toolbar._options.rect())
                    toolbar._slide.setCurrentTime(toolbar._slide.duration())
                assert toolbar._options.mask().isEmpty()
                assert toolbar._button_row.mapToGlobal(QPoint()) == origin
            finally:
                flow.cancel()
                app.processEvents()


def check_save_handoff(app, folder):
    # 弹出文件对话框时旧条若只排队销毁，右端会露出第二枚复制图标。
    output = Path(__file__).resolve().parents[1] / ".scratch" / "capture_ocr_polish"
    output.mkdir(parents=True, exist_ok=True)
    path = Path(folder) / "capture.png"
    flow = ScreenshotFlow(app)
    frames = []

    def snapshot():
        panels = [w for w in app.topLevelWidgets() if isinstance(w, FloatPanel) and w.isVisible()]
        return [(w, w.geometry(), w.grab().toImage()) for w in panels]

    def choose_file(*_args):
        frames.append(snapshot())
        loop = QEventLoop()
        QTimer.singleShot(120, loop.quit)
        loop.exec()
        frames.append(snapshot())
        return str(path), "PNG"

    with patch.object(app, "record_flow", create=True), patch("export.image.show_toast"), \
            patch("export.image.QFileDialog.getSaveFileName", side_effect=choose_file):
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            try:
                flow.start()
                flow._win._set_selection(QRect(120, 65, 320, 150))
                old = flow._panel
                assert old._buttons["record"].isVisible()
                old_width = old.width()
                copy_origin = old._buttons["confirm"].mapToGlobal(QPoint())
                frames.clear()
                # 和桌面一样从外层事件循环分发点击，保存对话框再进入内层循环。
                dispatch = QEventLoop()

                def click_save():
                    QTest.mouseClick(old._buttons["save"], Qt.LeftButton)
                    dispatch.quit()

                QTimer.singleShot(0, click_save)
                dispatch.exec()
                frames.append(snapshot())
                app.processEvents()
                frames.append(snapshot())
                panel = flow._ann._toolbar
                assert path.is_file() and QPixmap(str(path)).size() == flow._ann._render().size()
                path.unlink()
                assert all([w for w, _, _ in frame] == [panel] for frame in frames), [
                    [rect for _, rect, _ in frame] for frame in frames]
                assert flow._panel is None and old_width == panel.width()
                assert all(frame[0][1] == panel.geometry() for frame in frames)
                row = panel._row_rect(panel._button_row)
                end = panel._row_rect(panel._buttons["confirm"])
                assert panel.mapToGlobal(end.topLeft()) == copy_origin
                if row.height() == T.OVERLAY_HEIGHT:
                    assert end.right() == row.right() - T.OVERLAY_PAD
                assert panel._row_rect(panel._buttons["cancel"]).right() < end.left()
                image = frames[-1][0][2]
                tail = QRect(end.topLeft() * image.devicePixelRatio(), end.size() * image.devicePixelRatio())
                assert all(frame[0][2].copy(tail) == image.copy(tail) for frame in frames)
                assert image.pixelColor(row.topRight() * image.devicePixelRatio()).alpha() < 128
                assert image.save(str(output / f"{mode}-saved.png"))
                with patch("export.image.QFileDialog.getSaveFileName", return_value=("", "")) as cancel:
                    QTest.mouseClick(panel._buttons["save"], Qt.LeftButton)
                    cancel.assert_called_once()
                assert [(w, rect) for w, rect, _ in snapshot()] == [(panel, frames[-1][0][1])]
                assert not path.exists() and flow._ann.isVisible()
            finally:
                flow.cancel()
                app.processEvents()
    apply_theme(app, "light")


def button_state(panel, group):
    row, button = panel._button_row, panel._buttons[group]
    return (row.mapToGlobal(QPoint()), button.mapToGlobal(QPoint()),
            row.isVisible(), button.isVisible(), panel.windowOpacity())


class ButtonPaints(QObject):
    def __init__(self, old, group):
        super().__init__()
        self.old = old
        self.group = group
        self.frames = []
        self.new_paints = 0

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Paint and isinstance(widget, FloatPanel):
            self.frames.append(button_state(widget, self.group))
        if event.type() in (QEvent.Paint, QEvent.Hide) and isinstance(widget, QToolButton):
            panel = widget.window()
            if isinstance(panel, FloatPanel) and widget is panel._buttons[self.group]:
                if event.type() == QEvent.Paint:
                    self.frames.append(button_state(panel, self.group))
                    if panel is not self.old:
                        self.new_paints += 1
                elif panel is not self.old:
                    self.frames.append("标注按钮被隐藏")
        return False


def check_first_expansion(app, group):
    screen = app.primaryScreen()
    area, dpr = screen.availableGeometry(), screen.devicePixelRatio()
    wide = group == "text"
    assert (area.size(), dpr) == ((QSize(1920, 1080), 1) if wide else (QSize(640, 640), 1.25))
    pixels = QPixmap(area.size() * dpr)
    pixels.setDevicePixelRatio(dpr)
    pixels.fill()
    capture = DesktopCapture([ScreenFrame(screen, area, pixels, area.topLeft())])
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        x = area.right() - 250 if wide else area.center().x() - 120
        for above, animate in product((False, True), repeat=2):
            region = QRect(x, area.bottom() - 130 if above else area.top() + 10, 240, 120)
            with patch("capture.flow.capture_virtual_desktop", return_value=capture), \
                    patch("ui.motion.motion_enabled", return_value=animate):
                check_button_frames(app, group, region, above, animate, mode)


def check_fractional_handoff(app):
    screen = app.primaryScreen()
    area, dpr = screen.availableGeometry(), screen.devicePixelRatio()
    if dpr == 1.25:
        assert area.size() == QSize(1024, 819)
        cases = [(QRect(809, 602, 185, h), QSize(231, pixels))
                 for h, pixels in ((149, 187), (148, 186), (150, 188))]
    else:
        assert dpr == 1.5 and area.size() == QSize(2560, 1440)
        cases = [(QRect(2227, 103, 222, 150), QSize(334, 226))]
    pixels = QPixmap(area.size() * dpr)
    pixels.fill(T.PAPER_BACKGROUND)
    with QPainter(pixels) as painter:
        for x in range(0, pixels.width(), 5):
            painter.fillRect(x, 0, 1, pixels.height(), T.GEMINI["light"]["text"])
    pixels.setDevicePixelRatio(dpr)
    capture = DesktopCapture([ScreenFrame(screen, area, pixels, area.topLeft())])
    with patch("capture.flow.capture_virtual_desktop", return_value=capture):
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            for (region, native), group, animate in product(cases, ("text", "geo"), (False, True)):
                with patch("ui.motion.motion_enabled", return_value=animate):
                    check_button_frames(app, group, region, dpr == 1.25, animate, mode, native)


def check_button_frames(app, group, region, above, animate, mode, native=None):
    flow = ScreenshotFlow(app)
    flow.start()
    if native is None:
        flow._win._set_selection(region)
    else:
        overlay = flow._win._windows[0]
        QTest.mousePress(overlay, Qt.LeftButton, pos=region.topLeft())
        QTest.mouseMove(overlay, region.bottomRight())
        QTest.mouseRelease(overlay, Qt.LeftButton, pos=region.bottomRight())
        assert flow._win._sel == region and flow._win.selection_pixels is None
    QTest.qWait(120)
    old = flow._panel
    expected = button_state(old, group)
    assert expected[2:] == (True, True, 1)
    watch = ButtonPaints(old, group)
    app.installEventFilter(watch)
    try:
        # 首次 Show 与延后定位之间可能已绘制，不能手动补调定位。
        QTest.mouseClick(old._buttons[group], Qt.LeftButton)
        panel = flow._ann._toolbar
        watch.frames.append(button_state(panel, group))
        deadline = monotonic() + 3
        while monotonic() < deadline:
            QTest.qWait(5)
            watch.frames.append(button_state(panel, group))
            if watch.new_paints and panel._slide.state() == QAbstractAnimation.Stopped:
                break
        assert panel._slide.state() == QAbstractAnimation.Stopped
        assert watch.new_paints and panel._options_above == above
        assert panel._options.isVisible()
        assert panel._options.mask().isEmpty()
        check_compact_options(panel)
        for frame in watch.frames:
            assert frame == expected, (region, group, mode, above, animate, expected, frame)
        if native is not None:
            canvas = flow._ann._canvas
            assert canvas.scene_background().size() == native
            rendered = canvas.render_to_pixmap().toImage()
            assert rendered == canvas.scene_background().toImage().convertToFormat(rendered.format())
        print("PASS first expansion", region, group, mode, above, animate, expected, watch.new_paints)
    finally:
        app.removeEventFilter(watch)
        flow.cancel()
        app.processEvents()


def check_compact_options(panel):
    margins = panel.layout().contentsMargins()
    height = panel._options.sizeHint().height()
    assert panel._options.height() == height
    assert panel.height() == (margins.top() + panel._button_row.height() + panel.layout().spacing()
                              + height + margins.bottom())


def check_scrolling_toolbar(app):
    from types import SimpleNamespace

    screen = app.primaryScreen()
    available = screen.availableGeometry()
    image = QPixmap(380, 3277)
    image.fill(T.PAPER_BACKGROUND)
    with QPainter(image) as painter:
        for y in range(0, image.height(), 7):
            painter.fillRect(0, y, image.width(), 2, T.GEMINI["light"]["text"])
    image.setDevicePixelRatio(screen.devicePixelRatio())
    for mode, motion in (("light", False), ("dark", True)):
        apply_theme(app, mode)
        flow = ScreenshotFlow(app)
        flow._longshot = SimpleNamespace(region=QRect(110, 124, 300, 220))
        watch = ButtonPaints(None, "text")
        app.installEventFilter(watch)
        try:
            with patch("ui.motion.motion_enabled", return_value=motion):
                flow._on_longshot_result(image)
                flow._longshot = None
                panel, canvas = flow._ann._toolbar, flow._ann._canvas
                QTest.qWait(T.MOTION_BASE + 60)
                expected = button_state(panel, "text")
                assert expected[2:] == (True, True, 1)
                bar = canvas.verticalScrollBar()
                assert bar.value() == 0
                bar.setValue(147)
                for group in ("text", "geo", "mosaic", "serial", "text"):
                    previous = watch.new_paints
                    QTest.mouseClick(panel._buttons[group], Qt.LeftButton)
                    if group == "text" and motion:
                        canvas.update_style("text_background", True)
                        canvas.update_style("text_outline", True)
                    for _ in range(0, T.MOTION_BASE + 60, 5):
                        QTest.qWait(5)
                        assert bar.value() == 147
                        watch.frames.append(button_state(panel, "text"))
                    assert watch.new_paints > previous
                    assert panel._options.isVisible() and available.contains(panel.geometry())
                    assert not panel.geometry().intersects(flow._ann.geometry())
                    for frame in watch.frames:
                        assert frame == expected, (mode, group, expected, frame)
                bar.setValue(bar.maximum())
                assert canvas.mapFromScene(canvas.sceneRect().bottomRight()).y() <= canvas.viewport().height() + 1
                rendered = canvas.render_to_pixmap().toImage()
                assert rendered == image.toImage().convertToFormat(rendered.format())
                print("PASS long image toolbar", available.size(), mode, expected, watch.new_paints)
        finally:
            app.removeEventFilter(watch)
            flow.cancel()
            app.processEvents()


def check_screens():
    # Qt 只在初始化平台时读取屏幕尺寸和缩放。
    with TemporaryDirectory() as folder:
        for group, width, height, scale in (("text", 1920, 1080, "1"), ("geo", 800, 800, "1.25"),
                                            ("drag", 1280, 1024, "1.25"), ("drag", 3840, 2160, "1.5"),
                                            ("long", 960, 900, "2"), ("long", 720, 1080, "2"),
                                            ("long", 1280, 1024, "1.5")):
            screen = dict(name=group, x=0, y=0, width=width, height=height,
                          logicalDpi=96, logicalBaseDpi=96, dpr=1)
            (Path(folder) / "screen.json").write_text(json.dumps({"screens": [screen]}))
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screen.json", QT_SCALE_FACTOR=scale)
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "--expand", group],
                           cwd=folder, env=env, check=True)


def main():
    app = QApplication([])
    apply_theme(app, "light")
    screen = app.primaryScreen()
    frame = QRect(screen.availableGeometry().topLeft() + QPoint(20, 20), QSize(520, 210))
    pixels = QPixmap(frame.size())
    pixels.fill()
    capture = DesktopCapture([ScreenFrame(screen, frame, pixels, frame.topLeft())])
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        (Path(folder) / "settings.ini").touch()
        if sys.argv[1:2] == ["--expand"]:
            try:
                if sys.argv[2] == "drag":
                    check_fractional_handoff(app)
                    check_scrolling_toolbar(app)
                elif sys.argv[2] == "long":
                    check_scrolling_toolbar(app)
                else:
                    check_first_expansion(app, sys.argv[2])
            finally:
                app.aboutToQuit.emit()
            return
        with patch("capture.flow.capture_virtual_desktop", return_value=capture):
            flow = ScreenshotFlow(app)
            try:
                check_record_handoff(app)
                check_save_handoff(app, folder)
                check_fast_handoff(app, screen)
                flow.start()
                overlay = flow._win
                overlay._set_selection(QRect(frame.topLeft() + QPoint(90, 55), QSize(320, 150)))
                assert flow._panel._buttons["longshot"].toolTip() == "长截图 (L)"
                check_recognition_buttons(flow._panel)
                hints = overlay._windows[0].loupe._hints
                assert "C 复制颜色" in hints and "Ctrl+C 复制截图" in hints
                first_hover(overlay._windows[0], flow._panel, "geo")
                print(f"PASS first hover during selection ({app.platformName()})", flush=True)
                QToolTip.hideText()
                origin = flow._panel._button_row.mapToGlobal(QPoint())
                flow._panel._buttons["geo"].click()
                toolbar = flow._ann._toolbar
                check_recognition_buttons(toolbar)
                for delay in (0, 20, 60, T.MOTION_BASE):
                    if delay:
                        QTest.qWait(delay)
                    assert toolbar.isVisible() and toolbar.windowOpacity() == 1
                    assert toolbar._button_row.mapToGlobal(QPoint()) == origin
                    assert toolbar._options.isVisible()
                assert toolbar._options.mask().isEmpty()
                first_hover(flow._ann, flow._ann._toolbar, "lines")
                assert "Ctrl+Alt+L" not in flow._ann._toolbar._buttons["longshot"].toolTip()
                print(f"PASS first hover during annotation ({app.platformName()})", flush=True)
            finally:
                flow.cancel()
                app.aboutToQuit.emit()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        check_screens()
    main()
