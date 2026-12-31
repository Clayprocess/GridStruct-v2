"""离屏操作真实设置页，覆盖搜索中断、快捷键录入、即时保存与销毁。"""

from contextlib import ExitStack
import ctypes
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QOperatingSystemVersion, QPoint, QPointF, QRect, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

import translation as tr
from settings import SettingsDialog, VERSION
from tools.check_translation_package import OfflineInstall
from tools.check_translation_ui import wait
from styles import apply_theme, tokens as T
from ui import AppButton, FramelessChrome, MessageDialog


def click(dialog, item):
    center = item.mapToScene(item.boundingRect().center()).toPoint()
    QTest.mouseClick(dialog._view, Qt.LeftButton, Qt.NoModifier, center)
    QTest.qWait(30)


def bounds(dialog, item):
    return item.mapRectToItem(dialog._root, item.boundingRect())


def check_navigation_hover(app):
    def pixel(frame, position):
        return frame.pixelColor(position * frame.devicePixelRatio()).getRgb()[:3]

    with patch("ui.motion.motion_enabled", return_value=True):
        apply_theme(app, "light")
        dialog = SettingsDialog()
        dialog._theme.setCurrentIndex(dialog._theme.findData("light"))
        dialog.show()
        view = dialog._view
        QTest.qWait(T.MOTION_BASE + 50)
        items = dialog._item("search").parentItem().childItems()
        current, nav = [item for item in items if item.objectName() in ("nav0", "nav1")]
        area = bounds(dialog, dialog._item("sidebar"))
        rect = bounds(dialog, nav)
        point = rect.center().toPoint()
        away = bounds(dialog, current).center().toPoint()
        assert current.property("chosen") and not nav.property("chosen")
        assert area.contains(rect) and area.contains(away)
        # 紧凑布局的文字可能延伸到按钮右端，取左边缘与图标间的留白。
        icon, label = nav.property("contentItem").childItems()
        sample = QPoint(round((rect.left() + bounds(dialog, icon).left()) / 2), point.y())
        outside = QPoint(round(area.left() / 2), point.y())
        selected = QPoint(sample.x(), away.y())
        pills = []
        for control in (dialog._theme,):
            box = bounds(dialog, control)
            pills.append((control, QPoint(round(box.left() + T.GEMINI_METRICS["small"]), round(box.center().y()))))

        def hover_cycle(control, pos, mode, idle, hover):
            center = bounds(dialog, control).center().toPoint()
            assert not control.property("hovered") and pixel(view.grabFramebuffer(), pos) == idle
            # 透明黑与悬停色插值时首尾帧正常，中间帧却比选中项更暗。
            for target in (center, away):
                move = QMouseEvent(QEvent.MouseMove, target, view.mapToGlobal(target),
                                   Qt.NoButton, Qt.NoButton, Qt.NoModifier)
                QCoreApplication.sendEvent(view, move)
                assert control.property("hovered") == (target == center)
                transition = False
                for _ in range(0, T.MOTION_BASE + 32, 16):
                    QTest.qWait(16)
                    frame = view.grabFramebuffer()
                    rgb = pixel(frame, pos)
                    assert all(min(a, b) <= v <= max(a, b) for a, b, v in zip(idle, hover, rgb)), (
                        mode, idle, rgb, hover)
                    transition |= rgb not in (idle, hover)
                assert transition, (mode, target, "未采到悬停过渡帧")
                assert rgb == (hover if target == center else idle), (mode, target, rgb)

        for mode, arrow, new in (("light", Qt.Key_Down, "dark"), ("dark", Qt.Key_Up, "light")):
            palette = T.GEMINI[mode]
            idle, hover = (QColor(palette[key]).getRgb()[:3] for key in ("sidebar", "hover"))
            hover_cycle(nav, sample, mode, idle, hover)
            click(dialog, dialog._theme)
            assert dialog._theme.property("down")
            QTest.keyClick(view, arrow)
            QTest.keyClick(view, Qt.Key_Return)
            assert app.property("theme_mode") == new and not dialog._theme.property("down")
            # 切主题时文字和侧栏立即换色，空闲项不能带着旧底色慢慢追上。
            palette = T.GEMINI[new]
            idle, active = (QColor(palette[k]).getRgb()[:3] for k in ("pill", "selected"))
            for _ in range(0, T.MOTION_BASE + 32, 16):
                frame = view.grabFramebuffer()
                assert not nav.property("hovered") and not nav.property("chosen")
                item, side = pixel(frame, sample), pixel(frame, outside)
                assert item == side == QColor(palette["sidebar"]).getRgb()[:3], (new, item, side)
                assert pixel(frame, selected) == QColor(palette["selected"]).getRgb()[:3]
                assert label.property("color") == QColor(palette["text"])
                # 下拉刚关闭时可能仍在退悬停，整段过渡必须属于新主题。
                for control, pos in pills:
                    assert control.property("contentItem").property("color") == QColor(palette["text"])
                    rgb = pixel(frame, pos)
                    assert all(min(a, b) <= v <= max(a, b) for a, b, v in zip(idle, active, rgb)), (
                        new, control.objectName(), rgb)
                QTest.qWait(16)
            for control, pos in pills:
                hover_cycle(control, pos, new, idle, active)
        dialog.reject()
        dialog.deleteLater()


def check_short_navigation():
    for width, height in ((533, 400), (480, 360), (400, 400)):
        screen = SimpleNamespace(availableGeometry=lambda: QRect(-width, 0, width, height))
        with patch.object(QApplication, "screenAt", return_value=screen):
            dialog = SettingsDialog()
        dialog.show()
        QTest.qWait(50)
        assert dialog.size() == QSize(width - 48, height - 48)
        view = dialog._view
        sidebar = dialog._item("sidebar")
        area = bounds(dialog, sidebar)
        assert sidebar.clip() and area.bottom() == dialog._root.height() - T.GEMINI_METRICS["medium"]
        assert dialog._item("save") is None and dialog._item("cancel") is None
        assert sidebar.property("contentY") == 0
        search_item = dialog._item("search")
        search = search_item.mapRectToItem(dialog._root, QRectF(0, 0, search_item.width(), search_item.height()))
        assert search.top() == dialog._root.property("topInset")
        assert dialog.childAt(search.topLeft().toPoint() + view.pos()) is view
        assert dialog.childAt(search.center().toPoint() + view.pos()) is view
        assert dialog._item("language") is None
        chrome = dialog.findChild(FramelessChrome)
        assert dialog.childAt(QPoint(round(search.center().x()), 24)) is chrome
        assert dialog.childAt(QPoint(round(dialog._root.property("sidebarWidth")) + 24, 24)) is chrome
        nav = [c for c in dialog._item("search").parentItem().childItems() if c.objectName().startswith("nav")]
        assert len(nav) == 7
        for index in (*range(7), *range(5, -1, -1)):
            if index != dialog._root.property("page"):
                QTest.keyClick(view, Qt.Key_Down if index > dialog._root.property("page") else Qt.Key_Up)
            QTest.qWait(20)
            item = nav[index]
            rect = bounds(dialog, item)
            assert item.hasActiveFocus() and area.contains(rect), (index, rect, area)
            # 导航底部不再有动作按钮，每一行都必须可点击。
            # 点回第一项会自动滚到搜索框，选择最近的可见邻项，避免沿用滚动前的坐标。
            neighbor = min((c for c in nav if c is not item and area.contains(bounds(dialog, c))),
                           key=lambda c: abs(c.y() - item.y()))
            click(dialog, neighbor)
            assert dialog._root.property("page") != index
            rect = bounds(dialog, item)
            assert area.contains(rect)
            point = rect.center().toPoint()
            assert dialog.childAt(point + view.pos()) is view
            QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, point)
            assert dialog.isVisible() and not dialog.result() and dialog._root.property("page") == index
        dialog.reject()
        dialog.deleteLater()


