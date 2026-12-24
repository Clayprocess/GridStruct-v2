"""便携包图标资源与 Windows 任务栏回归。"""

import ctypes
import os
import struct
import sys
from math import ceil
from pathlib import Path
from xml.etree import ElementTree
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
import pytest

from qml.bridge import _Icons
from styles import tokens as T
from tools import build_app_icon, build_portable
from tray import create_tray
from ui import APP_ICON_SIZES, app_icon, taskbar
from ui.icons import _AppIconEngine, app_icon_cells, app_icon_image


def _contrast(first, second):
    def luminance(color):
        def linear(value):
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

        r, g, b, _ = color.getRgbF()
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)

    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


BACKGROUNDS = {"dark": QColor(28, 28, 31), "light": QColor(243, 243, 245)}


@pytest.mark.parametrize("size,widths", [
    (16, [4, 4, 4, 3]), (20, [5, 5, 5, 4]), (24, [6, 6, 5, 5]),
    (28, [7, 7, 6, 5]), (32, [8, 8, 7, 6]), (36, [9, 9, 8, 7]),
    (40, [10, 10, 9, 8]), (48, [12, 12, 11, 9]), (56, [14, 14, 13, 11]),
    (64, [12, 12, 12, 10, 8]), (72, [14, 14, 14, 12, 9]), (96, [18, 18, 18, 15, 12]),
    (128, [24, 24, 24, 20, 16]), (256, [48, 48, 48, 40, 32]),
])
def test_scheme_one_sizes(size, widths):
    n = len(widths) - 1
    cells = [(i, j) for i in range(n) for j in range(n) if i + j <= n]
    dots = list(app_icon_cells(size, dense=n == 4))
    assert [w for x, y, w, rx in dots] == [widths[i + j] for i, j in cells]


@pytest.mark.parametrize("size", [16, 20, 24, 32, 256])
def test_centered_grid(size):
    name = "gridstruct.svg" if size == 256 else f"gridstruct-{size}.svg"
    svg = ElementTree.parse(Path(taskbar.APP_DIR) / name)
    assert svg.getroot().get("viewBox") == f"0 0 {size} {size}"
    dots = svg.findall(".//{*}rect")
    geometry = app_icon_cells(size, dense=size == 256)
    n = 4 if size == 256 else 3
    cells = [(r, c) for r in range(n) for c in range(n) if r + c <= n]
    for dot, cell, (row, col) in zip(dots, geometry, cells, strict=True):
        x, y, w, h = (int(dot.get(key)) for key in ("x", "y", "width", "height"))
        rx = float(dot.get("rx"))
        assert w == h
        assert rx == (1 if w == 4 else pytest.approx(0.3 * w))
        assert (x, y, w, rx) == cell
        if size == 256:
            assert (x + w / 2, y + h / 2) == (40 + 60 * col, 40 + 60 * row)


def test_empty_icon_skips_painting(qapp, monkeypatch):
    draw = Mock()
    monkeypatch.setattr("ui.icons.app_icon_image", draw)
    engine = _AppIconEngine("light", False)
    assert engine._pixmap(QSize(0, 0), 1.5).isNull()
    draw.assert_not_called()


@pytest.mark.parametrize("dense,start", [(False, 16), (True, 32)])
def test_pixel_grid_and_edges(dense, start):
    for size in range(start, 257):
        n = 4 if dense else 3
        image = app_icon_image(size, dense=dense)
        cells = [(r, c) for r in range(n) for c in range(n) if r + c <= n]
        dots = dict(zip(cells, app_icon_cells(size, dense), strict=True))
        margin = dots[0, 0][0]
        assert margin >= 1
        assert max(x + w for x, y, w, rx in dots.values()) == size - margin
        core = dots[0, 0][2]
        first = margin + core / 2
        last = size - margin - dots[0, n - 1][2] / 2
        pitch = (last - first) / (n - 1)
        for (row, col), (x, y, w, rx) in dots.items():
            # 奇偶边长混排时，整数直边离理想等距中心最多半个物理像素。
            assert abs(x + w / 2 - (first + col * pitch)) <= 0.5
            assert abs(y + w / 2 - (first + row * pitch)) <= 0.5
            d = row + col
            if d < n - 1:
                assert w == core
            else:
                ratios = (5 / 6, 2 / 3) if dense else (0.9, 0.75)
                assert abs(w - core * ratios[d - (n - 1)]) <= 0.5
            assert dots[col, row] == (y, x, w, rx)
            if col:
                prev, _, width, _ = dots[row, col - 1]
                assert width >= w
                assert x - prev - width >= (2 if size >= 24 else 1)
            # 每格四条直边的内侧必须实色，紧邻的外侧必须全透明。圆角允许抗锯齿。
            assert 2 * ceil(rx) < w
            for i in range(ceil(rx), w - ceil(rx)):
                for offset, alpha in ((-1, 0), (0, 255), (w - 1, 255), (w, 0)):
                    assert image.pixelColor(x + offset, y + i).alpha() == alpha, (size, row, col)
                    assert image.pixelColor(x + i, y + offset).alpha() == alpha, (size, row, col)


