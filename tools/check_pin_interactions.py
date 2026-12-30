"""通过真实 Qt 入口验证图片贴图旋转、选字、关闭、后台 OCR 与会话恢复。"""

import json
from math import ceil
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QGraphicsTextItem, QLabel, QMenu, QPushButton

import pin
from ocr import OCRDocument, OCRResult
from ocr import controller as ocr_controller
from styles import apply_theme, tokens as T
from ui import AppToast


OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "pin-interactions"


def flush(app, milliseconds=0):
    if milliseconds:
        QTest.qWait(milliseconds)
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def visible_toast(window):
    toast, = [t for t in window.findChildren(AppToast) if t.isVisible()]
    return toast


def wait_for(app, predicate, description):
    deadline = monotonic() + 4
    while not predicate():
        if monotonic() > deadline:
            raise AssertionError(description)
        QTest.qWait(5)
    app.processEvents()


def sample(dpr=1.0):
    image = QImage(216, 126, QImage.Format_RGBA8888)
    colors = T.THEMES["light"]
    image.fill(colors["background"])
    with QPainter(image) as painter:
        painter.fillRect(0, 0, 80, 47, colors["foreground"])
        painter.fillRect(80, 0, 136, 47, colors["border"])
        painter.fillRect(0, 47, 80, 79, colors["muted"])
        painter.fillRect(202, 100, 14, 26, colors["foreground"])
    image.setDevicePixelRatio(dpr)
    return QPixmap.fromImage(image)


def results():
    return [OCRResult(QRect(12, 14, 60, 14), "GridStruct", .99)]


def pixels(image):
    image = image.convertToFormat(QImage.Format_RGBA8888)
    image.setDevicePixelRatio(1)
    return image


def rotated(source, clockwise=True):
    """逐像素独立期望值，避免测试复用产品的 QTransform 算法。"""
    source = source.toImage() if isinstance(source, QPixmap) else source
    expected = QImage(source.height(), source.width(), QImage.Format_RGBA8888)
    for y in range(source.height()):
        for x in range(source.width()):
            target = (source.height() - y - 1, x) if clockwise else (y, source.width() - x - 1)
            expected.setPixelColor(*target, source.pixelColor(x, y))
    expected.setDevicePixelRatio(source.devicePixelRatio())
    return expected


def key(window, value, modifiers=Qt.NoModifier):
    window.activateWindow()
    window._content.setFocus()
    QTest.keyClick(window._content, value, modifiers)
    QApplication.processEvents()


def menu_action(window, label, point=QPoint(3, 3)):
    """发送真实右键菜单事件，在嵌套事件循环中触发真实 QAction。"""
    view = window._content
    errors = []

    def choose():
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu):
            errors.append("未显示真实 QMenu")
            return
        if label is None:
            QTest.keyClick(menu, Qt.Key_Escape)
            return
        if label == "文字识别" and any(action.text().startswith(("打开识别工作台", "重新识别")) for action in menu.actions()):
            errors.append("无识别结果时不应显示复核或重新识别")
        if label in ("完成编辑", "关闭贴图"):
            groups = [[]]
            for action in menu.actions():
                if action.isSeparator():
                    groups.append([])
                else:
                    groups[-1].append(action.text())
            close_label = "关闭贴图" if label == "完成编辑" else "关闭贴图\tEsc"
            if (len(groups) != 4 or "保存为文件" not in groups[0] or "锁定" not in groups[2]
                    or groups[-1] != [close_label] or "鼠标穿透" not in groups[2]
                    or "不透明度" not in groups[2]):
                errors.append(f"贴图菜单分组或恢复入口错误：{groups}")
            if window.kind == "image" and window._document and "打开识别工作台" not in groups[1]:
                errors.append("有识别结果的图片贴图缺少工作台入口")
        matches = [action for action in menu.actions() if action.text().startswith(label)]
        if len(matches) != 1 or not matches[0].isEnabled():
            errors.append(f"菜单项不可用：{label}")
        else:
            if "旋转" in label:
                icon = matches[0].icon().pixmap(16, 16).toImage()
                color = QColor(T.GEMINI[QApplication.instance().property("theme_mode")]["text"])
                if not any(icon.pixelColor(x, y) == color for x in range(icon.width()) for y in range(icon.height())):
                    errors.append(f"图标未使用主题前景色：{label}")
            matches[0].trigger()
        menu.close()

    QTimer.singleShot(0, choose)
    event = QContextMenuEvent(QContextMenuEvent.Mouse, point, view.viewport().mapToGlobal(point))
    QApplication.sendEvent(view.viewport(), event)
    assert not errors, errors


