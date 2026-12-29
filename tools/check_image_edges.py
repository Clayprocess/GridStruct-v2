"""合成表格验证三类图片外框只进入 UI，不遮盖原图边线或混入输出。"""

from contextlib import ExitStack
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from styles import apply_theme, tokens as T

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "image-edges"


def flush(app, delay=0):
    if delay:
        QTest.qWait(delay)
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def pixels(image):
    image = image.convertToFormat(QImage.Format_RGBA8888)
    image.setDevicePixelRatio(1)
    return image


def physical(rect, dpr):
    # QWidget.render 的半物理像素原点按 Qt 向最近整数取整；Python round 使用银行家舍入。
    return QRect(math.floor(rect.x() * dpr + .5), math.floor(rect.y() * dpr + .5),
                 math.floor(rect.width() * dpr + .5), math.floor(rect.height() * dpr + .5))


def table_image(dpr, source_mode, size=(240, 144), table=None):
    image = QImage(round(size[0] * dpr), round(size[1] * dpr), QImage.Format_RGBA8888)
    color = T.THEMES[source_mode]
    image.fill(QColor(color["background"]))
    box = physical(table or QRect(0, 0, *size), dpr)
    with QPainter(image) as painter:
        # 四条一物理像素外线紧贴源图边界，能检出内侧描边和导出多一圈像素。
        for x in (box.left(), box.left() + box.width() // 3,
                  box.left() + box.width() * 2 // 3, box.right()):
            painter.fillRect(x, box.top(), 1, box.height(), QColor(color["foreground"]))
        for y in (box.top(), box.top() + box.height() // 3,
                  box.top() + box.height() * 2 // 3, box.bottom()):
            painter.fillRect(box.left(), y, box.width(), 1, QColor(color["foreground"]))
        painter.setPen(QColor(color["foreground"]))
        font = painter.font()
        font.setPixelSize(round(13 * dpr))
        painter.setFont(font)
        painter.drawText(box.adjusted(round(9 * dpr), round(6 * dpr), 0, 0), "Item       Qty       Total\n\nAlpha      12       120.00\n\nBeta        8        80.00")
    image.setDevicePixelRatio(dpr)
    return image


def at(image, x, y):
    dpr = image.devicePixelRatio()
    return image.pixelColor(int((x + .5) * dpr), int((y + .5) * dpr))


def assert_frame(image, content, label):
    blue = QColor(T.IMAGE_EDGE_COLOR)
    probes = ((content.left() - 1, content.center().y()),
              (content.right() + 1, content.center().y()),
              (content.center().x(), content.top() - 1),
              (content.center().x(), content.bottom() + 1))
    for point in probes:
        assert at(image, *point) == blue, (label, point, at(image, *point).name())


def montage(images, path, mode):
    normalized = [pixels(image) for image in images]
    gap = 18
    canvas = QImage(sum(im.width() for im in normalized) + gap * (len(images) + 1),
                    max(im.height() for im in normalized) + gap * 2, QImage.Format_RGBA8888)
    canvas.fill(QColor(T.THEMES[mode]["background"]))
    with QPainter(canvas) as painter:
        x = gap
        for image in normalized:
            painter.drawImage(x, gap, image)
            x += image.width() + gap
    assert canvas.save(str(path))


def capture_checks(app, helpers, dpr, mode):
    selection = QRect(40, 40, 240, 144)
    c = helpers.controller([QRect(0, 0, 340, 240)], [dpr])
    c.size_tip = lambda: (QRect(10000, 10000, 1, 1), "")
    frame = c.capture.frames[0]
    source = table_image(dpr, mode, (340, 240), selection)
    frame.pixmap = QPixmap.fromImage(source)
    captures = []
    try:
        for stage in ("snap", "create", "settled", "move", "resize", "frozen"):
            c._sel = QRect() if stage == "snap" else QRect(selection)
            c._snap_shown = QRect(selection) if stage == "snap" else QRect()
            c._drag_mode = {"create": "create", "move": "move", "resize": 0}.get(stage)
            c._frozen = stage == "frozen"
            image = helpers.render(c._windows[0], dpr)
            crop = pixels(image.copy(physical(selection, dpr)))
            expected = pixels(source.copy(physical(selection, dpr)))
            if stage in ("move", "resize"):
                # 控制点是明确保留的操作 UI，仅把其占用区域排除；其余源像素逐点相等。
                with QPainter(crop) as painter:
                    for index, handle in c._handles():
                        if index % 2:
                            continue
                        rect = handle.adjusted(-2, -2, 2, 2).translated(-selection.topLeft())
                        left, top = math.floor(rect.x() * dpr), math.floor(rect.y() * dpr)
                        area = QRect(left, top, math.ceil(rect.width() * dpr), math.ceil(rect.height() * dpr))
                        painter.drawImage(area, expected, area)
                assert len(c._handles()) == 8
            assert crop == expected, ("capture source covered", dpr, mode, stage)
            assert at(image, 65, 39) == QColor(T.IMAGE_EDGE_COLOR), (stage, dpr)
            assert at(image, 65, 38) == QColor(T.IMAGE_EDGE_COLOR), (stage, dpr)
            if stage in ("snap", "create"):
                assert at(image, 65, 37) == QColor(T.IMAGE_EDGE_COLOR)
            else:
                assert at(image, 65, 37) != QColor(T.IMAGE_EDGE_COLOR), "细框不应变成3px粗框"
            assert at(image, 65, 36) != QColor(T.IMAGE_EDGE_COLOR)
            assert pixels(c.capture.crop(selection).toImage()) == expected
            if stage in ("create", "settled", "frozen"):
                captures.append(image.copy(physical(selection.adjusted(-9, -9, 9, 9), dpr)))
        # 屏幕外没有绘制空间：所有阶段都不能向内补蓝线盖住源表格外线。
        selection.moveTopLeft(QPoint())
        source = table_image(dpr, mode, (340, 240), selection)
        frame.pixmap = QPixmap.fromImage(source)
        for stage in ("snap", "create", "settled", "move", "resize", "frozen"):
            c._sel = QRect() if stage == "snap" else QRect(selection)
            c._snap_shown = QRect(selection) if stage == "snap" else QRect()
            c._drag_mode = {"create": "create", "move": "move", "resize": 0}.get(stage)
            c._frozen = True
            image = helpers.render(c._windows[0], dpr)
            assert pixels(image.copy(physical(selection, dpr))) == pixels(source.copy(physical(selection, dpr))), (stage, "screen edge")
    finally:
        c.close()
        flush(app)
    return captures


def annotation_checks(app, helpers, dpr, source_mode, theme, directory):
    from annotate import AnnotationWindow
    import pin

    source = QPixmap.fromImage(table_image(dpr, source_mode))
    outputs = []
    available = app.primaryScreen().availableGeometry()
    for scrollable in (False, True):
        for position in (available.topLeft(), available.topLeft() + QPoint(100, 100)):
            window = AnnotationWindow(source, position, theme, scrollable=scrollable, longshot=False)
            window.show()
            flush(app)
            viewport = window._canvas.viewport()
            assert viewport.mapToGlobal(QPoint()) == position, ("annotation source moved", scrollable, position, viewport.mapToGlobal(QPoint()))
            image = helpers.render(window, dpr)
            content = window._canvas.geometry()
            assert_frame(image, content, ("annotation frame", theme, source_mode, dpr, scrollable))
            assert pixels(window._canvas.render_to_pixmap().toImage()) == pixels(source.toImage())
            source_rect = QRect(viewport.mapTo(window, QPoint()), source.deviceIndependentSize().toSize())
            assert pixels(image.copy(physical(source_rect, dpr))) == pixels(source.toImage()), "标注边缘表格线被UI覆盖"
            if not scrollable:
                outputs.append(image)
            target = directory / f"annotation-{theme}-{source_mode}-{dpr}-{scrollable}-{position.x()}.png"
            with patch("export.image.QFileDialog.getSaveFileName", return_value=(str(target), "PNG (*.png)")):
                QTest.keyClick(window, Qt.Key_S, Qt.ControlModifier)
            assert pixels(QImage(str(target))) == pixels(source.toImage())
            if position == available.topLeft():
                delivered = []
                window.finished.connect(delivered.append)
                # 真实完成入口传给主流程的图片不含外框。
                QTest.keyClick(window, Qt.Key_C, Qt.ControlModifier)
                assert len(delivered) == 1 and pixels(delivered[0].toImage()) == pixels(source.toImage())
            else:
                window.trigger_action("pin")
                assert len(pin._open_pins) == 1
                pinned = pin._open_pins[0]
                assert pixels(pinned._base.toImage()) == pixels(source.toImage())
                pinned.copy()
                assert pixels(app.clipboard().image()) == pixels(source.toImage())
                pinned._allow_close = True
                pinned.close()
            flush(app, 180)
    return outputs[:1]


def render_pin(window, d, background):
    image = QImage(window.size() * d, QImage.Format_RGBA8888)
    image.setDevicePixelRatio(d)
    image.fill(background)
    with QPainter(image) as painter:
        window.render(painter, QPoint())
    return image


def pin_checks(app, helpers, dpr, source_mode, theme, directory):
    import pin
    from check_pin_interactions import rotated

    source = QPixmap.fromImage(table_image(dpr, source_mode))
    window = pin.show_pin(source, QPoint(100, 100))
    d = window.devicePixelRatioF()
    states = []
    background = QColor(T.THEMES[theme]["background"])
    try:
        for state in ("inactive", "hover", "active", "locked", "click_through"):
            window.set_locked(state == "locked")
            window.set_click_through(state == "click_through")
            flush(app)
            with (patch.object(window, "isActiveWindow", return_value=state == "active"),
                  patch.object(window, "underMouse", return_value=state == "hover")):
                image = render_pin(window, d, background)
                box = QRect(QPoint(7, 7), source.size())
                edge = QColor(T.PIN_STATE_COLORS[state])
                thickness = 2 if state == "active" else 1
                for distance in range(1, thickness + 1):
                    for x in range(box.left(), box.right() + 1):
                        for y in (box.top() - distance, box.bottom() + distance):
                            assert image.pixelColor(x, y) == edge, (state, dpr, x, y)
                    for y in range(box.top(), box.bottom() + 1):
                        for x in (box.left() - distance, box.right() + distance):
                            assert image.pixelColor(x, y) == edge, (state, dpr, x, y)
                assert image.pixelColor(box.center().x(), box.top() - thickness - 1) != edge
                shadow = at(image, 2, window.height() // 2)
                assert all(value <= base for value, base in zip(shadow.getRgb()[:3], background.getRgb()[:3]))
                # 冷灰底本身有色差，在透明底上单独检查阴影是半透明黑。
                layer = at(render_pin(window, d, Qt.transparent), 2, window.height() // 2)
                assert 0 < layer.alpha() < 255 and layer.red() == layer.green() == layer.blue() == 0
                assert abs(shadow.blue() - shadow.red()) <= abs(background.blue() - background.red())
                actual = pixels(image.copy(box))
                expected = pixels(source.toImage())
                assert actual == expected, ("pin source covered", state, dpr)
                states.append(image)
        window.set_click_through(False)
        window.set_locked(False)
        window.zoom(1.5)
        QTest.keyClick(window._content, Qt.Key_2)
        image = render_pin(window, d, background)
        box = QRect(QPoint(7, 7), source.size().transposed() * 1.5)
        assert image.pixelColor(box.left() - 1, box.center().y()) == QColor(T.PIN_STATE_COLORS[window._edge_state()])
        assert pixels(window._base.toImage()) == pixels(source.toImage())
        expected = pixels(rotated(source))
        window.copy()
        assert pixels(app.clipboard().image()) == expected
        target = directory / f"pin-{theme}-{source_mode}-{dpr}.png"
        with patch("pin.window.QFileDialog.getSaveFileName", return_value=(str(target), "PNG (*.png)")):
            window._save()
        assert pixels(QImage(str(target))) == expected
        states.append(image)
    finally:
        window._allow_close = True
        window.close()
        flush(app, 180)
    return states


def check_odd_pixels(app):
    apply_theme(app, "light")
    d = app.primaryScreen().devicePixelRatio()
    for source_dpr in (1, 1.25, 1.5, 1.75, 2):
        check_source_edges(app, source_dpr, d)
    print(f"PASS {d:.0%} 物理像素余数、独立源 DPR、四边和四向旋转")


def check_source_edges(app, source_dpr, d):
    from pin import PinWindow

    for width in (239, 240, 241, 242, 245):
        image = QImage(width, 143, QImage.Format_RGBA8888)
        image.fill(QColor(T.PAPER_BACKGROUND))
        with QPainter(image) as painter:
            for strip, color in zip((QRect(0, 0, 1, 143), QRect(width - 1, 0, 1, 143),
                                     QRect(0, 0, width, 1), QRect(0, 142, width, 1)), T.ANNOTATION_COLORS):
                painter.fillRect(strip, QColor(color))
        image.setDevicePixelRatio(source_dpr)
        pin = PinWindow(QPixmap.fromImage(image))
        pin.show()
        flush(app)
        frame = pin._placement.frame
        center = QPoint(frame.x + 7 + (width + 1) // 2, frame.y + 7 + 72)
        for angle in range(0, 360, 90):
            shot = pin.grab().toImage()
            assert shot.devicePixelRatio() == d
            frame = pin._placement.frame
            w, h = (143, width) if angle in (90, 270) else (width, 143)
            offset = QPoint(7 + (w + 1) // 2, 7 + (h + 1) // 2)
            assert QPoint(frame.x, frame.y) + offset == center
            handle = pin.windowHandle()
            assert pin.geometry() == handle.frameGeometry(), (pin.geometry(), handle.frameGeometry())
            # 独立读取整窗全局位置。整数 DIP 取整后，实窗中心每轴最多偏 1 个设备像素。
            actual = handle.frameGeometry().topLeft() * handle.devicePixelRatio() + offset
            delta = actual - center
            assert max(abs(delta.x()), abs(delta.y())) <= 1, (width, angle, d, actual, center)
            assert shot.size().toTuple() == frame.size
            expected = pixels(pin.image().toImage())
            box = QRect(QPoint(7, 7), expected.size())
            assert pixels(shot.copy(box)) == expected, (width, angle, box, d, source_dpr)
            edge = QColor(T.PIN_STATE_COLORS[pin._edge_state()])
            assert shot.pixelColor(box.right() + 1, box.center().y()) == edge
            assert shot.pixelColor(box.center().x(), box.bottom() + 1) == edge
            pin._rotate(90)
            flush(app)
        assert pixels(pin.image().toImage()) == pixels(image)
        pin._allow_close = True
        pin.close()
        flush(app)


def main():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if "--odd-pixels" in sys.argv:
        check_odd_pixels(app)
        return
    for d in (1, 1.25, 1.5, 1.75, 2):
        subprocess.run([sys.executable, __file__, "--odd-pixels"], check=True,
                       env={**os.environ, "QT_SCALE_FACTOR": str(d), "QT_QPA_PLATFORM": "offscreen"})
    OUTPUT.mkdir(parents=True, exist_ok=True)
    assert T.IMAGE_EDGE_COLOR not in T.PIN_STATE_COLORS.values()
    checks = []
    with TemporaryDirectory(prefix="image-edge-qt-") as temporary, ExitStack() as stack:
        directory = Path(temporary)
        settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
        settings.setValue("ocr/auto_pin", False)
        settings.setValue("capture/confirm_exit", True)
        stack.enter_context(patch("settings.get_settings", return_value=settings))
        stack.enter_context(patch("settings.data_directory", return_value=directory))
        # 在临时设置生效后才导入，模块内的直导引用也只读写本次配置。
        import check_capture_overlay as helpers
        import pin
        from ocr import controller as ocr_controller
        stack.enter_context(patch("pin.data_directory", return_value=directory))
        stack.enter_context(patch("pin._auto_recognize"))
        stack.enter_context(patch("pin.show_message", side_effect=AssertionError("贴图不应出错")))
        stack.enter_context(patch("pin.window.show_message", side_effect=AssertionError("导出不应出错")))
        stack.enter_context(patch("export.image.show_toast"))
        try:
            for theme in ("light", "dark"):
                apply_theme(app, theme)
                for source_mode in ("light", "dark"):
                    for dpr in (1, 1.25, 1.5, 2):
                        capture = capture_checks(app, helpers, dpr, source_mode)
                        annotation = annotation_checks(app, helpers, dpr, source_mode, theme, directory)
                        pins = pin_checks(app, helpers, dpr, source_mode, theme, directory)
                        montage(capture + annotation + pins,
                                OUTPUT / f"edges-{theme}-source-{source_mode}-dpr-{dpr}.png", theme)
                        checks.append(f"{theme}/{source_mode}/DPR {dpr}: capture 6 states+screen edge, annotation position/export/pin, pin 5 states+rotation")
            assert not pin._open_pins
        finally:
            if ocr_controller._service is not None:
                ocr_controller._service.shutdown()
    for check in checks:
        print("PASS", check)
    print(f"PASS {len(checks)} combinations; UI outlines excluded from sources and all tested exports; screenshots: {OUTPUT}")
    print("LIMIT: synthetic Qt offscreen rendering; focus paint branches controlled; Windows desktop clipping/mixed-DPI acceptance remains pending")


if __name__ == "__main__":
    main()