DPRS = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


@pytest.mark.parametrize("logical", [16, 24, 32, 39, 40, 48, 56, 63, 64])
@pytest.mark.parametrize("compact", [False, True])
def test_logical_grid_at_all_scales(qapp, logical, compact):
    icon = app_icon(compact=compact)
    for scale in DPRS:
        pixels = int(logical * scale + 0.5)
        pm = icon.pixmap(QSize(logical, logical), scale)
        assert pm.devicePixelRatio() == scale
        assert pm.size() == QSize(pixels, pixels)
        expected = app_icon_image(pixels, dense=logical >= 64 and not compact)
        image = pm.toImage()
        image.setDevicePixelRatio(1)
        assert image == expected
        canvas = QImage(pm.size(), QImage.Format_ARGB32_Premultiplied)
        canvas.setDevicePixelRatio(scale)
        canvas.fill(Qt.transparent)
        with QPainter(canvas) as painter:
            icon.paint(painter, QRect(0, 0, logical, logical))
        canvas.setDevicePixelRatio(1)
        assert canvas == expected


@pytest.mark.parametrize("mode", BACKGROUNDS)
def test_about_icon(qapp, mode):
    provider = _Icons()
    for dpr in DPRS:
        pixels = int(T.GEMINI_METRICS["control"] * dpr)
        requested = QSize(pixels, pixels)
        reported = QSize()
        image = provider.requestImage(f"{mode}/text/gridstruct", reported, requested)
        assert image.size() == reported == requested
        assert image == app_icon_image(pixels, mode, dense=True)
        _check_mark(image, QColor(T.APP_ICON_MARK[mode]), dense=True)
        image.fill(Qt.transparent)
        assert app_icon_image(pixels, mode, dense=True) != image


def _check_mark(image, color, *, dense=None):
    size = image.width()
    assert image.pixelColor(size // 2, 0).alpha() == 0
    assert image.pixelColor(0, 0).alpha() == 0
    if dense is None:
        dense = size >= 64
    n = 4 if dense else 3
    for i in range(n):
        for j in range(n):
            x, y = (int(size * (0.2 + k * 0.3 if n == 3 else (40 + 60 * k) / 256)) for k in (i, j))
            if i + j <= n:
                assert image.pixelColor(x, y) == color
            else:
                assert image.pixelColor(x, y).alpha() == 0
    x, _, w, _ = next(app_icon_cells(size, dense=n == 4))
    gap = x + w
    assert image.pixelColor(gap, gap).alpha() == 0


@pytest.mark.parametrize("size", APP_ICON_SIZES)
@pytest.mark.parametrize("mode", BACKGROUNDS)
def test_window_and_tray_mark(qapp, size, mode):
    image = app_icon(mode).pixmap(QSize(size, size), 1.0).toImage()
    color = QColor(T.APP_ICON_MARK[mode])
    _check_mark(image, color)
    assert _contrast(color, BACKGROUNDS[mode]) >= 15


@pytest.mark.parametrize("value,expected", [(0, "dark"), (1, "light"), (2, "light")])
def test_taskbar_registry(monkeypatch, value, expected):
    registry = MagicMock()
    registry.QueryValueEx.return_value = value, registry.REG_DWORD
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="win32"))
    fallback = "dark" if value == 1 else "light"
    assert taskbar.taskbar_mode(fallback) == expected
    registry.QueryValueEx.assert_called_once_with(registry.OpenKey.return_value.__enter__.return_value,
                                                  "SystemUsesLightTheme")
    registry.OpenKey.side_effect = PermissionError
    assert taskbar.taskbar_mode("dark") == "dark"
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="darwin"))
    assert taskbar.taskbar_mode("light") == "light"
    assert registry.OpenKey.call_count == 2