def check_multiline(app):
    source = sample(1.5)
    rows = [OCRResult(QRect(10, 8 + i * 22, 96, 16), text, .99)
            for i, text in enumerate(("第一行文字", "第二行文字", "第三行文字"))]
    window = pin.show_pin(source, document=OCRDocument(rows[::-1], source))
    window.zoom(1.5)
    flush(app, 180)
    view = window._content
    first, middle, last = window._text_layer.childItems()

    def copy_selection(reverse, via_middle):
        a = view.mapFromScene(29, 16)
        b = view.mapFromScene(87, 60)
        if reverse:
            a, b = b, a
        origin = window.pos()
        QTest.mousePress(view.viewport(), Qt.LeftButton, pos=a)
        if via_middle:
            QTest.mouseMove(view.viewport(), view.mapFromScene(60, 38))
        QTest.mouseMove(view.viewport(), b)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=b)
        assert window.pos() == origin
        expected = "一行文字\n第二行文字\n第三行文"
        app.clipboard().clear()
        key(window, Qt.Key_C, Qt.ControlModifier)
        assert app.clipboard().text() == expected, app.clipboard().text()
        assert [item.textCursor().selectedText() for item in (first, middle, last)] == expected.splitlines()
        for point in (view.mapFromScene(50, 38), view.mapFromScene(125, 65)):
            app.clipboard().clear()
            QTest.mouseClick(view.viewport(), Qt.RightButton, pos=point)
            menu_action(window, "复制选中文字", point)
            assert app.clipboard().text() == expected
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(125, 65))
        assert all(not item.textCursor().hasSelection() for item in (first, middle, last))

    for angle in (0, 90, 180, 270):
        assert window._rotation == angle
        for reverse in (False, True):
            copy_selection(reverse, via_middle=False)
            copy_selection(reverse, via_middle=True)
        key(window, Qt.Key_2)
    window._allow_close = True
    window.close()
    flush(app, 180)


def check_selection_after_menu(app):
    source = sample()
    rows = results() + [OCRResult(QRect(12, 65, 60, 14), "second", .99)]
    window = pin.show_pin(source, document=OCRDocument(rows, source.toImage()))
    flush(app, 180)
    view = window._content.viewport()
    first, second = window._text_layer.childItems()
    blank = QPoint(115, 80)
    clipboard = app.clipboard()

    def drag(item):
        center = window._content.mapFromScene(item.sceneBoundingRect().center())
        start, end = center - QPoint(26, 0), center + QPoint(12, 0)
        QTest.mousePress(view, Qt.LeftButton, pos=start)
        QTest.mouseMove(view, end)
        QTest.mouseRelease(view, Qt.LeftButton, pos=end)
        selected = item.textCursor().selectedText()
        assert selected and selected != item.toPlainText()
        return selected

    def cancel_menu(point):
        QTest.mouseClick(view, Qt.RightButton, pos=point)
        menu_action(window, None, point)
        flush(app)
        assert app.activePopupWidget() is None

    selected = drag(first)
    assert not first.flags() & QGraphicsTextItem.ItemAcceptsInputMethod
    assert not view.testAttribute(Qt.WA_InputMethodEnabled)
    for point in (blank, QPoint(32, 72)):
        clipboard.setText("sentinel")
        cancel_menu(point)
        assert first.textCursor().selectedText() == selected
        key(window, Qt.Key_C, Qt.ControlModifier)
        assert clipboard.text() == selected and not clipboard.mimeData().hasImage()
    menu_action(window, "复制图片", blank)
    assert pixels(clipboard.image()) == pixels(source.toImage())
    selected = drag(second)
    assert not first.textCursor().hasSelection()
    cancel_menu(blank)
    key(window, Qt.Key_C, Qt.ControlModifier)
    assert clipboard.text() == selected and not clipboard.mimeData().hasImage()
    QTest.mouseClick(view, Qt.LeftButton, pos=blank)
    assert not second.textCursor().hasSelection()
    key(window, Qt.Key_C, Qt.ControlModifier)
    assert pixels(clipboard.image()) == pixels(source.toImage())
    window._allow_close = True
    window.close()
    flush(app, 180)


def check_alignment(window):
    item = window._text_layer.childItems()[0]
    center = item.sceneBoundingRect().center()
    actual = window._content.mapFromScene(center)
    width = window._base.deviceIndependentSize().width()
    height = window._base.deviceIndependentSize().height()
    x, y = center.x(), center.y()
    expected = {0: (x, y), 90: (height - y, x),
                180: (width - x, height - y), 270: (y, width - x)}[window._rotation]
    d = window.devicePixelRatioF()
    ratio = window._scale * window._base.devicePixelRatio() / d
    assert abs(actual.x() - 7 / d - expected[0] * ratio) <= 1.5, (actual, expected)
    assert abs(actual.y() - 7 / d - expected[1] * ratio) <= 1.5, (actual, expected)
    assert window._content.itemAt(actual) is item
    return actual