def check_narrow_pages(app, output):
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 400, 400))
    with patch.object(QApplication, "screenAt", return_value=screen):
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    root = dialog._root
    for flag in ("windows", "feedback"):
        root.setProperty(flag, True)
    root.setProperty("packageInfo", dict(root.property("packageInfo"), canUninstall=True,
                                         canDownload=True, clearable=True))
    longest = "Meta+Ctrl+Alt+Shift+Print"
    dialog._hotkeys["document"].setKeySequence(longest)
    dialog._hotkeys["document"].setProperty("unavailable", longest)
    dialog._hotkeys["selection"].setKeySequence("Ctrl+Shift+D")
    dialog._hotkeys["toggle_pins"].setKeySequence("Ctrl+Shift+P")
    dialog.show()
    assert dialog.size() == QSize(352, 352)
    scroll = dialog._item("scroll")
    pages = ("theme autostart", "snapOnly guides sameColor confirmExit", "directory browse format",
             "ocrCopy ocrPin", "screenshot pin toggle_pins record document selection reset shortcutGuide",
             "selectionAuto selectionClipboard download importZip discard warmup release uninstall",
             "copyVersion update updateChannel updateSource help dataFolder teams maintainer project license notices")
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for index, names in enumerate(pages):
            root.navigate(index)
            QTest.qWait(40)
            if index == 6:
                dialog._channel.setCurrentIndex(dialog._channel.findData("custom"))
                QTest.qWait(T.MOTION_BASE + 60)
            controls = [dialog._item(name) for name in names.split()]
            if index == 4:
                clear = [c for c in scroll.findChildren(QQuickItem) if c.property("text") == "清除"
                         and c.property("glyph") == "trash"]
                assert len(clear) == 5
                controls.extend(clear)
            for control in controls:
                control.forceActiveFocus(Qt.TabFocusReason)
                QTest.qWait(20)
                # TextField 的 boundingRect 可能只含插入光标，验收整个输入热区。
                rect = control.mapRectToItem(scroll, QRectF(0, 0, control.width(), control.height()))
                assert control.isVisible() and control.hasActiveFocus(), control.objectName()
                assert rect.width() > 0 and 0 <= rect.left() < rect.right() <= scroll.width(), (index, rect)
                assert T.GEMINI_METRICS["header"] <= rect.top() < rect.bottom() <= scroll.property("availableHeight"), rect
                if control.objectName() in ("directory", "release", "copyVersion", "updateSource", "notices"):
                    assert dialog._view.grabFramebuffer().save(str(output / f"{mode}-narrow-{control.objectName()}.png"))
            if index == 2:
                directory, browse, _ = controls
                assert directory.width() >= T.GEMINI_METRICS["comboMin"]
                assert browse.y() >= directory.y() + directory.height()
                with patch("settings.dialog.QFileDialog.getExistingDirectory", return_value="D:/audit") as select:
                    click(dialog, browse)
                    select.assert_called_once()
                    assert directory.property("text") == dialog._s.value("screenshot_dir") == "D:/audit"
    dialog.reject()
    dialog.deleteLater()