def test_tray_stays_sparse_at_high_dpi(qapp):
    from ui import install_theme_updates

    mode = install_theme_updates(qapp).icon_mode
    tray = create_tray(qapp, {})
    color = QColor(T.APP_ICON_MARK[mode])
    # Windows 托盘可能按已缩放的尺寸再次请求高 DPR 位图。
    for size, dpr in ((16, 1), (24, 1.5), (32, 2), (40, 2.5)):
        image = tray.icon().pixmap(QSize(size, size), dpr).toImage()
        assert image.width() == size * dpr
        _check_mark(image, color, dense=False)
    tray.deleteLater()


def test_taskbar_broadcast(qapp, monkeypatch):
    from ctypes import wintypes
    from PySide6.QtWidgets import QDialog
    from ui import theme

    updates = theme.install_theme_updates(qapp)
    original = qapp.property("theme_mode")
    qapp.setProperty("theme_mode", "light")
    mode = Mock(return_value="dark")
    with monkeypatch.context() as patch:
        patch.setattr(theme, "taskbar_mode", mode)
        tray = create_tray(qapp, {})
        dialog = QDialog()
        dialog.show()
        events = theme._TaskbarEvents(updates)
        for background in ("dark", "light"):
            mode.return_value = background
            msg = wintypes.MSG(message=0x001A)
            events.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
            qapp.processEvents()
            assert qapp.property("theme_mode") == "light"
            _check_mark(tray.icon().pixmap(QSize(32, 32), 2).toImage(),
                        QColor(T.APP_ICON_MARK[background]), dense=False)
            for icon in (dialog.windowIcon(), qapp.windowIcon()):
                assert icon.cacheKey() == app_icon(background).cacheKey()
        dialog.close()
        tray.setParent(None)
    qapp.setProperty("theme_mode", original)
    updates.refresh_icons()


def test_generated_assets(monkeypatch, tmp_path):
    monkeypatch.setattr(build_app_icon, "ICO", tmp_path / "gridstruct.ico")
    build_app_icon.main()
    for path in Path(taskbar.APP_DIR).glob("gridstruct*.svg"):
        assert (tmp_path / path.name).read_text() == path.read_text()
    for path in Path(taskbar.APP_DIR).glob("gridstruct*.ico"):
        assert (tmp_path / path.name).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("mode", [None, "light", "dark"])
def test_portable_icon(mode):
    target = build_app_icon.ICO
    if mode:
        target = target.with_name(f"gridstruct-{mode}.ico")
    data = target.read_bytes()
    assert APP_ICON_SIZES == (16, 20, 24, 28, 32, 36, 40, 48, 56, 64, 72, 96, 128, 256)
    color = QColor(T.APP_ICON_MARK[mode] if mode else T.APP_EXE_ICON_COLOR)
    if mode is None:
        assert all(_contrast(color, bg) >= 3 for bg in BACKGROUNDS.values())
    group = data[:6]
    images = {}
    assert struct.unpack_from("<HHH", data) == (0, 1, len(APP_ICON_SIZES))
    for index, size in enumerate(APP_ICON_SIZES):
        entry = 6 + 16 * index
        w, h, _, _, planes, depth, length, start = struct.unpack_from("<BBBBHHII", data, entry)
        assert (w or 256, h or 256, planes, depth) == (size, size, 1, 32)
        png = data[start:start + length]
        assert png[24:26] == bytes([8, 6])  # PNG IHDR：每通道 8 位的 RGBA。
        image = QImage.fromData(png, "PNG")
        assert image.size() == QSize(size, size) and image.hasAlphaChannel()
        _check_mark(image, color)
        expected = app_icon_image(size, color=color.name())
        assert image.convertToFormat(QImage.Format_Alpha8) == expected.convertToFormat(QImage.Format_Alpha8)
        group += data[entry:entry + 12] + struct.pack("<H", index + 1)
        images[index + 1] = {0: png}
    if mode is not None:
        return
    resources = {14: {1: {0: group}}, 3: images}
    for name in build_portable.EXECUTABLES:
        build_portable.verify_exe_icon(Path(name), resources)
    with pytest.raises(RuntimeError, match="图标组"):
        build_portable.verify_exe_icon(target, {3: images})
    for missing in (1, len(APP_ICON_SIZES)):
        partial = images.copy()
        del partial[missing]
        with pytest.raises(RuntimeError, match="图标资源"):
            build_portable.verify_exe_icon(target, {**resources, 3: partial})