def close_session(app):
    assert pin.shutdown_pins()
    for window in list(pin._open_pins):
        assert window.close(), "退出应用时任一贴图拒绝首次关闭都会中止 QApplication.quit()"
    flush(app, 180)
    pin._open_pins.clear()
    pin._shutting_down = False


class Plan:
    def __init__(self, error=""):
        self.release = Event()
        self.error = error


class Engine:
    def __init__(self):
        self.plans = []
        self.calls = 0

    def recognize_image(self, image, on_stage, *, cancelled=None, foreground=True):
        plan = self.plans[self.calls]
        plan.image = image
        self.calls += 1
        on_stage("recognizing")
        if not plan.release.wait(8):
            raise RuntimeError("验收屏障未释放")
        if plan.error:
            raise RuntimeError(plan.error)
        return results()



def restore_probe(folder):
    """独立解释器只读恢复父进程保存的会话，不通过正常退出入口重写会话。"""
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    directory = Path(folder)
    session = directory / "pins" / "session.json"
    record = json.loads(session.read_text(encoding="utf-8"))["pins"][0]
    image_path = directory / "pins" / f"{record['id']}.png"
    hashes = {path: sha256(path.read_bytes()).hexdigest() for path in (session, image_path)}
    settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
    try:
        with (patch("pin.data_directory", return_value=directory),
              patch("settings.data_directory", return_value=directory),
              patch("settings.get_settings", return_value=settings),
              patch("pin.show_message", side_effect=AssertionError("独立恢复不应报错")),
              patch("pin.ask_confirmation", side_effect=AssertionError("独立恢复不应要求确认"))):
            assert pin.restore_pins()
            assert len(pin._open_pins) == 1
            restored = pin._open_pins[0]
            assert restored._rotation == 270
            assert restored._scale == 1.25 and restored._opacity == .6
            assert restored._document.draft == "人工校正保留"
            assert pixels(restored.image().toImage()) == pixels(rotated(sample(1.5), False))
            assert restored.state() == record
            assert all(sha256(path.read_bytes()).hexdigest() == digest for path, digest in hashes.items())
    finally:
        if ocr_controller._service is not None:
            ocr_controller._service.shutdown()
    print("PASS independent Python process: real restore_pins, rotation/OCR/pixels/state retained, session and source unchanged")


def check_destructive_dialog(dialog, confirm_text=None):
    assert dialog.windowFlags() & Qt.FramelessWindowHint
    assert dialog.focusWidget().text() == "取消" and dialog.focusWidget().isDefault()
    assert [b.text() for b in dialog.findChildren(QPushButton)
            if b.property("class") == "destructive"] == [confirm_text or dialog.windowTitle()]
    return 0


def check_close_keys(app):
    def press():
        dialog = app.activeModalWidget()
        try:
            focus.append(dialog.focusWidget().text())
            if tab:
                QTest.keyClick(dialog.focusWidget(), Qt.Key_Tab)
                focus.append(dialog.focusWidget().text())
            QTest.keyClick(dialog.focusWidget(), button)
            results.append((dialog.isVisible(), dialog.result()))
        finally:
            if dialog.isVisible():
                dialog.reject()

    for mode in ("light", "dark"):
        apply_theme(app, mode)
        window = pin.PinWindow(sample())
        window.show()
        flush(app)
        for tab, button in ((False, Qt.Key_Return), (False, Qt.Key_Enter),
                            (False, Qt.Key_Escape), (True, Qt.Key_Return)):
            focus, results = [], []
            QTimer.singleShot(30, press)
            closed = window.close()
            if tab:
                assert focus == ["取消", "关闭贴图"] and results == [(False, QDialog.Accepted)]
                assert closed and not window.isVisible()
            else:
                assert focus == ["取消"] and results == [(False, QDialog.Rejected)]
                assert not closed and window.isVisible()
        flush(app)
    print("PASS close pin: Return, keypad Enter and Esc keep pin; Tab then Return closes")


