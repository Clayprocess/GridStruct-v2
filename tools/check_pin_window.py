"""实绘贴图、托盘和文字菜单，检查主题切换、动作图标和中性选中底。"""

import os
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QTextEdit, QToolButton

from check_pin_interactions import sample
from capture import ScreenManager
from pin.window import PinWindow, PinTextWindow
from styles import apply_theme, tokens as T
from tray import create_tray
from ui import AppToast, install_theme_updates
from ui.icons import _SymbolEngine


def check_menu(menu, mode):
    menu.popup(QPoint())
    try:
        check_menu_rows(menu, mode)
    finally:
        menu.close()


def check_menu_rows(menu, mode):
    actions = [a for a in menu.actions() if not a.isSeparator()]
    assert actions
    for action in actions:
        if not action.text().removesuffix("%").isdigit():
            assert not action.icon().isNull(), action.text()
    current = next(a for a in actions if a.isEnabled() and not a.isChecked())
    menu.setActiveAction(current)
    QApplication.processEvents()
    image = menu.grab().toImage()
    assert menu.testAttribute(Qt.WA_TranslucentBackground)
    assert image.pixelColor(0, 0).alpha() < 128
    for action in actions:
        row = menu.actionGeometry(action)
        assert row.height() >= 30, (action.text(), row)
        if action == current or action.isChecked():
            role = "selected" if action.isChecked() else "hover"
            color = QColor(T.GEMINI[mode][role])
            # actionGeometry 是逻辑坐标，抓图按物理像素读取。分别换算行的两端，右端不含。
            scale = image.devicePixelRatio()
            left = (row.topLeft() * scale).x()
            right = ((row.bottomRight() + QPoint(1, 1)) * scale).x()
            y = (row.center() * scale).y()
            assert sum(image.pixelColor(x, y) == color for x in range(left, right)) > (right - left) // 3


@contextmanager
def closing_pin(window):
    try:
        yield window
    finally:
        window._allow_close = True
        window.close()


def check_zoom_then_capture(app):
    manager = ScreenManager.instance()
    with patch("ui.motion.motion_enabled", return_value=False), closing_pin(PinWindow(sample())) as pin:
        pin.show()
        pin.zoom(1.1)
        toast = pin.findChild(AppToast)
        assert toast.isVisible() and toast.findChild(QLabel).text() == "110%"
        assert not pin.frameGeometry().intersects(toast.frameGeometry())
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    # 锚点销毁后，下一次截图和录制仍要能读取屏幕管理器缓存的 QScreen。
    assert manager.screen_at(QPoint()).geometry() == app.primaryScreen().geometry()