def test_restore_missing_native_icons(monkeypatch):
    user = Mock()
    kernel = Mock()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user, kernel32=kernel), raising=False)
    kernel.GetModuleHandleW.return_value = 20
    user.GetDpiForWindow.return_value = 144
    user.GetSystemMetricsForDpi.side_effect = [24, 48]
    user.SendMessageW.return_value = 0
    user.LoadImageW.side_effect = [2**35, 2**36]
    taskbar._ensure_icons(10)
    assert [(call.args[2], call.args[3].value) for call in user.SendMessageW.call_args_list
            if call.args[1] == 0x0080] == [(0, 2**35), (1, 2**36)]
    assert [call.args[3:5] for call in user.LoadImageW.call_args_list] == [(24, 24), (48, 48)]
    user.SendMessageW.return_value = 1
    taskbar._ensure_icons(10)
    assert user.LoadImageW.call_count == 2


def test_taskbar_properties_live_with_native_handle(qapp, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QDialog
    from unittest.mock import call
    from ui import install_theme_updates

    updates = install_theme_updates(qapp)
    sync = Mock()
    monkeypatch.setattr("ui.theme.sync_taskbar", sync)
    monkeypatch.setattr(QGuiApplication, "platformName", lambda: "windows")
    dialog = QDialog()
    dialog.show()
    hwnd = int(dialog.winId())
    dialog.hide()
    dialog.show()
    sync.assert_called_once_with(hwnd, mode=updates.icon_mode)
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sync.call_args_list == [call(hwnd, mode=updates.icon_mode), call(hwnd, clear=True)]


@pytest.mark.parametrize("frozen", [True, False])
def test_set_taskbar_app_id_only_repairs_portable_shortcuts(monkeypatch, frozen):
    calls = []
    shell = SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=lambda value: calls.append(("aumid", value)))
    monkeypatch.setattr(taskbar.ctypes, "oledll", SimpleNamespace(shell32=shell), raising=False)
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="win32", frozen=frozen))
    monkeypatch.setattr(taskbar, "_repair_pinned_shortcuts", lambda: calls.append(("repair", None)))
    taskbar.set_taskbar_app_id()
    assert calls == [("aumid", taskbar.APP_ID)] + ([("repair", None)] if frozen else [])


def _mock_shortcut(monkeypatch, target, icon, index=0):
    read = Mock(return_value=(taskbar.APP_ID, str(target), str(icon), index))

    def save(path, new_target, new_icon):
        read.return_value = (taskbar.APP_ID, new_target or str(target), new_icon or str(icon),
                             0 if new_icon else index)

    write = Mock(side_effect=save)
    monkeypatch.setattr(taskbar, "_read_shortcut", read)
    monkeypatch.setattr(taskbar, "_write_shortcut", write)
    return write


@pytest.fixture(name="app")
def portable_app(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    root = tmp_path / "便携版"
    root.mkdir()
    for name in ("GridStruct-V2.exe", "GridStruct-Doc.exe", "gridstruct-dark.ico"):
        (root / name).touch()
    profile = tmp_path / "AppData"
    pinned = profile / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
    pinned.mkdir(parents=True)
    link = pinned / "GridStruct.lnk"
    link.touch()
    monkeypatch.setenv("APPDATA", str(profile))
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="win32", frozen=True, stderr=sys.stderr))
    ole = Mock()
    ole.CoInitialize.return_value = 0
    shell = Mock()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(ole32=ole), raising=False)
    monkeypatch.setattr(ctypes, "oledll", SimpleNamespace(shell32=shell, ole32=ole), raising=False)
    mode = Mock(return_value="dark")
    monkeypatch.setattr(taskbar, "taskbar_mode", mode)
    walk = Mock(wraps=os.walk)
    monkeypatch.setattr(os, "walk", walk)

    def start(directory, entry="GridStruct-Doc.exe"):
        taskbar.sys.executable = str(directory / entry)
        monkeypatch.setattr(taskbar, "APP_DIR", str(directory))
        taskbar.set_taskbar_app_id()

    return SimpleNamespace(root=root, profile=profile, link=link, start=start, ole=ole, shell=shell,
                           mode=mode, walk=walk, marker=root / "user-data/taskbar-shortcuts")