def check_fade_input(dialog):
    scroll = dialog._item("scroll")
    toggle = dialog._selection_clipboard
    assert toggle.isEnabled()
    initial = toggle.isChecked()
    for target in (54, 18):
        offset = bounds(dialog, toggle).center().y() - target
        scroll.setProperty("contentY", scroll.property("contentY") + offset)
        QTest.qWait(30)
        rect = bounds(dialog, toggle)
        assert rect.center().y() == target
        if target == 18:
            assert rect.bottom() <= T.GEMINI_METRICS["caption"]
        click(dialog, toggle)
        assert toggle.isChecked() != initial, (target, rect)
    start = scroll.property("contentY")
    pos = QPoint(420, 51)
    wheel = QWheelEvent(pos, dialog._view.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    # Qt Quick 会丢弃与上次点击同为零时间戳的合成滚轮事件。
    wheel.setTimestamp(int(monotonic() * 1000))
    QCoreApplication.sendEvent(dialog._view, wheel)
    QTest.qWait(250)
    assert wheel.isAccepted() and scroll.property("contentY") < start


def window_buttons(dialog):
    flags = dialog.windowFlags()
    assert flags & Qt.FramelessWindowHint
    if isinstance(dialog, SettingsDialog):
        assert dialog.windowType() == Qt.Window and not flags & Qt.WindowStaysOnTopHint
        hints = Qt.WindowTitleHint | Qt.WindowSystemMenuHint | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint
        assert flags & hints == hints
    else:
        assert flags & Qt.WindowStaysOnTopHint and not flags & Qt.WindowTitleHint
    if hasattr(Qt, "ExpandedClientAreaHint"):
        assert not flags & (Qt.ExpandedClientAreaHint | Qt.NoTitleBarBackgroundHint)
    chrome, = dialog.findChildren(FramelessChrome, options=Qt.FindDirectChildrenOnly)
    assert chrome.geometry() == dialog.rect()
    buttons = {b.text(): b for b in chrome.findChildren(AppButton)}
    assert set(buttons) == {"最小化", "还原" if dialog.isMaximized() else "最大化", "关闭"}
    for button in buttons.values():
        assert button.isVisible() and chrome.rect().contains(button.geometry())
        assert dialog.childAt(button.geometry().center()) is button
    return buttons


def check_settings_surface(dialog, mode):
    # 整窗截图会把透明像素与底层 QWidget 合成，必须同时检查 Qt Quick 自身的帧。
    view = dialog._view
    colors = T.GEMINI[mode]
    assert dialog._root.property("color") == QColor(colors["canvas"])
    frame = view.grabFramebuffer()
    for x, role in ((48, "sidebar"), (view.width() - 20, "canvas")):
        for y in (1, view.height() - 2):
            assert frame.pixelColor(QPoint(x, y) * view.devicePixelRatioF()) == QColor(colors[role])
    assert frame.pixelColor(frame.width() - 12, frame.height() // 2) == QColor(colors["canvas"])
    if dialog.contentsMargins().isNull():
        assert not view.testAttribute(Qt.WA_TranslucentBackground)
        assert not dialog._root.property("rounded") and dialog._root.property("radius") == 0
        assert view.quickWindow().color() == QColor(colors["canvas"])
        # 只画窗口自身，避免 Quick 和底板遮住 QDialog 默认的卡片色。
        background = QPixmap(dialog.size() * dialog.devicePixelRatioF())
        background.setDevicePixelRatio(dialog.devicePixelRatioF())
        background.fill(Qt.transparent)
        dialog.render(background, renderFlags=QDialog.DrawWindowBackground)
        layers = (background.toImage(), dialog._chrome._surface.grab().toImage(), frame, dialog.grab().toImage())
        for layer, shot in enumerate(layers):
            for dx in range(6):
                for dy in range(6):
                    for x, role in ((dx, "sidebar"), (shot.width() - 1 - dx, "canvas")):
                        for y in (dy, shot.height() - 1 - dy):
                            pixel = shot.pixelColor(x, y)
                            assert pixel == QColor(colors[role]), (mode, layer, x, y, role, pixel.name())


def check_caption(app):
    win11 = SimpleNamespace(platform="win32", getwindowsversion=lambda: SimpleNamespace(build=22631))
    with patch.object(QApplication, "platformName", return_value="windows"), \
            patch("settings.dialog.sys", win11), patch("styles.theme.sys", win11), \
            patch.object(QOperatingSystemVersion, "current", return_value=QOperatingSystemVersion(
                QOperatingSystemVersion.Windows, 10, 0, 22631)), \
            patch.object(app.styleHints(), "setColorScheme", create=True) as scheme, \
            patch("styles.theme._system_is_dark", return_value=True), \
            patch("settings.dialog._read_autostart", return_value=None), \
            patch.object(ctypes, "windll", create=True) as dll:
        dll.user32.GetWindowLongW.return_value = 0
        apply_theme(app, "system")
        assert app.property("theme_mode") == "dark"
        if hasattr(Qt, "ExpandedClientAreaHint"):
            scheme.assert_called_once_with(Qt.ColorScheme.Unknown)
        apply_theme(app, "light")
        dialog = SettingsDialog()
        dialog.show()
        app.processEvents()
        assert not dialog.testAttribute(Qt.WA_TranslucentBackground) and dialog.contentsMargins().isNull()
        dialog.resize(817, 577)
        app.processEvents()
        check_settings_surface(dialog, "light")
        assert dll.user32.SetWindowLongW.call_args.args[2] & 0x00040000
        dwm = dll.dwmapi.DwmSetWindowAttribute
        assert dwm.call_args.args[1] == 33 and dwm.call_args.args[2]._obj.value == 2
        chrome = dialog.findChild(FramelessChrome)
        buttons = window_buttons(dialog)
        search_item = dialog._item("search")
        search_box = search_item.mapRectToItem(dialog._root, QRectF(0, 0, search_item.width(), search_item.height()))
        assert dialog.childAt(search_box.center().toPoint()) is dialog._view
        assert search_box.top() == max(b.geometry().bottom() + 1 for b in buttons.values()) + T.GEMINI_METRICS["small"]
        for start in (QPoint(round(search_box.center().x()), 20), QPoint(320, 20)):
            assert dialog.childAt(start) is chrome
            before = dialog.pos()
            delta = QPoint(30, 20)
            QTest.mousePress(chrome, Qt.LeftButton, pos=start)
            QTest.mouseMove(chrome, start + delta)
            QTest.mouseRelease(chrome, Qt.LeftButton, pos=start)
            assert dialog.pos() == before + delta
        # 缩窄进入 compact 态时，搜索框上方仍可拖窗，搜索框不被拦截。
        wide_sidebar = round(dialog._root.property("sidebarWidth"))
        dialog.setMinimumSize(320, 320)
        dialog.resize(340, 400)
        app.processEvents()
        compact_sidebar = round(dialog._root.property("sidebarWidth"))
        assert compact_sidebar < wide_sidebar and dialog.childAt(QPoint(compact_sidebar // 2, 20)) is chrome
        compact_search = bounds(dialog, dialog._item("search"))
        assert dialog.childAt(compact_search.center().toPoint()) is dialog._view
        dialog.resize(817, 577)
        app.processEvents()
        assert dialog._root.property("sidebarWidth") == wide_sidebar
        QTest.mouseClick(buttons["最大化"], Qt.LeftButton)
        app.processEvents()
        assert not dialog._root.property("rounded")
        assert dialog.isMaximized() and dwm.call_args.args[2]._obj.value == 1
        QTest.mouseClick(window_buttons(dialog)["还原"], Qt.LeftButton)
        app.processEvents()
        assert not dialog.isMaximized()
        app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        app.processEvents()
        assert app.property("theme_mode") == "light"
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        assert app.property("theme_mode") == "dark"
        QTest.qWait(40)
        check_settings_surface(dialog, "dark")
        if hasattr(Qt, "ExpandedClientAreaHint"):
            scheme.assert_called_with(Qt.ColorScheme.Dark)
        QTest.mouseClick(buttons["关闭"], Qt.LeftButton)
        assert not dialog.isVisible() and dialog.result() == QDialog.Rejected
        assert app.property("theme_mode") == dialog._s.value("theme") == "dark"
        if hasattr(Qt, "ExpandedClientAreaHint"):
            scheme.assert_called_with(Qt.ColorScheme.Dark)
        assert dwm.call_args.args[2]._obj.value == 2
        dll.user32.RedrawWindow.assert_not_called()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def check_corners(dialog):
    shot = dialog.grab().toImage()
    assert dialog.testAttribute(Qt.WA_TranslucentBackground)
    inset = round(dialog.contentsMargins().top() * shot.devicePixelRatio())
    assert inset > 0 and shot.pixelColor(0, 0).alpha() == 0
    for x in (inset, shot.width() - inset - 1):
        for y in (inset, shot.height() - inset - 1):
            assert shot.pixelColor(x, y).alpha() < 128
    assert shot.pixelColor(shot.width() // 2, inset + 2).alpha() == 255


def check_about_motion(app):
    from xml.etree import ElementTree

    with patch("ui.motion.motion_enabled", return_value=True), \
            patch("settings.dialog.sys", SimpleNamespace(platform=sys.platform, frozen=True)):
        dialog = SettingsDialog()
    assert dialog._item("identityVersion").property("text") == f"v{VERSION} · Windows 便携版"
    dialog.resize(920, 660)
    dialog.show()
    dialog.activateWindow()
    root = dialog._root
    hero = dialog._item("aboutHero")
    icon = dialog._item("aboutIcon")
    mist = dialog._item("aboutMist")
    QTest.qWait(80)
    root.navigate(6)
    QTest.qWait(100)
    assert hero.property("active") and 0 < hero.property("introProgress") < 1
    assert mist.property("phase") > 0
    root.navigate(0)
    assert not hero.property("active") and hero.property("introProgress") == 1
    phase = mist.property("phase")
    QTest.qWait(60)
    assert mist.property("phase") == phase
    root.navigate(6)
    assert hero.property("introProgress") == 0
    QTest.qWait(950)
    assert hero.property("introProgress") == 1
    svg = Path(__file__).resolve().parents[1] / "assets/app/gridstruct.svg"
    rects = ElementTree.parse(svg).findall(".//{*}rect")
    cells = [item for item in icon.childItems() if item.property("radius") is not None]
    assert len(cells) == len(rects) == 13
    foreground = QColor(T.GEMINI[app.property("theme_mode")]["text"])
    for cell, rect in zip(cells, rects):
        for key in ("x", "y", "width", "height", "rx"):
            actual = cell.property("radius" if key == "rx" else key)
            assert abs(actual * 256 / icon.width() - float(rect.get(key))) < 0.001
        assert cell.scale() == cell.opacity() == 1 and cell.property("color") == foreground

    assert dialog._item("advancedRow") is None and dialog._item("restoreSource") is None
    disclosure = dialog._item("sourceDisclosure")
    assert dialog._channel.isVisible() and not dialog._source.isVisible() and disclosure.height() == 0
    dialog._channel.setCurrentIndex(dialog._channel.findData("custom"))
    QTest.qWait(60)
    assert dialog._source.isVisible() and 0 < disclosure.height() < disclosure.property("expandedHeight")
    QTest.qWait(T.MOTION_BASE)
    assert disclosure.height() == disclosure.property("expandedHeight")
    dialog._channel.setCurrentIndex(dialog._channel.findData("stable"))
    QTest.qWait(T.MOTION_BASE + 60)
    assert not dialog._source.isVisible() and disclosure.height() == 0

    other = QDialog()
    other.show()
    other.activateWindow()
    QTest.qWait(60)
    assert not hero.property("active")
    other.close()
    dialog.activateWindow()
    QTest.qWait(60)
    assert hero.property("active") and hero.property("introProgress") == 1
    dialog.showMinimized()
    QTest.qWait(60)
    assert not hero.property("active")
    dialog.showNormal()
    dialog.activateWindow()
    QTest.qWait(60)
    click(dialog, icon)
    assert hero.property("sweepProgress") > -1
    dialog.hide()
    QTest.qWait(40)
    assert not hero.property("active") and hero.property("sweepProgress") == -1
    dialog.deleteLater()


def check_windows(app):
    output = Path(__file__).resolve().parents[1] / ".scratch" / "settings_frameless"
    output.mkdir(parents=True, exist_ok=True)
    with patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None):
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    dialog.resize(920, 660)
    dialog.show()
    for mode in ("light", "dark"):
        dialog._theme.setCurrentIndex(dialog._theme.findData(mode))
        colors = T.GEMINI[mode]
        for index, name in ((0, "general"), (1, "capture"), (6, "about")):
            dialog._root.navigate(index)
            QTest.qWait(40)
            window_buttons(dialog)
            assert dialog._view.geometry() == dialog.contentsRect()
            shot = dialog.grab().toImage()
            assert shot.save(str(output / f"{mode}-{name}.png"))
            if name == "about":
                assert not dialog._item("aboutHero").property("active")
                assert dialog._item("aboutHero").property("introProgress") == 1
                icon = bounds(dialog, dialog._item("aboutIcon"))
                scale = shot.devicePixelRatio()
                # 关于页固定四列，第二行第二格中心为 (100, 100)，画布正中心应留空。
                fraction = 100 / 256
                point = icon.topLeft() + QPointF(icon.width(), icon.height()) * fraction
                mark = shot.pixelColor(((point + dialog._view.pos()) * scale).toPoint())
                contrast = mark.lightness() - QColor(colors["card"]).lightness()
                assert (contrast if mode == "dark" else -contrast) > 120, (mode, mark.name())
                gap = shot.pixelColor(((icon.center() + dialog._view.pos()) * scale).toPoint())
                assert abs(gap.lightness() - mark.lightness()) > 120, (mode, gap.name())
            check_corners(dialog)
            check_settings_surface(dialog, mode)
            for x, role in ((48, "sidebar"), (460, "canvas")):
                column = round(x * shot.devicePixelRatio())
                top = dialog.contentsMargins().top()
                assert shot.pixelColor(column, round((top + 2) * shot.devicePixelRatio())) == QColor(colors[role])
        for name, message in (
            ("confirm", MessageDialog(None, "退出截图", "未保存的标注将丢失。",
                                      confirm_text="丢弃标注", destructive=True, checkbox_text="不再提醒")),
            ("notice", MessageDialog(None, "无法保存设置", "请检查文件夹权限。")),
        ):
            message.show()
            QTest.qWait(40)
            buttons = window_buttons(message)
            check_corners(message)
            heading = next(w for w in message.findChildren(QLabel) if w.property("class") == "title")
            assert heading.geometry().right() < buttons["最小化"].x()
            assert message.grab().save(str(output / f"{mode}-{name}.png"))
            if name == "notice":
                QTest.mouseClick(buttons["最大化"], Qt.LeftButton)
                app.processEvents()
                assert message.isMaximized() and heading.y() == 0
                QTest.mouseClick(window_buttons(message)["还原"], Qt.LeftButton)
                app.processEvents()
                confirm = next(b for b in message.findChildren(AppButton) if b.text() == "确定")
                assert confirm.height() == 32 and confirm.isVisible()
                assert message.childAt(confirm.mapTo(message, confirm.rect().center())) is confirm
                QTest.mouseClick(confirm, Qt.LeftButton)
                assert message.result() == QDialog.Accepted
            else:
                QTest.mouseClick(buttons["关闭"], Qt.LeftButton)
                assert message.result() == QDialog.Rejected
            assert not message.isVisible()
            message.deleteLater()
    dialog.reject()
    dialog.deleteLater()


def check_surfaces(app):
    output = Path(__file__).resolve().parents[1] / ".scratch" / "ui21"
    output.mkdir(parents=True, exist_ok=True)
    check_narrow_pages(app, output)
    with patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None):
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    area = QApplication.primaryScreen().availableGeometry()
    assert area.contains(dialog.geometry()) and dialog.geometry().center() == area.center()
    assert dialog.width() == min(920, area.width() - 48) and dialog.height() == min(660, area.height() - 48)
    dialog.show()
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        dialog.resize(920, 660)
        dialog._root.navigate(0)
        QTest.qWait(40)
        idle = dialog._view.grabFramebuffer()
        box = bounds(dialog, dialog._theme)
        edge = QPointF(box.center().x(), box.top()) * idle.devicePixelRatio()
        assert idle.pixelColor(edge.toPoint()) == QColor(T.GEMINI[mode]["pill"])
        click(dialog, dialog._theme)
        assert dialog._theme.property("down")
        picture = dialog._view.grabFramebuffer()
        assert picture.save(str(output / f"{mode}-dropdown.png"))
        corner = dialog._theme.mapToScene(dialog._theme.boundingRect().bottomLeft())
        scale = picture.width() / dialog._view.width()
        assert picture.pixelColor(round((corner.x() + 8) * scale), round((corner.y() + 24) * scale)) == QColor(
            T.GEMINI[mode]["popup"])
        point = corner.toPoint() + QPoint(44, 56)
        # 920 宽的测试窗口可能超出离屏设备范围，直接投递控件坐标，避免系统钳制鼠标。
        move = QMouseEvent(QEvent.MouseMove, point, dialog._view.mapToGlobal(point),
                           Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        QCoreApplication.sendEvent(dialog._view, move)
        QTest.qWait(40)
        assert dialog._theme.property("highlightedIndex") == 1
        hover = dialog._view.grabFramebuffer()
        assert hover.save(str(output / f"{mode}-hover.png"))
        expected = T.GEMINI[mode]["selected" if mode == "dark" else "hover"]
        assert hover.pixelColor(round((corner.x() + 8) * scale), round(point.y() * scale)) == QColor(expected)
        QTest.keyClick(dialog._view, Qt.Key_Up)
        assert dialog._theme.property("highlightedIndex") == 0
        QTest.keyClick(dialog._view, Qt.Key_Down)
        assert dialog._theme.property("highlightedIndex") == 1
        QTest.keyClick(dialog._view, Qt.Key_Escape)
        assert not dialog._theme.property("down") and dialog.isVisible()
        dialog.resize(920, 440)
        dialog._root.navigate(5)
        QTest.qWait(40)
        scroll = dialog._item("scroll")
        scroll.setProperty("contentY", 60)
        QTest.qWait(40)
        image = dialog._view.grabFramebuffer()
        assert image.save(str(output / f"{mode}-fade.png"))
        scale = image.width() / dialog._view.width()
        # 页名在不同平台的字形高度不一致，改取开关右边的卡片内边距。
        title = bounds(dialog, dialog._item("pageTitle"))
        section = dialog._selection_auto.parentItem()
        while section.objectName() != "selectionSection":
            section = section.parentItem()
        card = bounds(dialog, section)
        right = max(title.right(), bounds(dialog, dialog._selection_auto).right(),
                    bounds(dialog, dialog._selection_clipboard).right())
        x = (right + card.right()) / 2
        assert card.left() < right < x < card.right()
        assert card.top() + T.GEMINI_METRICS["cardRadius"] < 32 < 68 < card.bottom()
        colors = [image.pixelColor(round(x * scale), round(y * scale)) for y in (32, 48, 68)]
        assert colors[0] == QColor(T.GEMINI[mode]["canvas"]), colors
        assert colors[2] == QColor(T.GEMINI[mode]["card"]), colors
        assert min(colors[0].red(), colors[2].red()) < colors[1].red() < max(colors[0].red(), colors[2].red()), colors
        check_fade_input(dialog)
        for button in (dialog._theme, dialog._uninstall, dialog._discard, dialog._release, dialog._item("update")):
            assert button.height() == 32
        assert dialog._uninstall.property("glyph") == dialog._discard.property("glyph") == "trash"
    dialog.setMinimumWidth(485)
    dialog.resize(485, 440)
    QTest.qWait(50)
    for button in (dialog._download, dialog._import_zip, dialog._release, dialog._uninstall):
        assert button.mapToScene(button.boundingRect().topRight()).x() < dialog.width()
    assert dialog._uninstall.y() >= dialog._release.y() + dialog._release.height()
    assert dialog._warmup.y() == 0
    dialog.resize(920, 660)
    QTest.qWait(40)
    assert dialog._uninstall.y() == dialog._release.y()
    assert dialog._uninstall.x() >= dialog._release.x() + dialog._release.width()
    with patch.dict(os.environ, GRIDSTRUCT_UPDATE_URL=""), patch("settings.dialog.show_message") as notice:
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog._root.navigate(6)
        dialog._source.setProperty("text", "")
        dialog._item("update").click()
        dialog.reject()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        notice.assert_not_called()


def check_shared_settings(app, config):
    from table import TableDialog
    from tools.check_table_interrupt import blank

    workbench = TableDialog(blank())
    workbench.show()
    gear = next(b for b in workbench.findChildren(AppButton) if b.toolTip().startswith("设置"))
    with patch.object(app, "apply_hotkeys", return_value=None, create=True) as apply:
        dialog = SettingsDialog.open_from_tray(apply)
        QTest.mouseClick(gear, Qt.LeftButton)
        assert [w for w in app.topLevelWidgets() if isinstance(w, SettingsDialog) and w.isVisible()] == [dialog]
        dialog._hotkeys["screenshot"].setKeySequence("Ctrl+Shift+B")
        dialog.close()
        QTest.mouseClick(gear, Qt.LeftButton)
        reopened = SettingsDialog._standalone
        assert SettingsDialog.open_from_tray(apply, about=True) is reopened
        assert reopened._root.property("page") == 6 and not reopened.isModal()
        reopened._hotkeys["record"].setKeySequence("Ctrl+Shift+R")
        assert config.value("hotkey/screenshot") == apply.call_args.args[0]["screenshot"] == "Ctrl+Shift+B"
        assert config.value("hotkey/record") == "Ctrl+Shift+R"
        reopened.close()
    workbench.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def check_workbench_restart(app, output, entry):
    """两条真实入口共用安装包，只有最后的交接和退出由测试截住。"""
    from settings import check_updates
    from table import TableDialog
    from tools.check_table_interrupt import blank, result
    from tray import create_tray

    original = app.property("theme_preference")
    apply_theme(app, "light" if entry == "gear" else "dark")
    workbench = TableDialog(blank(), initial_mode="table")
    workbench.apply_analysis((), (result(QRect(0, 0, 100, 40), "1000"),))
    workbench.show()
    QTest.qWait(40)
    workbench._table.item(0, 0).setText("1024.55")
    review = workbench._review
    assert review.can_undo and review.document.rows == (("1024.55",),)
    completed = []

    def restart(dialog, action):
        click_setting(dialog, action)
        message = app.activeModalWidget()
        assert isinstance(message, MessageDialog)
        text = "".join(w.text() for w in message.findChildren(QLabel))
        assert "复制或导出" in text and "丢失" in text
        assert message.focusWidget().text() == "返回"
        assert all(b.height() == 32 for b in message.findChildren(QPushButton))
        return message

    def exercise():
        dialog = SettingsDialog._standalone
        try:
            assert isinstance(dialog, SettingsDialog)
            assert not dialog.isModal() and app.activeModalWidget() is None
            action = dialog._item("update")
            if entry == "gear":
                dialog._root.navigate(6)
                QTest.qWait(40)
                click_setting(dialog, action)
            wait(app, lambda: action.property("text") == "下载并更新", "未发现更新")
            click_setting(dialog, action)
            wait(app, lambda: action.property("text") == "立即重启更新", "未完成暂存")
            stage = dialog._stage
            prompt = restart(dialog, action)
            assert prompt.grab().save(str(output / f"restart-{entry}.png"))
            QTest.keyClick(prompt, Qt.Key_Return)
            handoff.assert_not_called()
            exit_app.assert_not_called()
            assert dialog._stage is stage and stage.directory.is_dir()
            assert workbench.isVisible() and workbench._review is review
            assert review.can_undo and review.document.rows == (("1024.55",),)
            workbench._undo()
            assert review.document.rows == (("1000",),) and not review.can_undo
            workbench._redo()
            assert review.document.rows == (("1024.55",),) and review.can_undo
            prompt = restart(dialog, action)
            confirm = next(b for b in prompt.findChildren(QPushButton) if b.text() == "继续重启")
            QTest.mouseClick(confirm, Qt.LeftButton)
            assert dialog._stage is None
            completed.append(stage)
        finally:
            dialog.reject()

    with patch("update.handoff") as handoff, patch.object(QApplication, "exit") as exit_app:
        if entry == "gear":
            gear = next(b for b in workbench.findChildren(AppButton) if b.toolTip().startswith("设置"))
            QTest.mouseClick(gear, Qt.LeftButton)
            exercise()
        else:
            workbench.showMinimized()
            tray = create_tray(app, {"update": check_updates})
            tray.contextMenu().actions()[0].trigger()
            exercise()
            tray.deleteLater()
        assert len(completed) == 1, (entry, handoff.call_count, exit_app.call_count)
        handoff.assert_called_once_with(completed[0])
        exit_app.assert_called_once_with(0)
        completed[0].discard()
    workbench.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    apply_theme(app, original)


def check_text_save_error(app, config, trigger):
    # 回车不能顺带确认错误框，切页也不能把本次保存失败当作旧页的确认请求取消。
    for page, name, key, old, new in (
        (6, "updateSource", "update/url", "https://old.example.org", "https://new.example.org"),
        (2, "directory", "screenshot_dir", "C:/old", "C:/new"),
    ):
        config.setValue(key, old)
        config.sync()
        dialog = SettingsDialog()
        dialog.resize(760, 540)
        dialog.open()
        dialog._root.navigate(page)
        QTest.qWait(40)
        if page == 6:
            dialog._channel.setCurrentIndex(dialog._channel.findData("custom"))
            QTest.qWait(T.MOTION_BASE + 60)
        edit = dialog._item(name)
        edit.forceActiveFocus()
        edit.selectAll()
        QTest.keyClicks(dialog._view, new)
        assert edit.property("text") == new and config.value(key) == old
        with patch("update.check_update", return_value=None) as check:
            with patch.object(config, "status", return_value=QSettings.AccessError):
                if trigger == "return":
                    QTest.keyClick(dialog._view, Qt.Key_Return)
                else:
                    nav = next(c for c in dialog._item("search").parentItem().childItems() if c.objectName() == "nav1")
                    pos = bounds(dialog, nav).center().toPoint()
                    QTest.mousePress(dialog._view, Qt.LeftButton, pos=pos)
                    QTest.qWait(80)
                    QTest.mouseRelease(dialog._view, Qt.LeftButton, pos=pos)
                    assert dialog._root.property("page") == 1
                QTest.qWait(300)
                assert edit.property("text") == config.value(key) == old
                assert dialog._job is None
                check.assert_not_called()
                warning = app.activeModalWidget()
                assert isinstance(warning, MessageDialog) and warning.isVisible(), (trigger, name)
                assert warning.windowTitle() == "无法保存设置"
                assert any("不可写" in label.text() for label in warning.findChildren(QLabel))
                QTest.keyClick(warning, Qt.Key_Return)
                assert not warning.isVisible()
            if key == "update/url":
                dialog._root.navigate(page)
                QTest.qWait(40)
                click_setting(dialog, dialog._item("update"))
                wait(app, lambda: dialog._job is None, "未完成回填后的检查更新")
                check.assert_called_once()
                assert check.call_args.args[1] == old
        dialog.close()
        dialog.deleteLater()
        config.remove(key)


def check_app_updates(app, config):
    """从按钮开始，网络只用内存响应；挂起读操作后切页或销毁窗口。"""
    from io import BytesIO
    from threading import Event
    from urllib.error import URLError
    from urllib.request import OpenerDirector
    from ssl import SSLCertVerificationError

    from tools.build_release_manifest import build_release
    from tools.build_portable import EXECUTABLES, MODELS

    output = Path(__file__).resolve().parents[1] / ".scratch" / "settings_update"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp, ExitStack() as stack:
        base = "https://dl.example.com"
        url = base + "/manifest.json"
        root = Path(temp) / "installed"
        site = Path(temp) / "site"
        for name in [*EXECUTABLES, "_internal/python312.dll", *("_internal/assets/models/" + n for n in MODELS)]:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"new")
        exe = root / EXECUTABLES[0]
        exe.write_bytes(os.urandom(3_200_000))
        notes = "改善长截图拼接，修复快捷键冲突。"
        data = build_release(root, site, "2.1.0", notes, base)
        layer = data["layers"]["app"]
        requests = []
        paused = Event()
        resume = Event()
        resume.set()

        class Response(BytesIO):
            status = 200

            def read(self, size):
                if self.tell() and not resume.is_set():
                    paused.set()
                    assert resume.wait(5)
                    if stop == "failure":
                        from update import HashMismatch
                        raise HashMismatch("更新文件 SHA-256 不符")
                return super().read(size)

        github = "https://github.com/Clayprocess/GridStruct-v2/releases/latest/download/manifest.json"

        def fetch(opener, address, **kwargs):
            address = address.full_url if hasattr(address, "full_url") else address
            requests.append(address)
            if address == "https://downloads.clayclay.cc/stable/manifest.json":
                raise TimeoutError
            if address == github:
                raw = (site / "manifest.json").read_bytes()
                return Response(raw.replace(base.encode(), github.rsplit("/", 1)[0].encode()))
            return Response((site / address.removeprefix(base + "/")).read_bytes())

        stack.enter_context(patch.object(OpenerDirector, "open", fetch))
        stack.enter_context(patch("settings.dialog.data_directory", return_value=root / "user-data"))
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("GRIDSTRUCT_UPDATE_URL", None)
        pins = stack.enter_context(patch("pin.save_pins", return_value=True))
        diagnostic = root / "user-data/update.log"
        stack.callback(resume.set)
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
        dialog.resize(920, 660)
        dialog.show()
        dialog._root.navigate(6)
        QTest.qWait(60)
        action = dialog._item("update")
        address = dialog._item("updateSource")
        row = dialog._item("updateRow")
        assert not address.isVisible() and not requests
        assert dialog._item("advancedRow") is None and dialog._item("restoreSource") is None
        channel = dialog._item("updateChannel")
        assert channel.isVisible() and not address.isVisible() and channel.height() == action.height() == 32
        assert channel.property("model") == ["稳定版", "测试版", "自定义"]
        channel_width = channel.width()
        assert VERSION in dialog._item("identityVersion").property("text") and not requests
        assert dialog._item("identityVersion").property("text") == f"v{VERSION} · 源码运行"

        def capture(state):
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                QTest.qWait(60)
                assert dialog._view.grabFramebuffer().save(str(output / f"{mode}-{state}.png"))
                primary = [c for c in dialog._root.findChildren(QQuickItem) if c.isVisible() and c.property("primary")]
                assert action.height() == 32 and not primary

        def until(text):
            wait(app, lambda: text in row.property("hint"), text)
            QTest.qWait(40)

        capture("idle")
        click_setting(dialog, action)
        until("当前已是最新版本")
        assert requests == ["https://downloads.clayclay.cc/stable/manifest.json"] * 3 + [github]
        requests.clear()
        click_setting(dialog, channel)
        QTest.keyClick(dialog._view, Qt.Key_Down)
        QTest.keyClick(dialog._view, Qt.Key_Return)
        assert config.value("update/url") == "https://downloads.clayclay.cc/beta/manifest.json"
        assert not address.isVisible() and not requests
        assert channel.width() >= channel_width
        capture("beta")
        click_setting(dialog, channel)
        QTest.keyClick(dialog._view, Qt.Key_Down)
        QTest.keyClick(dialog._view, Qt.Key_Return)
        QTest.qWait(T.MOTION_BASE + 60)
        assert address.isVisible() and address.height() == action.height()
        capture("custom")
        address.setProperty("text", "http://dl.example.com/manifest.json")
        click_setting(dialog, action)
        assert "https://" in dialog._root.property("sourceError") and not requests
        assert dialog.isVisible() and config.value("update/url") == ""
        address.setProperty("text", url)
        assert not requests and config.value("update/url") == "" and not dialog._root.property("sourceError")
        click_setting(dialog, action)
        assert config.value("update/url") == url
        until("当前已是最新版本")
        assert requests == [url]
        address.forceActiveFocus()
        address.setProperty("text", base + "/changed")
        with patch.object(config, "status", return_value=QSettings.AccessError):
            center = bounds(dialog, action).center().toPoint()
            QTest.mousePress(dialog._view, Qt.LeftButton, pos=center)
            assert address.hasActiveFocus() and address.property("text") == base + "/changed"
            QTest.mouseRelease(dialog._view, Qt.LeftButton, pos=center)
            QTest.qWait(30)
            assert dialog._job is None and requests == [url] and config.value("update/url") == url
            warning, = [w for w in dialog.findChildren(MessageDialog) if w.isVisible()]
            assert warning.windowTitle() == "无法保存设置"
            warning.reject()
        for error, text in ((URLError("offline"), "网络"),
                            (URLError(SSLCertVerificationError("certificate")), "安全连接")):
            before = diagnostic.stat().st_size if diagnostic.exists() else 0
            with patch.object(OpenerDirector, "open", side_effect=error):
                click_setting(dialog, action)
                until(text)
                assert str(error) not in row.property("hint")
                assert diagnostic.stat().st_size > before
                assert str(error) not in diagnostic.read_text(encoding="utf-8")
                assert ("已切换到 GitHub" in row.property("hint")) == (text == "网络")

        exe.write_bytes(b"old")
        click_setting(dialog, action)
        until("2.1.0")
        hint = row.property("hint")
        assert notes in hint and "仅更新应用层" in hint and "3.2 MB" in hint and "OCR" in hint, hint
        assert action.property("text") == "下载并更新" and not action.property("primary")
        capture("available")
        address.setProperty("text", url + "?new")
        assert action.property("text") == "检查更新"
        address.setProperty("text", "")
        stack.enter_context(patch.dict(os.environ, GRIDSTRUCT_UPDATE_URL=url))

        search = dialog._item("search")
        for stop in ("cancel", "source", "navigate", "failure", "late", "minimize", "chrome", "ready", "close"):
            click_setting(dialog, action)
            until("2.1.0")
            paused.clear()
            resume.clear()
            click_setting(dialog, action)
            wait(app, paused.is_set, "下载未开始")
            assert requests[-2:] == [url, layer["url"]]
            assert action.property("text") == "取消" and not action.property("primary")
            progress = dialog._item("updateProgress")
            wait(app, lambda: progress.isVisible() and 0 < progress.property("value") < 1, "下载进度未显示")
            job = dialog._job
            if stop in ("cancel", "source"):
                if stop == "cancel":
                    capture("downloading")
                    click_setting(dialog, action)
                else:
                    address.setProperty("text", url)
                assert job.cancelled.is_set() and dialog._job is dialog._plan is None
                assert action.property("text") == "检查更新" and not progress.isVisible()
                address.setProperty("text", "")
            elif stop in ("navigate", "failure"):
                value = progress.property("value")
                dialog._root.navigate(0)
                assert not action.isVisible() and dialog._job is job
                dialog._root.navigate(6)
                assert progress.isVisible() and progress.property("value") == value
                search.forceActiveFocus()
                search.setProperty("text", "截图")
                assert not action.isVisible() and dialog._job is job
                search.setProperty("text", "")
                assert action.isVisible() and action.property("text") == "取消"
                assert progress.isVisible() and progress.property("value") == value
                assert dialog._job is job and not job.cancelled.is_set()
                if stop == "failure":
                    search.setProperty("text", "截图")
                else:
                    dialog._root.navigate(0)
            elif stop == "close":
                dialog.setAttribute(Qt.WA_DeleteOnClose)
                dialog.close()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            resume.set()
            if stop == "late":
                # 让后台完成暂存，但不派发 Qt 定时器，模拟在完成通知前切页。
                stage = job.future.result(timeout=5)
                assert stage.directory.exists()
                dialog._root.navigate(0)
                dialog._root.navigate(6)
            if stop in ("navigate", "failure", "late"):
                wait(app, lambda: dialog._job is None, "离开关于页后未同步下载结果")
                dialog._root.navigate(6)
                QTest.qWait(50)
                assert not job.cancelled.is_set() and action.isVisible() and not progress.isVisible()
                if stop == "failure":
                    assert "SHA-256 校验失败" in row.property("hint") and action.property("text") == "检查更新"
                else:
                    assert dialog._stage is job.future.result() and dialog._stage.directory.is_dir()
                    assert "更新已就绪" in row.property("hint") and action.property("text") == "立即重启更新"
                    address.setProperty("text", url)
                    assert dialog._stage is None
                    address.setProperty("text", "")
            if stop in ("minimize", "chrome"):
                until("更新已就绪，重启后生效")
                ready = dialog._stage
                if stop == "minimize":
                    QTest.mouseClick(window_buttons(dialog)["最小化"], Qt.LeftButton)
                    assert dialog.isMinimized()
                    QTest.qWait(40)
                    dialog.showNormal()
                    QTest.qWait(40)
                    assert dialog._stage is ready and ready.directory.is_dir()
                    assert action.property("text") == "立即重启更新"
                    dialog.showMinimized()
                    QTest.qWait(40)
                    dialog.close()
                else:
                    QTest.mouseClick(window_buttons(dialog)["关闭"], Qt.LeftButton)
                assert not dialog.isVisible() and dialog._stage is None
                wait(app, lambda: not ready.directory.exists(), "关窗后未清理已就绪的暂存包")
                dialog.showNormal()
                QTest.qWait(40)
                assert dialog._stage is None and action.property("text") == "检查更新"
            if stop == "ready":
                until("更新已就绪，重启后生效")
                assert action.property("text") == "立即重启更新"
                capture("ready")
                ready = dialog._stage
                pins.return_value = False
                with patch("update.handoff") as handoff:
                    click_setting(dialog, action)
                    handoff.assert_not_called()
                    assert "贴图" in row.property("hint")
                pins.return_value = True
                with patch("update.handoff", side_effect=OSError("locked")) as handoff:
                    click_setting(dialog, action)
                    handoff.assert_called_once()
                    assert dialog.isVisible() and "重试" in row.property("hint")
                with patch("annotate.confirm_discard_all", return_value=False), patch("update.handoff") as handoff:
                    click_setting(dialog, action)
                    handoff.assert_not_called()
                with patch.object(sys, "frozen", True, create=True), patch("subprocess.Popen") as launch, \
                        patch("update.apply._cleanup_runner"), \
                        patch.object(QApplication, "exit") as exit_app:
                    click_setting(dialog, action)
                    exit_app.assert_called_once_with(0)
                    args = launch.call_args.args[0]
                    runner = args[0]
                    assert runner.name == "GridStruct-Updater.exe" and runner.parent != root
                    assert args[1:3] == [str(os.getpid()), root]
                    assert args[4] == url and args[-1] == "app"
                    assert args[3].exists() and dialog._stage is None
                    assert args[3] == ready.directory
                    ready.discard()
            wait(app, lambda: not list(root.parent.glob(".gridstruct-update-*")), "取消或关闭后暂存未清理")
            assert exe.read_bytes() == b"old"
        assert config.value("update/url") == ""
        with patch("settings.get_settings", return_value=config):
            for entry in ("gear", "tray"):
                check_workbench_restart(app, output, entry)
        paused.clear()
        resume.clear()

        def stalled(*args, **kwargs):
            paused.set()
            assert resume.wait(5)
            return fetch(*args, **kwargs)

        with patch.object(OpenerDirector, "open", stalled):
            closing = SettingsDialog()
            closing.setAttribute(Qt.WA_DeleteOnClose)
            closing.show()
            closing._root.navigate(6)
            QTest.qWait(40)
            click_setting(closing, closing._item("update"))
            wait(app, paused.is_set, "检查未开始")
            job = closing._job
            closing.close()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert job.cancelled.is_set()
            resume.set()
            assert job.future.result(timeout=5) is None
        dialog = SettingsDialog()
        dialog._source.setProperty("text", url)
        with patch.object(config, "status", return_value=QSettings.AccessError), patch("settings.dialog.show_message"):
            dialog._source.editingFinished.emit()
            assert config.value("update/url") == dialog._source.property("text") == ""
        dialog._source.setProperty("text", url)
        dialog._source.editingFinished.emit()
        assert config.value("update/url") == url
        dialog.deleteLater()
        opened = SettingsDialog()
        assert opened._item("updateSource").property("text") == url
        with patch("settings.dialog._PackageTask.start", autospec=True) as start:
            opened._toggle_download()
            task = start.call_args.args[0]
            with patch("translation.download_package") as download:
                task.run()
                assert download.call_args.kwargs["update_url"] == url
        opened.deleteLater()
        config.clear()
    print("PASS 手动检查、仅应用层、断网与证书、切页和搜索保留下载进度及结果、取消/改源/关窗清理、更新源保存")
    print("PASS 最小化保留暂存、最小化后关闭清理、齿轮及托盘重启确认、返回后撤销重做、确认后单次交接")


def check_package_results(app):
    fixture = OfflineInstall()
    with ExitStack() as stack:
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        fixture.install()
        stack.enter_context(patch("settings.data_directory", return_value=fixture.data))
        # 隔离 Windows 共享管道，只对临时目录执行真实的包读锁与卸载。
        stack.enter_context(patch.object(tr.TranslationClient, "release"))
        confirm = stack.enter_context(patch("settings.dialog.ask_confirmation", return_value=True))
        dialog = SettingsDialog()
        stack.callback(dialog.deleteLater)
        stack.callback(dialog.reject)
        dialog.resize(640, 440)
        dialog.show_translation()
        dialog.show()
        search = dialog._item("search")
        scroll = dialog._item("scroll")
        result = dialog._package_result

        def action(query, button, expected):
            search.forceActiveFocus()
            search.setProperty("text", query)
            QTest.qWait(40)
            assert button.isVisible() and button.isEnabled() and not dialog._download.isVisible()
            click(dialog, button)
            wait(app, dialog._release.isEnabled, "翻译包操作未结束")
            QTest.qWait(40)
            assert expected in result.property("text"), result.property("text")
            bounds = result.mapRectToItem(scroll, result.boundingRect())
            assert result.isVisible() and scroll.boundingRect().contains(bounds), (query, bounds)

        with tr.use_install():
            action("卸载", dialog._uninstall, "正在安装或使用")
            assert tr.is_installed()
        action("释放", dialog._release, "已释放")
        action("卸载", dialog._uninstall, "已卸载")
        assert confirm.call_count == 2 and not tr.is_installed()
        assert fixture.source.read_bytes() == fixture.original


def check_package_layout(app):
    with patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None):
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    dialog.resize(760, 540)
    dialog.show()
    dialog._root.navigate(5)
    scroll = dialog._item("scroll")
    bar = dialog._item("pageScrollBar")
    info = dialog._root.property("packageInfo")
    assert "GitHub" not in dialog._item("packageRow").property("hint")
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for state in (dict(busy=True, downloading=True, percent=45, download="取消下载",
                           message="正在下载：450.0 / 1000.0 MB（45%）"),
                      dict(clearable=True, download="继续下载", message="已取消下载。"),
                      dict(canUninstall=True, status="已安装", message="导入完成。")):
            dialog._root.setProperty("packageInfo", dict(info, **state))
            QTest.qWait(80)
            assert scroll.property("contentY") == 0
            for button in (dialog._release, dialog._uninstall):
                rect = bounds(dialog, button)
                assert button.isVisible() and rect.height() == T.WORKBENCH_PILL_HEIGHT
                assert T.GEMINI_METRICS["header"] < rect.top() < rect.bottom() <= scroll.property("availableHeight"), rect
            assert bar.isVisible() and bar.width() == T.SCROLL_EXTENT and not bar.property("active")
            thumb = bar.property("contentItem")
            assert thumb.height() >= T.SCROLL_MIN
            frame = dialog._view.grabFramebuffer()
            point = bounds(dialog, thumb).center() * frame.devicePixelRatio()
            assert frame.pixelColor(point.toPoint()) == QColor(T.GEMINI[mode]["scrollThumb"])
    dialog.close()
    dialog.deleteLater()


def check_long_package_error():
    dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    dialog.resize(640, 440)
    dialog._guides.setChecked(True)
    dialog.show_translation()
    dialog.show()
    search = dialog._item("search")
    scroll = dialog._item("scroll")
    result = dialog._package_result

    def query(text):
        search.forceActiveFocus()
        search.setProperty("text", text)
        QTest.qWait(40)

    for alias, control in (("OCR", dialog._ocr_copy), ("热键", dialog._hotkeys["screenshot"]),
                           ("高亮", dialog._same_color), ("扩展包", dialog._import_zip)):
        query(alias)
        assert control.isVisible() and not dialog._theme.isVisible(), alias
    query("卸载")
    assert scroll.height() == 440 - 2 * dialog.contentsMargins().top()
    assert dialog._item("fade").height() == 64
    assert isinstance(dialog.childAt(QPoint(480, 24)), FramelessChrome)
    area = scroll.mapRectToItem(dialog._root, scroll.boundingRect())
    assert area.bottom() == dialog._root.height()
    assert dialog._item("save") is None and dialog._item("cancel") is None
    info = dialog._root.property("packageInfo")
    dialog._root.setProperty("packageInfo", dict(info, busy=True, message="正在卸载离线翻译包…"))
    message = "卸载失败，请检查读写权限：" + "项目归档/" * 60
    dialog._root.setProperty("packageInfo", dict(info, error=True, message=message))
    query("截图")
    available = scroll.property("availableHeight")
    assert result.isVisible() and 0 < scroll.height() - available <= 84, available
    details = dialog._item("packageDetails")
    assert result.property("text") == message and details.property("contentY") == 0
    assert details.property("contentHeight") > details.height() >= 32
    assert scroll.boundingRect().contains(details.mapRectToItem(scroll, details.boundingRect()))
    pos = details.mapToScene(details.boundingRect().center())
    wheel = QWheelEvent(pos, dialog._view.mapToGlobal(pos), QPoint(), QPoint(0, -120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QCoreApplication.sendEvent(dialog._view, wheel)
    QTest.qWait(100)
    assert details.property("contentY") > 0 and scroll.property("contentY") == 0

    scroll.setProperty("contentY", scroll.property("contentHeight") - scroll.height())
    last = dialog._hotkeys["screenshot"]
    bounds = last.mapRectToItem(scroll, last.boundingRect())
    assert last.isVisible() and 0 <= bounds.top() < bounds.bottom() <= available, bounds
    click(dialog, last)
    assert last.hasActiveFocus()
    query("外观")
    assert result.isVisible()
    click(dialog, dialog._theme)
    assert dialog._theme.property("down")
    QTest.keyClick(dialog._view, Qt.Key_Return)
    QTest.qWait(5300)
    assert not result.isVisible() and scroll.property("availableHeight") == scroll.height()
    click(dialog, dialog._theme)
    assert dialog._theme.property("down")
    QTest.keyClick(dialog._view, Qt.Key_Return)
    assert dialog.isVisible() and dialog._guides.isChecked()
    for text in ("释放", ""):
        query(text)
        assert result.isVisible()
    dialog.reject()
    dialog.deleteLater()


def click_setting(dialog, item):
    # Flickable 裁掉的控件仍可能报告 visible。点击前让整块热区避开标题和底部反馈。
    scroll = dialog._item("scroll")
    area = bounds(dialog, scroll)
    area.setTop(T.GEMINI_METRICS["header"])
    area.setBottom(scroll.property("availableHeight"))
    pos = area.center().toPoint()
    view = dialog._view
    while bounds(dialog, item).bottom() > area.bottom():
        start = scroll.property("contentY")
        wheel = QWheelEvent(pos, view.mapToGlobal(pos), QPoint(), QPoint(0, -120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        wheel.setTimestamp(int(monotonic() * 1000))
        QCoreApplication.sendEvent(view, wheel)
        assert wheel.isAccepted()
        # 滚动尚未停稳时，第一次点击只会中止惯性。
        wait(QApplication.instance(), lambda: not scroll.property("moving"), "设置正文未停止滚动")
        assert scroll.property("contentY") > start
    assert item.isVisible() and item.isEnabled() and area.contains(bounds(dialog, item)), bounds(dialog, item)
    click(dialog, item)


def check_shortcut_guide(app, config):
    output = Path(".scratch/shortcut-guide")
    output.mkdir(parents=True, exist_ok=True)
    register = Mock(return_value=None)
    dialog = SettingsDialog(apply_hotkeys=register)
    dialog._root.navigate(4)
    dialog.show()
    QTest.qWait(50)
    button = dialog._item("shortcutGuide")
    scroll = dialog._item("scroll")
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        for label in ("展开", "收起"):
            QTest.qWait(60)
            assert button.property("text") == label
            scroll.setProperty("contentY", max(0, scroll.property("contentHeight") - scroll.height()))
            # 高缩放小屏上，展开后的说明比视口高，滚到底会把收起按钮移出视口。
            dialog._root.ensureVisible(button)
            QTest.qWait(40)
            assert dialog._view.grabFramebuffer().save(str(output / f"{mode}-{label}.png"))
            if mode == "light":
                click_setting(dialog, button)
            else:
                click(dialog, button.parentItem().parentItem())
            assert button.property("text") != label
            if label == "展开":
                QTest.qWait(60)
                guide = button.parentItem().parentItem()
                first = next(row for row in guide.parentItem().childItems() if row.property("title") == "截图")
                assert bounds(dialog, button).top() >= T.GEMINI_METRICS["header"]
                available = scroll.property("availableHeight")
                assert available - bounds(dialog, first).top() >= min(first.height(), available / 2)
    register.assert_not_called()
    assert len(dialog._hotkeys) == 6
    toggle = dialog._hotkeys["toggle_pins"]
    assert toggle.property("sequence") == ""
    dialog._root.ensureVisible(toggle)
    click_setting(dialog, toggle)
    QTest.keyClick(dialog._view, Qt.Key_F7)
    assert config.value("hotkey/toggle_pins") == register.call_args.args[0]["toggle_pins"] == "F7"
    toggle.setKeySequence("Alt+2")
    assert toggle.property("sequence") == config.value("hotkey/toggle_pins") == "F7"
    toggle.clear()
    assert not toggle.property("sequence") and config.value("hotkey/toggle_pins") == ""
    record = dialog._hotkeys["record"]
    dialog._root.ensureVisible(record)
    assert record.property("sequence") == "Alt+4"
    click_setting(dialog, record)
    QTest.keyClick(dialog._view, Qt.Key_5, Qt.AltModifier)
    assert config.value("hotkey/record") == register.call_args.args[0]["record"] == "Alt+5"
    record.setKeySequence("Alt+1")
    assert record.property("sequence") == config.value("hotkey/record") == "Alt+5"
    dialog.reject()
    dialog.deleteLater()


def check_keypad(config, write):
    register = Mock(return_value=None)
    with patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None), patch("settings.dialog.show_message"):
        dialog = SettingsDialog(apply_hotkeys=register)
        dialog._root.navigate(4)
        dialog.show()
        QTest.qWait(30)
        edit = dialog._hotkeys["document"]
        click_setting(dialog, edit)
        assert edit.hasActiveFocus()
        QTest.keyClick(dialog._view, Qt.Key_1, Qt.AltModifier | Qt.KeypadModifier)
        assert dialog._root.property("hotkeyField") == "document"
        assert "相同的快捷键" in dialog._root.property("hotkeyError")
        register.assert_not_called()
        assert dialog._hotkey_texts() == {"screenshot": "Alt+1", "document": "", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}
        edit.setKeySequence("Alt+Num+1")
        assert dialog.isVisible() and "相同的快捷键" in dialog._root.property("hotkeyError")
        assert not edit.property("sequence")
        register.assert_not_called()
        write.assert_not_called()
        assert not config.allKeys()
        dialog.reject()
        dialog.deleteLater()


def check_recording_escape(app, config):
    dialog = SettingsDialog(apply_hotkeys=lambda _: None)
    dialog.show()
    dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
    dialog._root.navigate(1)
    QTest.qWait(30)
    click_setting(dialog, dialog._guides)
    assert dialog._guides.isChecked()
    dialog._root.navigate(4)
    QTest.qWait(30)
    edit = dialog._hotkeys["screenshot"]
    click_setting(dialog, edit)
    assert edit.hasActiveFocus()
    QTest.keyClick(dialog._view, Qt.Key_F3)
    assert dialog._hotkey_texts()["screenshot"] == "F3"
    QTest.keyClick(dialog._view, Qt.Key_Escape)
    assert dialog.isVisible() and not edit.hasActiveFocus()
    assert dialog._guides.isChecked() and app.property("theme_preference") == "dark"
    assert dialog._hotkey_texts()["screenshot"] == config.value("hotkey/screenshot") == "F3"
    QTest.keyClick(dialog._view, Qt.Key_Escape)
    assert not dialog.isVisible() and app.property("theme_preference") == config.value("theme") == "dark"
    assert config.value("capture_guides", type=bool)
    dialog.deleteLater()


def check_selection_settings(app, config):
    output = Path(__file__).resolve().parents[1] / ".scratch" / "selection_stage2"
    output.mkdir(parents=True, exist_ok=True)
    config.clear()
    config.setValue("selection/clipboard", "invalid")
    with patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None), \
            patch.object(app, "apply_selection", return_value=None, create=True) as apply:
        dialog = SettingsDialog(apply_hotkeys=lambda _: None)
        dialog.show()
        dialog._root.navigate(5)
        auto = dialog._item("selectionAuto")
        dialog.resize(760, 680)
        copy = dialog._item("selectionClipboard")
        search = dialog._item("search")
        assert not auto.isChecked() and not copy.isChecked()
        thumb = auto.findChild(QQuickItem, "thumb")
        assert (auto.width(), auto.height()) == (42, 24)
        assert (thumb.parentItem().width(), thumb.parentItem().height()) == (36, 16)
        assert (thumb.width(), thumb.height(), thumb.x()) == (21, 12, 2)
        search.setProperty("text", "剪贴板")
        QTest.qWait(40)
        assert auto.isVisible() and copy.isVisible()
        for query, selected, other in (("圆标", auto, copy), ("剪贴板兼容", copy, auto)):
            search.setProperty("text", query)
            QTest.qWait(40)
            assert selected.isVisible() and selected.isEnabled() and not other.isVisible()
            click(dialog, selected)
            assert selected.isChecked()
        assert [call.args for call in apply.call_args_list] == [(True, False), (True, True)]
        assert SettingsDialog.selection_options(config) == (True, True)
        assert thumb.x() == 13
        dialog._root.navigate(5)
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            QTest.qWait(80)
            assert dialog._view.grabFramebuffer().save(str(output / f"settings-{mode}.png"))
        apply.reset_mock()
        with patch.object(config, "status", return_value=QSettings.AccessError), patch("settings.dialog.show_message"):
            copy.setChecked(False)
            assert copy.isChecked() and SettingsDialog.selection_options(config) == (True, True)
            apply.assert_not_called()
        auto.setChecked(False)
        copy.setChecked(False)
        apply.reset_mock()
        from selection import SelectionController
        controller = SelectionController(app)
        with patch("selection.gesture.register", return_value=False), \
                patch.object(app, "apply_selection", controller.configure), patch("settings.dialog.show_message") as warning:
            auto.setChecked(True)
            assert dialog.isVisible() and not auto.isChecked() and not controller.monitor
            assert not controller.clipboard and SettingsDialog.selection_options(config) == (False, False)
            assert "未能开启划词翻译图标" in warning.call_args.args[2]
            assert dialog._root.property("page") == 5
        with patch("selection.gesture.register", side_effect=[True, False, True]):
            assert not controller.configure(True, False)
            assert "未能关闭划词翻译图标" in controller.configure(False, True)
            assert controller.monitor and not controller.clipboard
            assert not controller.configure(False, False)
        controller.shutdown()
        copy.setChecked(True)
        auto.setChecked(True)
        assert dialog.isVisible() and SettingsDialog.selection_options(config) == (True, True)
        assert [call.args for call in apply.call_args_list] == [(False, True), (True, True)]
        dialog.deleteLater()
        doc = SettingsDialog()
        doc._root.navigate(5)
        for name in ("selectionAuto", "selectionClipboard"):
            item = doc._item(name)
            assert not item.isEnabled() and item.isChecked()
            item.setChecked(False)
        assert SettingsDialog.selection_options(config) == (True, True)
        assert apply.call_count == 2
        doc.deleteLater()


def check_search_focus_ring(app):
    dialog = SettingsDialog()
    dialog.show()
    QTest.qWait(40)
    search = dialog._item("search")
    search.forceActiveFocus()
    QTest.qWait(40)
    sb = search.mapRectToItem(dialog._root, QRectF(0, 0, search.width(), search.height()))
    assert sb.top() == dialog._root.property("topInset")
    assert dialog.childAt(sb.topLeft().toPoint() + dialog._view.pos()) is dialog._view
    assert dialog._item("language") is None
    ring = T.GEMINI_METRICS["ring"]
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        QTest.qWait(50)
        frame = dialog._view.grabFramebuffer()
        dpr = frame.devicePixelRatio()
        accent = QColor(T.GEMINI[mode]["accent"]).getRgb()[:3]
        sidebar = QColor(T.GEMINI[mode]["sidebar"]).getRgb()[:3]

        def hits(x0, y0, x1, y1):
            found = 0
            for y in range(round(y0 * dpr), round(y1 * dpr) + 1):
                for x in range(round(x0 * dpr), round(x1 * dpr) + 1):
                    rgb = frame.pixelColor(x, y).getRgb()[:3]
                    if all(abs(a - b) <= 8 for a, b in zip(rgb, accent)):
                        found += 1
            return found

        cx, cy = sb.center().x(), sb.center().y()
        # 聚焦环外扩 2 * ring；四边中段必须完整呈现蓝色像素且外侧留有侧栏底色不被裁切。
        top = hits(cx - 2, sb.top() - 2 * ring - 1, cx + 2, sb.top() - ring + 1)
        bottom = hits(cx - 2, sb.bottom() + ring - 1, cx + 2, sb.bottom() + 2 * ring + 1)
        left = hits(sb.left() - 2 * ring - 1, cy - 2, sb.left() - ring + 1, cy + 2)
        right = hits(sb.right() + ring - 1, cy - 2, sb.right() + 2 * ring + 1, cy + 2)
        assert min(top, bottom, left, right) >= round(ring * dpr), (mode, top, bottom, left, right)
        outer_top = frame.pixelColor(round(cx * dpr), round((sb.top() - 2 * ring - 1.5) * dpr)).getRgb()[:3]
        assert outer_top == sidebar, (mode, outer_top, sidebar)
    dialog.reject()
    dialog.deleteLater()


def main():
    app = QApplication([])
    if sys.platform == "win32" and app.platformName() == "offscreen":
        for filename in ("arial.ttf", "msyh.ttc"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.dialog._write_autostart") as write, \
            patch("settings.dialog.get_settings") as read, patch("ui.motion.motion_enabled", return_value=False):
        config = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        read.return_value = config
        check_shared_settings(app, config)
        config.clear()
        check_caption(app)
        check_windows(app)
        check_about_motion(app)
        check_short_navigation()
        check_search_focus_ring(app)
        check_navigation_hover(app)
        config.clear()
        check_surfaces(app)
        config.clear()
        check_keypad(config, write)
        check_shortcut_guide(app, config)
        config.clear()
        check_recording_escape(app, config)
        config.clear()
        check_text_save_error(app, config, "return")
        check_text_save_error(app, config, "navigate")
        check_app_updates(app, config)
        check_package_results(app)
        check_package_layout(app)
        check_long_package_error()
        for close in ("reject", "escape", "close"):
            config.clear()
            apply_theme(app, "light")
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.show()
            QTest.qWait(30)
            view = dialog._view
            assert not view.rootContext().contextProperty("g")["duration"]
            click(dialog, dialog._theme)
            QTest.keyClick(view, Qt.Key_Up)
            QTest.keyClick(view, Qt.Key_Return)
            assert dialog.isVisible()
            assert app.property("theme_mode") == "dark"
            search = dialog._item("search")
            search.forceActiveFocus()
            QTest.keyClicks(view, "ocr")
            QTest.keyClick(view, Qt.Key_Return)
            assert dialog.isVisible() and dialog._ocr_copy.hasActiveFocus()
            search.setProperty("text", "截图")
            QTest.qWait(30)
            assert dialog._guides.isVisible() and dialog._hotkeys["screenshot"].isVisible()
            assert not dialog._theme.isVisible()
            edit = dialog._hotkeys["screenshot"]
            edit.forceActiveFocus()
            QTest.keyClick(view, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
            assert dialog._hotkey_texts()["screenshot"] == "Ctrl+Shift+B"
            search.setProperty("text", "zzzzzz")
            QTest.qWait(30)
            assert dialog._item("empty").isVisible()
            dialog.show_translation()
            QTest.qWait(30)
            assert dialog._import_zip.isVisible() and not search.property("text")
            assert dialog._hotkey_texts()["screenshot"] == "Ctrl+Shift+B"
            if close == "reject":
                dialog.reject()
            elif close == "escape":
                QTest.keyClick(view, Qt.Key_Escape)
            else:
                dialog.close()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert app.property("theme_preference") == config.value("theme") == "dark"
            assert config.value("hotkey/screenshot") == "Ctrl+Shift+B"
            write.assert_not_called()

        config.setValue("table/export_dir", "sample")
        dialog = SettingsDialog()
        dialog.show()
        QTest.qWait(30)
        dialog._item("search").forceActiveFocus()
        QTest.keyClicks(dialog._view, "OCR")
        QTest.qWait(30)
        click(dialog, dialog._ocr_copy)
        dialog._root.navigate(1)
        QTest.qWait(30)
        click_setting(dialog, dialog._guides)
        assert dialog._guides.isChecked()
        assert dialog.isVisible() and config.value("capture_guides", type=bool)
        assert config.value("ocr/direct_copy", type=bool)
        assert config.value("table/export_dir") == "sample"
        assert not config.contains("translation/warmup")
        write.assert_not_called()
        dialog.deleteLater()
        check_selection_settings(app, config)
    print("PASS 搜索结果反馈、小窗长错误滚动与收起、快捷键去重与结束录入、直达翻译、关闭保留设置与延迟销毁")


if __name__ == "__main__":
    main()