def check_external_toast(app, tray):
    for width, height in ((110, 38), (48, 32)):
        source = QPixmap(width, height)
        source.fill(QColor(T.PAPER_BACKGROUND))
        with closing_pin(PinWindow(source)) as pin:
            pin.show()
            pin.set_click_through(True)
            hud = pin.findChild(AppToast)
            label = hud.findChild(QLabel)
            bounds = app.primaryScreen().availableGeometry()
            for corner in (bounds.topLeft(), bounds.bottomRight() - pin.rect().bottomRight()):
                pin.move_content_to(corner + QPoint(7, 7) / pin.devicePixelRatioF())
                app.processEvents()
                assert hud.isVisible() and hud.isWindow() and hud.windowFlags() & Qt.WindowTransparentForInput
                assert bounds.contains(hud.frameGeometry()) and not pin.frameGeometry().intersects(hud.frameGeometry())
                assert "托盘图标 → 取消所有贴图鼠标穿透" in label.text()
                assert label.height() >= label.sizeHint().height()
                assert hud.grab().toImage().pixelColor(6, hud.height() // 2).alpha() > 128
                assert label.contentsRect().width() >= label.fontMetrics().horizontalAdvance(label.text().splitlines()[-1])
                assert pin.grab().toImage().pixelColor(7, 7) == QColor(T.PAPER_BACKGROUND)
            pin.hide()
            assert not hud.isVisible()

    # 没有图外空间的整屏贴图由托盘指引，不向桌面实际发送通知。
    full = QPixmap(bounds.size() * app.primaryScreen().devicePixelRatio())
    full.fill(QColor(T.PAPER_BACKGROUND))
    with closing_pin(PinWindow(full)) as pin:
        pin.move_content_to(bounds.topLeft())
        pin.show()
        with patch.object(tray, "showMessage") as notify:
            pin.set_click_through(True)
            assert not pin.findChild(AppToast).isVisible()
            notify.assert_called_once()
            assert "取消所有贴图鼠标穿透" in notify.call_args.args[1]


def check_arrow_menu(app, mode):
    from check_ocr_capture_card import open_window, sample as screenshot, flush
    window, _ = open_window(app, screenshot(), mode=mode)
    try:
        window.select_tool("arrow")
        flush(app)
        check_arrow_options(window, mode)
    finally:
        window.close()
        flush(app)


def check_arrow_options(window, mode):
    options = window._toolbar._options
    menu = next(b.menu() for b in options.findChildren(QToolButton) if b.toolTip() == "更多选项")
    menus = [a.menu() for a in menu.actions() if a.menu()]
    assert len(menus) == 2
    for submenu in menus:
        assert [a.text() for a in submenu.actions()] == ["无", "线形", "实心"]
        check_menu(submenu, mode)
        size = QSize(16, 16)
        plain, opened, filled = [a.icon().pixmap(size, 1.0).toImage() for a in submenu.actions()]
        assert plain.size() == opened.size() == filled.size() == size
        assert plain != opened and plain != filled
        # 忽略抗锯齿微差，检查半透明阈值下的轮廓，以及箭头内部连续两行的开口。
        difference = sum((opened.pixelColor(x, y).alpha() >= 128) != (filled.pixelColor(x, y).alpha() >= 128)
                         for y in range(16) for x in range(16))
        assert difference >= 24, (mode, submenu.title(), difference)
        # 两翼应同时可见且朝向正确，不能靠删掉整个箭头来扩大差异。
        wing = 6 if submenu.title() == "起点样式" else 9
        assert all(opened.pixelColor(wing, y).alpha() >= 128 for y in (4, 11)), submenu.title()
        for y in (7, 8):
            for x in range(6, 10):
                assert opened.pixelColor(x, y).alpha() <= 16, (mode, submenu.title(), x, y)
                assert filled.pixelColor(x, y).alpha() >= 240, (mode, submenu.title(), x, y)


def main():
    app = QApplication([])
    try:
        check_windows(app)
    finally:
        app.aboutToQuit.emit()


def check_windows(app):
    install_theme_updates(app)
    apply_theme(app, "light")
    tray = create_tray(app, dict.fromkeys(
        ("screenshot", "record", "document", "selection", "pin", "restore_pin_input", "settings", "update", "about", "exit"),
        lambda: None))
    check_zoom_then_capture(app)
    check_external_toast(app, tray)
    tray.set_hotkey("screenshot", "Ctrl+1")
    editor = QTextEdit("GridStruct")
    editor.selectAll()
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        requests = set()
        names = set()
        draw = _SymbolEngine._pixmap

        def record(engine, pixels, state, on, scale):
            names.add(engine.name)
            requests.add((pixels.width() / scale, pixels.height() / scale))
            return draw(engine, pixels, state, on, scale)

        with patch.object(_SymbolEngine, "_pixmap", record):
            check_menu(tray.contextMenu(), mode)
        assert "record" in names and "circle" not in names
        assert requests == {(T.ICON_SIZE, T.ICON_SIZE)}, requests
        check_arrow_menu(app, mode)
        assert tray.contextMenu().actions()[0].text().endswith("Ctrl+1")
        check_menu(editor.createStandardContextMenu(), mode)
        for kind, content in ((PinWindow, sample()), (PinTextWindow, "GridStruct")):
            with closing_pin(kind(content)) as window:
                window.show()
                app.processEvents()
                menu = window._build_menu()
                check_menu(menu, mode)
                submenus = {a.text(): a.menu() for a in menu.actions() if a.menu()}
                assert "不透明度" in submenus
                if window.kind == "image":
                    assert "缩放" in submenus
                    keys = {a.text(): a.shortcut().toString() for a in menu.actions()}
                    assert keys["逆时针旋转 90°"] == "1" and keys["顺时针旋转 90°"] == "2"
                    assert keys["保存为文件"] == "Ctrl+S" and keys["复制图片"] == "Ctrl+C"
                    assert "逆时针旋转 90° (1)" in window._content.toolTip()
                    assert "顺时针旋转 90° (2)" in window._content.toolTip()
                for submenu in submenus.values():
                    check_menu(submenu, mode)
    print("PASS 图片与文字贴图、透明度、托盘与编辑菜单明暗渲染、圆角、图标和中性高亮")


if __name__ == "__main__":
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        main()