def test_portable_repair_once_per_directory(app, monkeypatch):
    target = app.root / "GridStruct-V2.exe"
    write = _mock_shortcut(monkeypatch, app.root / "old" / target.name, "")
    app.start(app.root)
    write.assert_called_once_with(str(app.link), str(target), None)
    previous = app.marker.read_bytes()
    app.walk.reset_mock()
    app.ole.reset_mock()
    app.mode.reset_mock()
    app.start(app.root, target.name)
    assert app.shell.SetCurrentProcessExplicitAppUserModelID.call_count == 2
    app.walk.assert_not_called()
    assert not app.ole.mock_calls
    app.mode.assert_not_called()

    moved = app.root.rename(app.root.with_name("新目录"))
    app.start(moved)
    write.assert_called_with(str(app.link), str(moved / target.name), None)
    assert (moved / app.marker.relative_to(app.root)).read_bytes() != previous
    app.start(moved)
    assert app.walk.call_count == app.ole.CoInitialize.call_count == 1


def test_portable_marker_is_per_windows_profile(app, monkeypatch):
    _mock_shortcut(monkeypatch, app.root / "GridStruct-Doc.exe", "")
    app.start(app.root)
    previous = app.marker.read_bytes()
    other = app.profile.rename(app.profile.with_name("另一用户"))
    monkeypatch.setenv("APPDATA", str(other))
    app.start(app.root)
    assert app.walk.call_count == 2
    assert app.marker.read_bytes() != previous


@pytest.mark.parametrize("broken_icon", [False, True])
def test_portable_rechecks_other_install_until_removed(app, monkeypatch, broken_icon):
    old = app.root.with_name("旧目录")
    old.mkdir()
    target = old / "GridStruct-V2.exe"
    target.touch()
    write = _mock_shortcut(monkeypatch, target, old / "missing.ico" if broken_icon else "")
    app.start(app.root)
    if broken_icon:
        write.assert_called_once_with(str(app.link), None, str(app.root / "gridstruct-dark.ico"))
    else:
        write.assert_not_called()
    assert not app.marker.exists()

    target.unlink()
    old.rmdir()
    app.start(app.root)
    write.assert_called_with(str(app.link), str(app.root / target.name), None)
    assert app.marker.is_file()
    app.start(app.root)
    assert app.walk.call_count == 2


def test_portable_rechecks_builtin_icon_from_other_install(app, monkeypatch):
    old = app.root.with_name("旧目录")
    old.mkdir()
    icon = old / "gridstruct-light.ico"
    icon.touch()
    write = _mock_shortcut(monkeypatch, app.root / "GridStruct-V2.exe", icon)
    app.start(app.root)
    write.assert_not_called()
    assert not app.marker.exists()

    icon.unlink()
    old.rmdir()
    app.start(app.root)
    write.assert_called_once_with(str(app.link), None, str(app.root / "gridstruct-dark.ico"))
    assert app.marker.is_file()
    app.start(app.root)
    assert app.walk.call_count == 2


@pytest.mark.parametrize("failure", ["read", "write", "walk", "init"])
def test_portable_retries_incomplete_scan(app, monkeypatch, failure):
    target = app.root / "GridStruct-V2.exe"
    write = _mock_shortcut(monkeypatch, app.root / "old" / target.name, "")
    with monkeypatch.context() as patch:
        if failure == "init":
            patch.setattr(app.ole.CoInitialize, "return_value", -1)
        elif failure == "walk":
            patch.setattr(os, "scandir", Mock(side_effect=PermissionError))
        else:
            patch.setattr(taskbar, f"_{failure}_shortcut", Mock(side_effect=PermissionError))
        app.start(app.root)
    assert not app.marker.exists()
    assert app.ole.CoUninitialize.call_count == (failure != "init")
    app.start(app.root)
    write.assert_called_once_with(str(app.link), str(target), None)
    assert app.marker.is_file()
    app.start(app.root)
    assert app.ole.CoInitialize.call_count == 2