def check_reduced_motion(app):
    with patch("ui.motion.motion_enabled", return_value=False):
        check_close_keys(app)
        for window in (pin.PinWindow(sample()), pin.PinTextWindow("text")):
            closed = []
            window.closed.connect(closed.append)
            window.show()
            with patch("pin.window._ConfirmDialog.exec") as confirm:
                key(window, Qt.Key_W, Qt.ControlModifier)
                confirm.assert_not_called()
                assert window.isVisible()
            window.set_opacity(.6)
            window.hide()
            flush(app)
            assert not closed
            window.show()
            assert abs(window.windowOpacity() - .6) < .01
            with patch("pin.window._ConfirmDialog.exec", check_destructive_dialog):
                assert not window.close() and window.isVisible()
            window._allow_close = True
            window.close()
            window.close()
            assert closed == [window]
            flush(app)
            assert len(closed) == 1
    print("PASS reduced motion: hide retains pins, cancel keeps content, repeated close emits closed once")


def main():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    check_reduced_motion(app)
    with patch("pin.save_pins", return_value=False), patch(
            "pin._ConfirmDialog.exec", lambda dialog: check_destructive_dialog(dialog, "放弃更改并退出")):
        assert not pin.shutdown_pins()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    engine = Engine()
    service = ocr_controller._Service(app)
    checks = []
    try:
        with TemporaryDirectory(prefix="pin-qt-") as folder:
            directory = Path(folder)
            settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
            settings.setValue("ocr/auto_pin", False)
            settings.setValue("ocr/direct_copy", False)
            settings.setValue("screenshot_dir", str(directory))
            with (patch("pin.data_directory", return_value=directory),
                  patch("settings.data_directory", return_value=directory),
                  patch("settings.get_settings", return_value=settings),
                  patch("ui.motion.motion_enabled", return_value=True),
                  patch.object(ocr_controller, "_get_service", return_value=service),
                  patch.object(ocr_controller, "OCREngine", return_value=engine),
                  patch("pin.window._ConfirmDialog.exec", side_effect=AssertionError("空白双击不应弹确认")) as confirm,
                  patch("pin.show_message") as pin_message,
                  patch("pin.window.show_message") as window_message,
                  patch("pin.show_toast") as pin_toast,
                  patch("ocr.layer.show_toast") as text_toast):
                check_multiline(app)
                check_selection_after_menu(app)
                checks.append("OCR forward/reverse multiline, rotation, Esc, context menu, Ctrl+C, change row and clear")
                for dpr in (1.0, 1.5):
                    source = sample(dpr)
                    document = OCRDocument(results(), source.toImage())
                    window = pin.show_pin(source, QPoint(160, 120), document)
                    window.zoom(1.25)
                    window.set_opacity(.6)
                    flush(app, 180)
                    original_pos, original_size = window.pos(), window.size()
                    for digit, clockwise in ((Qt.Key_1, False), (Qt.Key_2, True)):
                        key(window, digit)
                        assert pixels(window.image().toImage()) == pixels(rotated(source, clockwise))
                        assert window._scale == 1.25 and window._opacity == .6
                        view = window._content
                        mapped = view.viewportTransform().mapRect(view.scene().sceneRect())
                        d = window.devicePixelRatioF()
                        assert ceil(mapped.width()) == ceil(126 * 1.25 / d)
                        assert ceil(mapped.height()) == ceil(216 * 1.25 / d)
                        assert view.viewport().rect().contains(mapped.toAlignedRect())
                        key(window, Qt.Key_C, Qt.ControlModifier)
                        assert pixels(app.clipboard().image()) == pixels(rotated(source, clockwise))
                        app.clipboard().clear()
                        menu_action(window, "复制图片")
                        assert pixels(app.clipboard().image()) == pixels(rotated(source, clockwise))
                        saved = directory / f"export-{dpr}-{digit}.png"
                        with patch("pin.window.QFileDialog.getSaveFileName",
                                   return_value=(str(saved), "PNG (*.png)")) as choose:
                            key(window, Qt.Key_S, Qt.ControlModifier)
                            suggested = Path(choose.call_args.args[2])
                            assert suggested.parent == directory and suggested.match("贴图_*.png")
                            assert pixels(QImage(str(saved))) == pixels(rotated(source, clockwise))
                            saved.unlink()
                            menu_action(window, "保存为文件")
                        assert pixels(QImage(str(saved))) == pixels(rotated(source, clockwise))
                        for _ in range(3):
                            key(window, digit)
                        assert window._rotation == 0 and window.pos() == original_pos and window.size() == original_size
                        assert pixels(window.image().toImage()) == pixels(source.toImage())
                    for zoom_key in (Qt.Key_Equal, Qt.Key_Plus):
                        key(window, zoom_key, Qt.ControlModifier)
                        assert window._scale > 1.25
                        key(window, Qt.Key_Minus, Qt.ControlModifier)
                        assert abs(window._scale - 1.25) < .001
                    key(window, Qt.Key_1)
                    key(window, Qt.Key_0, Qt.ControlModifier)
                    assert window._scale == 1 and window._rotation == 0 and window._opacity == .6
                    window.zoom(1.25)
                    key(window, Qt.Key_1, Qt.KeypadModifier)
                    assert window._rotation == 0
                    key(window, Qt.Key_L)
                    key(window, Qt.Key_1)
                    assert window._rotation == 0 and window._locked
                    view = window._content.viewport()
                    blank = view.rect().center()
                    QTest.mouseClick(view, Qt.LeftButton, pos=blank)
                    QTest.mouseDClick(view, Qt.LeftButton, pos=blank)
                    QTest.mouseRelease(view, Qt.LeftButton, pos=blank)
                    assert not window._closing and not window._allow_close
                    point = check_alignment(window)
                    app.clipboard().clear()
                    QTest.mouseClick(view, Qt.LeftButton, pos=point)
                    QTest.mouseDClick(view, Qt.LeftButton, pos=point)
                    QTest.mouseRelease(view, Qt.LeftButton, pos=point)
                    assert app.clipboard().text() == "GridStruct"
                    text_toast.reset_mock()
                    key(window, Qt.Key_L)
                    edge = point
                    while window._content._on_text(edge):
                        edge += QPoint(0, 1)
                    QTest.mouseClick(view, Qt.LeftButton, pos=edge - QPoint(0, 1))
                    QTest.mouseDClick(view, Qt.LeftButton, pos=edge)
                    QTest.mouseRelease(view, Qt.LeftButton, pos=edge)
                    assert not window._closing and not window._allow_close
                    QTest.mouseClick(view, Qt.LeftButton, pos=blank)
                    assert window._content.scene().focusItem() is None
                    assert not window._text_layer.childItems()[0].textCursor().hasSelection()
                    menu_action(window, "复制这一行", check_alignment(window))
                    assert document.focused_ids and window._content.scene().focusItem() is None
                    QTest.mouseClick(view, Qt.LeftButton, pos=blank)
                    assert not document.focused_ids
                    before = window.pos()
                    key(window, Qt.Key_Right)
                    assert window.pos() == before + QPoint(1, 0)
                    for angle in (0, 90, 180, 270):
                        assert window._rotation == angle
                        point = check_alignment(window)
                        view = window._content.viewport()
                        QTest.mouseClick(view, Qt.LeftButton, pos=point)
                        assert isinstance(window._content.scene().focusItem(), QGraphicsTextItem)
                        app.clipboard().clear()
                        QTest.mouseDClick(view, Qt.LeftButton, pos=point)
                        QTest.mouseRelease(view, Qt.LeftButton, pos=point)
                        assert not window._closing and app.clipboard().text() == "GridStruct"
                        item = window._content.scene().focusItem()
                        cursor = item.textCursor()
                        cursor.setPosition(0)
                        cursor.setPosition(4, cursor.MoveMode.KeepAnchor)
                        item.setTextCursor(cursor)
                        app.clipboard().clear()
                        key(window, Qt.Key_C, Qt.ControlModifier)
                        assert app.clipboard().text() == "Grid"
                        assert text_toast.call_args.kwargs["anchor"] is window
                        text_toast.reset_mock()
                        key(window, Qt.Key_2)
                    key(window, Qt.Key_2)
                    for mode in ("light", "dark"):
                        apply_theme(app, mode)
                        menu_action(window, "逆时针旋转")
                        assert window._rotation == 0
                        menu_action(window, "顺时针旋转")
                        assert window._rotation == 90
                        flush(app, 180)
                        assert window.grab().save(str(OUTPUT / f"rotation-{mode}-dpr-{dpr}.png"))
                    for angle in (90, 180, 270, 0):
                        if angle != 90:
                            window = pin.show_pin(source, document=document)
                            window.zoom(1.25)
                            for _ in range(angle // 90):
                                key(window, Qt.Key_2)
                        check_alignment(window)
                        closed = []
                        window.closed.connect(closed.append)
                        view = window._content.viewport()
                        QTest.mouseClick(view, Qt.LeftButton, pos=view.rect().center())
                        QTest.mouseDClick(view, Qt.LeftButton, pos=view.rect().center())
                        flush(app, 180)
                        assert len(closed) == 1
                    checks.append(f"DPR {dpr}: four rotations, copy/save, OCR double click copies, blank closes")

                window = pin.show_pin(sample())
                QTest.mouseDClick(window._content.viewport(), Qt.LeftButton, pos=QPoint(30, 20))
                flush(app, 180)
                assert not pin._open_pins

                source = sample(1.25)
                polygon = ((130, 95), (210, 94), (210, 116), (130, 117))
                line = OCRResult(QRect(104, 75, 64, 19), "GridStruct", .99, polygon=polygon)
                window = pin.show_pin(source, document=OCRDocument([line], source.toImage()))
                window.zoom(.5)
                flush(app)
                view = window._content.viewport()
                for _ in range(4):
                    point = check_alignment(window)
                    app.clipboard().clear()
                    QTest.mouseClick(view, Qt.LeftButton, pos=point)
                    QTest.mouseDClick(view, Qt.LeftButton, pos=point)
                    QTest.mouseRelease(view, Qt.LeftButton, pos=point)
                    assert app.clipboard().text() == "GridStruct" and not window._closing
                    key(window, Qt.Key_2)
                text_toast.reset_mock()
                blank = view.rect().center()
                QTest.mouseClick(view, Qt.LeftButton, pos=blank)
                QTest.mouseDClick(view, Qt.LeftButton, pos=blank)
                assert window._closing
                key(window, Qt.Key_Space)
                assert not hasattr(window, "annotation")
                with patch("pin.window.QMenu") as menu:
                    window._show_menu(window.pos())
                    menu.assert_not_called()
                flush(app, 180)
                assert not pin._open_pins
                checks.append("locked pin, 1px jitter, blank focus reset, DPR 1.25 polygon at 50%, fade guard")

                text = pin.show_text_pin("text")
                QTest.mouseDClick(text._content.viewport(), Qt.LeftButton, pos=QPoint(6, 6))
                assert text._content.isReadOnly() and not text._closing
                text._edit_text()
                key(text, Qt.Key_1)
                key(text, Qt.Key_2)
                assert "12" in text._content.toPlainText() and "rotation" not in text.state()
                key(text, Qt.Key_Escape)
                assert text._content.isReadOnly() and text.isVisible() and "12" in text.state()["text"]
                saved = directory / "note.txt"
                with patch("pin.window.QFileDialog.getSaveFileName", return_value=(str(saved), "")) as choose:
                    key(text, Qt.Key_S, Qt.ControlModifier)
                    suggested = Path(choose.call_args.args[2])
                    assert suggested.parent == directory and suggested.match("贴图_*.txt")
                    assert saved.read_text(encoding="utf-8") == text.state()["text"]
                text._edit_text()
                menu_action(text, "完成编辑")
                assert text._content.isReadOnly() and text.isVisible() and "12" in text.state()["text"]
                text.zoom(1.6)
                size = text.size()
                pixels_before = text._content.document().defaultFont().pixelSize()
                close_session(app)
                assert pin.restore_pins()
                text, = pin._open_pins
                for mode in ("dark", "light"):
                    apply_theme(app, mode)
                    flush(app)
                    assert text.size() == size
                    assert text._content.document().defaultFont().pixelSize() == pixels_before
                text._allow_close = True
                text.close()
                flush(app, 180)
                checks.append("editable text pins retain numeric input; text pins have no rotation")

                confirm.side_effect = None
                confirm.return_value = 1
                for route in ("Esc", "context", "window"):
                    source = sample()
                    window = pin.show_pin(source, document=OCRDocument(results(), source.toImage()))
                    QTest.mouseClick(window._content.viewport(), Qt.LeftButton, pos=check_alignment(window))
                    closed = []
                    window.closed.connect(closed.append)
                    if route == "Esc":
                        key(window, Qt.Key_Escape)
                    elif route == "context":
                        menu_action(window, "关闭贴图")
                    else:
                        window.close()
                    flush(app, 180)
                    assert len(closed) == 1, route
                assert not any(mock.called for mock in (pin_message, window_message, pin_toast, text_toast))
                assert confirm.call_count == 3
                confirm.side_effect = AssertionError("空白双击不应弹确认")
                checks.append("Esc, context menu and QWidget.close preserve confirmation")

                source = sample(1.5)
                document = OCRDocument(results(), source.toImage())
                document.set_draft("人工校正保留")
                window = pin.show_pin(source, QPoint(180, 150), document)
                assert pin.save_pins()
                stored_image = directory / "pins" / f"{window.pin_id}.png"
                original_hash = sha256(stored_image.read_bytes()).hexdigest()
                window.zoom(1.25)
                window.set_opacity(.6)
                key(window, Qt.Key_1)
                expected = window.state()
                expected_pixels = pixels(window.image().toImage())
                close_session(app)
                assert sha256(stored_image.read_bytes()).hexdigest() == original_hash
                session_path = directory / "pins" / "session.json"
                session_hash = sha256(session_path.read_bytes()).hexdigest()
                probe = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--restore-probe", str(directory)],
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "QT_QPA_PLATFORM": "offscreen"},
                    capture_output=True, text=True, timeout=20, check=False)
                assert probe.returncode == 0, probe.stdout + probe.stderr
                assert "PASS independent Python process" in probe.stdout
                print(probe.stdout.strip())
                assert sha256(session_path.read_bytes()).hexdigest() == session_hash
                assert sha256(stored_image.read_bytes()).hexdigest() == original_hash
                assert pin.restore_pins()
                restored = pin._open_pins[0]
                assert not restored.frameGeometry().intersects(visible_toast(restored).frameGeometry())
                assert restored.state() == expected
                assert pixels(restored.image().toImage()) == expected_pixels
                assert restored._document.draft == document.draft
                check_alignment(restored)
                close_session(app)
                session = directory / "pins" / "session.json"
                legacy = json.loads(session.read_text(encoding="utf-8"))
                for field in ("rotation", "px", "monitor"):
                    legacy["pins"][0].pop(field)
                session.write_text(json.dumps(legacy), encoding="utf-8")
                assert pin.restore_pins()
                restored = pin._open_pins[0]
                assert restored._rotation == 0 and pixels(restored.image().toImage()) == pixels(source.toImage())
                assert sha256(stored_image.read_bytes()).hexdigest() == original_hash
                restored._allow_close = True
                restored.close()
                flush(app, 180)
                checks.append("shutdown/save/restore preserves rotation, scale, opacity, position and OCR draft; source PNG hash unchanged; legacy session accepted")

                source = sample(1.5)
                window = pin.show_pin(source, QPoint(180, 150))
                window.zoom(1.25)
                window.set_opacity(.6)
                key(window, Qt.Key_2)
                before = window.state()
                expected_image = pixels(rotated(source))
                # Space 与 Return 都走窗口快捷键，让真实标注画布和 finished 信号完成替换。
                key(window, Qt.Key_Space)
                annotation = window.annotation
                assert annotation.isVisible() and not window.isVisible()
                assert annotation._canvas._bg_pixmap.devicePixelRatio() == source.devicePixelRatio()
                assert annotation._canvas.viewport().mapToGlobal(QPoint()) == window.content_position()
                assert pixels(annotation._canvas._bg_pixmap.toImage()) == expected_image
                assert pixels(annotation._canvas.render_to_pixmap().toImage()) == expected_image
                QTest.keyClick(annotation, Qt.Key_Return)
                flush(app, 180)
                assert len(pin._open_pins) == 1
                replacement = pin._open_pins[0]
                assert replacement._rotation == 0 and replacement.pin_id != before["id"]
                assert pixels(replacement.image().toImage()) == expected_image
                assert pixels(app.clipboard().image()) == expected_image
                for field in ("x", "y", "px", "monitor", "scale", "opacity", "topmost", "locked"):
                    assert replacement.state()[field] == before[field], field
                assert pin_toast.call_count == 1 and pin_toast.call_args.kwargs["anchor"] is replacement
                pin_toast.reset_mock()
                replacement._allow_close = True
                replacement.close()
                flush(app, 180)
                assert not pin_toast.called
                checks.append("Space → real AnnotationWindow → Return: oriented canvas, replacement has zero rotation, no double turn, placement/scale/opacity retained")

                for raw_results in (None, [], results()):
                    source = sample(1.25)
                    document = OCRDocument(raw_results, source.toImage()) if raw_results is not None else None
                    window = pin.show_pin(source, QPoint(150, 120), document)
                    assert pin.save_pins()
                    window.zoom(1.25)
                    key(window, Qt.Key_2)
                    expected_image = pixels(rotated(source))
                    before = window.geometry()
                    old_id = window.pin_id
                    with patch("table.open_table") as table:
                        menu_action(window, "表格识别")
                        image, raw = table.call_args.args
                        assert pixels(image.toImage()) == expected_image and raw is None
                        assert table.call_args.kwargs == {"initial_mode": "table"} and window._rotation == 90
                    plan = Plan()
                    engine.plans.append(plan)
                    if document:
                        base, layer = window._base, window._text_layer
                        with patch("pin.window._ConfirmDialog.exec", check_destructive_dialog), \
                                patch("pin.window._ConfirmDialog", wraps=pin.window._ConfirmDialog) as cancel:
                            menu_action(window, "重新识别")
                            cancel.assert_called_once()
                            assert cancel.call_args.kwargs["destructive"] is True
                        assert window._rotation == 90 and window._base is base and window.pin_id == old_id
                        assert window._document is document and window._text_layer is layer
                        with patch("pin.window._ConfirmDialog.exec", return_value=1):
                            menu_action(window, "重新识别")
                    else:
                        with patch("pin.window._ConfirmDialog.exec") as dialog:
                            menu_action(window, "文字识别")
                            dialog.assert_not_called()
                    assert window._document is None and window._text_layer is None
                    assert window._rotation == 0 and window.pin_id != old_id
                    assert window.geometry() == before and window._scale == 1.25
                    assert window._content.scene().sceneRect().size() == window._base.deviceIndependentSize()
                    plan.release.set()
                    wait_for(app, lambda: window._document is not None, "正向 OCR 未完成")
                    assert pixels(plan.image) == expected_image and plan.image.devicePixelRatio() == 1.25
                    check_alignment(window)
                    expected = window.state()
                    close_session(app)
                    assert pin.restore_pins()
                    restored = pin._open_pins[0]
                    assert restored.state() == expected and pixels(restored.image().toImage()) == expected_image
                    with patch("table.open_table") as table:
                        menu_action(restored, "表格识别")
                        assert table.call_args.kwargs["text_document"] is restored._document
                        assert table.call_args.kwargs["initial_mode"] == "table"
                        assert table.call_args.args[1] == restored._document.raw_results
                    check_alignment(restored)
                    restored._allow_close = True
                    restored.close()
                    flush(app, 180)
                checks.append("rotated table input, manual OCR and rerun, oriented PNG and OCR restored")

                rotating = Plan()
                engine.plans.append(rotating)
                window = pin.show_pin(sample(1.5))
                window.recognize_in_background()
                wait_for(app, lambda: window._ocr_controller.state == "recognizing", "后台识别未开始")
                pending = visible_toast(window)
                assert pending.findChild(QLabel).text()
                key(window, Qt.Key_2)
                assert visible_toast(window) is pending
                with patch.object(T, "PIN_HUD_MS", 80):
                    rotating.release.set()
                    wait_for(app, lambda: window._document is not None, "旋转后 OCR 结果未交付")
                check_alignment(window)
                result = visible_toast(window)
                assert result is not pending
                window._rotate(-90)
                assert visible_toast(window) is result
                wait_for(app, lambda: not window.findChildren(AppToast), "旋转后结果提示没有按时消失")
                window._allow_close = True
                window.close()
                flush(app, 180)

                closing = Plan()
                engine.plans.append(closing)
                window = pin.show_pin(sample())
                window.setAttribute(Qt.WA_DeleteOnClose, False)
                window.recognize_in_background()
                wait_for(app, lambda: window._ocr_controller.state == "recognizing", "关闭前识别未开始")
                request = window._ocr_controller._request
                delivered = []
                window._ocr_controller.recognized.connect(delivered.append)
                QTest.mouseDClick(window._content.viewport(), Qt.LeftButton, pos=QPoint(30, 20))
                assert request.cancelled.is_set() and not window._ocr_controller.running
                hud = visible_toast(window)
                before_close = hud.findChild(QLabel).text()
                closing.release.set()
                wait_for(app, lambda: service.active is None, "关闭后的后台任务未结束")
                flush(app, 180)
                assert window._closed and window._document is None and not delivered
                assert not hud.isVisible() and window.findChildren(AppToast) == [hud]
                assert hud.findChild(QLabel).text() == before_close
                window.deleteLater()
                flush(app)

                failed, retry = Plan("合成识别失败"), Plan()
                engine.plans.extend([failed, retry])
                source = sample()
                window = pin.show_pin(source, document=OCRDocument(results(), source.toImage()))
                window._ocr_controller.start(source, automatic=True)
                assert window._text_layer is None
                failed.release.set()
                wait_for(app, lambda: window._ocr_controller.state == "failed", "失败状态未交付")
                message = visible_toast(window).findChild(QLabel).text()
                assert "识别失败" in message and "合成识别失败" not in message
                menu_action(window, "文字识别")
                assert visible_toast(window).findChild(QLabel).text()
                retry.release.set()
                wait_for(app, lambda: window._document is not None, "右键重试未完成")
                window._allow_close = True
                window.close()
                flush(app, 180)
                assert not any(mock.called for mock in (pin_message, window_message, pin_toast, text_toast))
                checks.append("real OCR QThread/controller with synthetic engine: rotate during inference, immediate cancel, ignored late callback, failure, retry")
                assert not pin._open_pins
    finally:
        for plan in engine.plans:
            plan.release.set()
        service.shutdown()
    for check in checks:
        print("PASS", check)
    print(f"PASS {len(checks)} groups; screenshots: {OUTPUT}")
    print("LIMIT: offscreen Qt with synthetic OCR engine; Windows desktop/DPI/input and real model acceptance remain pending")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--restore-probe":
        restore_probe(sys.argv[2])
    else:
        main()