@pytest.mark.parametrize("running,pinned,icon,index", [
    ("GridStruct-Doc.exe", "GridStruct-V2.exe", "gridstruct-dark.ico", 0),
    ("GridStruct-V2.exe", "GridStruct-Doc.exe", "gridstruct-dark.ico", 0),
    ("GridStruct-V2.exe", "GridStruct-V2.exe", "custom.dll", 3),
    ("GridStruct-V2.exe", "other/GridStruct-V2.exe", "other/gridstruct-dark.ico", 0),
])
def test_valid_pinned_shortcut_is_untouched(tmp_path, monkeypatch, running, pinned, icon, index):
    for name in (running, pinned, icon, "gridstruct-dark.ico"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    write = _mock_shortcut(monkeypatch, tmp_path / pinned, tmp_path / icon, index)
    result = taskbar._repair_shortcut("pinned.lnk", str(tmp_path / running),
                                      str(tmp_path / "gridstruct-dark.ico"))
    assert result.repaired == 0
    assert result.clean == (Path(pinned).parent == Path("."))
    write.assert_not_called()


@pytest.mark.parametrize("name", ["GridStruct-V2.exe", "custom.exe"])
def test_missing_or_unknown_entry_is_skipped(tmp_path, monkeypatch, name):
    running = tmp_path / "GridStruct-Doc.exe"
    icon = tmp_path / "gridstruct-dark.ico"
    for path in (running, icon, tmp_path / "custom.exe"):
        path.touch()
    write = _mock_shortcut(monkeypatch, tmp_path / "old" / name, tmp_path / "missing.ico")
    assert taskbar._repair_shortcut("pinned.lnk", str(running), str(icon)) == (0, False)
    write.assert_not_called()


@pytest.mark.parametrize("target,original_icon,index,new_target,change_icon", [
    ("old/GRIDSTRUCT-v2.EXE", "missing.ico", 0, "GridStruct-V2.exe", True),
    ("old/GridStruct-Doc.exe", "old/gridstruct-light.ico", 0, "GridStruct-Doc.exe", True),
    ("old/GridStruct-V2.exe", "custom.dll", 3, "GridStruct-V2.exe", False),
    ("GridStruct-V2.exe", "missing.ico", 0, None, True),
    ("GridStruct-V2.exe", "gridstruct-dark.ico", 2, None, True),
])
def test_repair_writes_only_broken_fields(tmp_path, monkeypatch, target, original_icon, index,
                                          new_target, change_icon):
    v2 = tmp_path / "GridStruct-V2.exe"
    doc = tmp_path / "GridStruct-Doc.exe"
    running = v2 if new_target == doc.name else doc
    icon = tmp_path / "gridstruct-dark.ico"
    (tmp_path / "old").mkdir()
    for path in (v2, doc, icon, tmp_path / "custom.dll",
                 tmp_path / "old/gridstruct-light.ico"):
        path.touch()
    write = _mock_shortcut(monkeypatch, tmp_path / target, tmp_path / original_icon, index)
    assert taskbar._repair_shortcut("pinned.lnk", str(running), str(icon)) == (1, True)
    assert taskbar._repair_shortcut("pinned.lnk", str(running), str(icon)) == (0, True)
    write.assert_called_once_with("pinned.lnk", str(tmp_path / new_target) if new_target else None,
                                  str(icon) if change_icon else None)


def _create_shortcut(path, target, icon, aumid):
    from ctypes import wintypes

    ole32 = ctypes.oledll.ole32
    ole32.CoCreateInstance.argtypes = (
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    ole32.CoCreateInstance.restype = ctypes.c_long
    link = ctypes.c_void_p()
    ole32.CoCreateInstance(taskbar._SHELL_LINK_CLSID, None, 1, taskbar._SHELL_LINK_W_IID, ctypes.byref(link))
    persist = store = None
    try:
        assert taskbar._com_call(link, 20, ctypes.c_long, (ctypes.c_wchar_p, str(target))) == 0
        assert taskbar._com_call(link, 9, ctypes.c_long, (ctypes.c_wchar_p, str(path.parent))) == 0
        assert taskbar._com_call(link, 11, ctypes.c_long, (ctypes.c_wchar_p, '--open "a b.pdf"')) == 0
        assert taskbar._com_call(link, 17, ctypes.c_long, (ctypes.c_wchar_p, str(icon)), (ctypes.c_int, 0)) == 0
        persist = taskbar._query_interface(link, taskbar._PERSIST_FILE_IID)
        store = taskbar._query_interface(link, taskbar._PROPERTY_STORE_IID)
        key = taskbar._APPUSER_FMTID + (5).to_bytes(4, "little")
        value = taskbar._StringVariant(vt=31, text=aumid)
        assert taskbar._com_call(store, 6, ctypes.c_long, (ctypes.c_void_p, key),
                                 (ctypes.c_void_p, ctypes.byref(value))) == 0
        assert taskbar._com_call(store, 7, ctypes.c_long) == 0
        assert taskbar._com_call(persist, 6, ctypes.c_long,
                                 (ctypes.c_void_p, ctypes.c_wchar_p(str(path))), (wintypes.BOOL, 1)) == 0
    finally:
        if store:
            taskbar._com_call(store, 2, wintypes.ULONG)
        if persist:
            taskbar._com_call(persist, 2, wintypes.ULONG)
        taskbar._com_call(link, 2, wintypes.ULONG)


def _check_shortcut_launch(path, directory):
    from ctypes import wintypes

    link, persist = taskbar._open_shortcut(str(path))
    try:
        for method, expected in ((8, str(directory)), (10, '--open "a b.pdf"')):
            text = ctypes.create_unicode_buffer(1024)
            assert taskbar._com_call(link, method, ctypes.c_long, (ctypes.c_wchar_p, text),
                                     (ctypes.c_int, len(text))) == 0
            assert text.value == expected
    finally:
        taskbar._com_call(persist, 2, wintypes.ULONG)
        taskbar._com_call(link, 2, wintypes.ULONG)


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows ShellLink COM")
def test_repair_stale_pinned_shortcuts(tmp_path):
    old_exe = tmp_path / "old" / "GridStruct-V2.exe"
    old_icon = tmp_path / "old" / "gridstruct-dark.ico"
    new_exe = tmp_path / "new" / "GridStruct-V2.exe"
    new_icon = tmp_path / "new" / "gridstruct-dark.ico"
    new_exe.parent.mkdir(parents=True, exist_ok=True)
    new_exe.write_bytes(b"MZ")
    doc = new_exe.with_name("GridStruct-Doc.exe")
    doc.write_bytes(b"MZ")
    new_icon.write_bytes(b"ico")
    pinned = tmp_path / "User Pinned"
    stale = pinned / "ImplicitAppShortcuts" / "437e0b17955f66bc" / "GridStruct-V2.lnk"
    stale.parent.mkdir(parents=True)
    current = pinned / "TaskBar" / "GridStruct-Doc.lnk"
    current.parent.mkdir()
    icon_only = current.with_name("GridStruct-V2.lnk")
    other = stale.with_name("Other.lnk")
    ole32 = ctypes.windll.ole32
    assert ole32.CoInitialize(None) in (0, 1)
    try:
        _create_shortcut(stale, old_exe, old_icon, taskbar.APP_ID)
        _create_shortcut(other, old_exe, old_icon, "Other.App")
        _create_shortcut(current, doc, new_icon, taskbar.APP_ID)
        _create_shortcut(icon_only, new_exe, old_icon, taskbar.APP_ID)
        assert taskbar._repair_shortcuts(str(pinned), str(doc), str(new_icon)) == (2, True)
        assert taskbar._read_shortcut(str(other)) == ("Other.App", str(old_exe), str(old_icon), 0)
        assert taskbar._read_shortcut(str(current)) == (taskbar.APP_ID, str(doc), str(new_icon), 0)
        for shortcut in (stale, icon_only):
            assert taskbar._read_shortcut(str(shortcut)) == (taskbar.APP_ID, str(new_exe), str(new_icon), 0)
        _check_shortcut_launch(stale, new_exe.parent)
        _check_shortcut_launch(icon_only, icon_only.parent)
        _check_shortcut_launch(current, current.parent)

        for running in (doc, new_exe):
            assert taskbar._repair_shortcuts(str(pinned), str(running), str(new_icon)) == (0, True)
    finally:
        ole32.CoUninitialize()
