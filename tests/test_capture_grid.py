"""冻结桌面的物理像素、按格拖选和实际裁剪。"""

import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QRect, Qt, QThreadPool, QCoreApplication
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPixmap

from capture import DesktopCapture, ScreenFrame, ScreenShotWindow, snap
from capture.visual_grid import visual_grids
from styles import tokens as T
from tools.check_capture_overlay import event


WHITE = QColor(T.LIGHT["card"])
LIGHT = QColor(T.LIGHT["secondary"])
DARK = QColor(T.LIGHT["foreground"])


@pytest.fixture(scope="module", autouse=True)
def grid_font(qapp):
    # Windows 离屏插件不枚举系统字体，需加载真实字形才能复现文字误检。
    if sys.platform == "win32":
        font_id = QFontDatabase.addApplicationFont(
            str(Path(os.environ["WINDIR"]) / "Fonts/arial.ttf")
        )
        yield
        QFontDatabase.removeApplicationFont(font_id)
    else:
        yield


def finish_grid():
    assert QThreadPool.globalInstance().waitForDone(5000)
    QCoreApplication.processEvents()


def sheet(dpr, ink, thickness):
    image = QImage(round(800 * dpr), round(480 * dpr), QImage.Format_RGB32)
    image.fill(WHITE)
    xs = [round(x * dpr) for x in (32, 118, 210, 304, 440, 530, 615, 720)]
    ys = [round((120 + y * 25) * dpr) for y in range(13)]
    cells = []
    with QPainter(image) as p:
        p.setPen(DARK)
        p.drawText(45, 75, "File    Insert    Data    View")
        for r in range(12):
            for c in range(7):
                if 2 <= r < 4 and 1 <= c < 4 and (r, c) != (2, 1):
                    continue
                w, h = (3, 2) if (r, c) == (2, 1) else (1, 1)
                x, y = xs[c], ys[r]
                rect = QRect(x + 1, y + 1, xs[c + w] - x, ys[r + h] - y)
                cells.append(rect)
                p.fillRect(rect.adjusted(-1, -1, thickness - 1, thickness - 1), ink)
                p.fillRect(rect.adjusted(thickness - 1, thickness - 1, -1, -1), WHITE)
                p.drawText(x + 5, y + 17, f"{r * 7 + c}.50")
    return image, cells


@pytest.mark.parametrize("dpr, ink, thickness", [(1, LIGHT, 1), (1.25, DARK, 2), (1.5, LIGHT, 1)])
def test_visual_grid(qapp, dpr, ink, thickness):
    image, cells = sheet(dpr, ink, thickness)
    frame = ScreenFrame(
        qapp.primaryScreen(),
        QRect(-800, 0, 800, 480),
        QPixmap.fromImage(image),
        QPoint(-image.width(), 40),
    )
    window = QRect(frame.physical_origin, image.size())
    (grid,) = visual_grids(frame.pixmap.toImage(), frame.physical_origin, window)
    assert sorted(c.getRect() for c in grid) == sorted(
        c.translated(frame.physical_origin).getRect() for c in cells
    )
    assert not visual_grids(frame.pixmap.toImage(), frame.physical_origin, window.adjusted(0, 0, 0, -image.height() + 100))


@pytest.mark.parametrize("page", ["blank", "text", "cards", "ruled"])
def test_no_grid(qapp, page):
    image = QImage(900, 580, QImage.Format_RGB32)
    image.fill(WHITE)
    with QPainter(image) as p:
        for y in range(20, 530, 100):
            for x in range(15, 870, 210):
                if page == "cards":
                    p.setPen(LIGHT)
                    p.drawRect(x, y, 190, 80)
                if page == "ruled":
                    p.setPen(LIGHT)
                    p.drawLine(0, y, 899, y)
                if page != "blank":
                    p.setPen(DARK)
                    for i in range(3):
                        p.drawText(x + 8, y + 20 + i * 20, "Weekly summary 12345")
    frame = ScreenFrame(qapp.primaryScreen(), image.rect(), QPixmap.fromImage(image), QPoint())
    assert not visual_grids(frame.pixmap.toImage(), frame.physical_origin, image.rect())


@pytest.fixture
def overlay(qapp, monkeypatch):
    monkeypatch.setattr(snap, "_IS_WIN", False)
    worker = Mock()
    worker.abandon_if_hung.return_value = None

    def create(image, dpr):
        image.setDevicePixelRatio(dpr)
        bounds = QRect(0, 0, round(image.width() / dpr), round(image.height() / dpr))
        frame = ScreenFrame(qapp.primaryScreen(), bounds, QPixmap.fromImage(image), QPoint())
        c = ScreenShotWindow(DesktopCapture([frame]))
        monkeypatch.setattr(c._manager, "_records", {frame.screen: (bounds, image.rect(), dpr)})
        c._snap._worker = worker
        c._snap._only_window = False
        c._snap._windows = [(1, image.rect())]
        c._snap._window_api = Mock()
        controllers.append(c)
        return c

    controllers = []
    yield create
    for c in controllers:
        c.close()


@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("thickness", [1, 2, 3])
def test_cell_crop_and_drag(overlay, native, thickness):
    image, cells = sheet(1.5, DARK, thickness)
    c = overlay(image, 1.5)
    logical = c._manager.physical_rect_to_logical
    key = (1, image.rect().getRect())
    if native:
        c._snap._cells[key] = tuple(cells)
        c._snap._hits[key] = cells[0], [cells[0]], 0, (0, 0)
    start = logical(cells[0]).center()
    merged = next(cell for cell in cells if cell.width() > 300)
    end = logical(merged).center()
    c._snap.detect(start)
    finish_grid()
    assert c._snap_rect == logical(cells[0])

    def check_crop(rect):
        expected = rect.adjusted(-1, -1, thickness - 1, thickness - 1)
        assert c.selection_pixels == expected
        crop = c.capture.crop(c._sel, c.selection_pixels).toImage()
        assert crop == image.copy(expected)
        for edge in (crop.rect().topLeft(), crop.rect().bottomRight()):
            assert all(crop.pixelColor(x, edge.y()) == DARK for x in range(crop.width()))
            assert all(crop.pixelColor(edge.x(), y) == DARK for y in range(crop.height()))

    c.mouse_press(event(start))
    c.mouse_release(event(start))
    check_crop(cells[0])
    c._set_selection(QRect())
    c._snap.redetect(start)
    c.mouse_press(event(start))
    c.mouse_move(event(end, Qt.AltModifier))
    assert c.selection_pixels is None and c._sel == QRect(start, end)
    c.mouse_release(event(end))
    check_crop(cells[0].united(merged))
    # 双击先送出一次单击，不能吃掉外扩的边线，也不能让下一次拖动脱离网格。
    edge = event(c._sel.topLeft())
    c.mouse_press(edge)
    c.mouse_release(edge)
    c.mouse_double_click(edge)
    c.mouse_release(edge)
    check_crop(cells[0].united(merged))
    assert c._grid and not c._ended
    corner = c._sel.topLeft()
    c.mouse_press(event(corner))
    c.mouse_release(event(logical(cells[1]).topLeft()))
    check_crop(cells[1].united(merged))
    c._set_selection(QRect())
    c._snap.redetect(start)
    c.mouse_press(event(start))
    c.mouse_move(event(end))
    c.mouse_release(event(end, Qt.AltModifier))
    assert c._sel == QRect(start, end) and c.selection_pixels is None and not c._grid


def test_cell_crop_clipped_to_screen(overlay):
    image, _ = sheet(1, LIGHT, 1)
    with QPainter(image) as p:
        p.fillRect(image.rect(), DARK)
        p.fillRect(image.rect().adjusted(2, 2, -2, -2), WHITE)
    c = overlay(image, 1)
    c._drag_start = image.rect().center()
    for inset in (0, 1, 2):
        c._select_cells(image.rect().adjusted(inset, inset, -inset, -inset))
        assert c.selection_pixels == image.rect()


@pytest.mark.parametrize("kind", ["mail", "chat", "explorer", "toolbar", "gaps", "settings"])
def test_ordinary_windows_do_not_snap(qapp, kind):
    image = QImage(1000, 620, QImage.Format_RGB32)
    image.fill(WHITE)
    with QPainter(image) as p:
        p.setPen(LIGHT)
        for x in (0, 175, 520, 999):
            p.drawLine(x, 0, x, 619)
        for row in range(10):
            y = 30 + row * 57
            if kind in ("mail", "chat"):
                p.drawLine(175, y, 520, y)
                p.drawEllipse(190, y + 8, 32, 32)
            elif kind == "explorer":
                p.drawLine(175, y, 999, y)
                for x in range(300, 999, 140):
                    p.drawLine(x, 0, x, 30)
            elif kind == "toolbar":
                p.drawRect(row * 50, 0, 50, 34)
            elif kind == "settings":
                p.drawRoundedRect(196, y, 740, 49, 9, 9)
            elif kind == "gaps":
                for x in (175, 350, 525, 700):
                    p.drawLine(x + 4, y, x + 171, y)
                    p.drawLine(x, y + 4, x, y + 53)
            p.setPen(DARK)
            p.drawText(240, y + 20, "Weekly update    10:30")
            p.drawText(240, y + 40, "Please review the attached file.")
            p.setPen(LIGHT)
    frame = ScreenFrame(qapp.primaryScreen(), image.rect(), QPixmap.fromImage(image), QPoint())
    assert visual_grids(frame.pixmap.toImage(), frame.physical_origin, image.rect()) == ()


@pytest.mark.parametrize("with_grid", [False, True])
def test_hover_cache_and_native_priority(overlay, monkeypatch, with_grid):
    image, cells = sheet(1, LIGHT, 1)
    if not with_grid:
        image.fill(WHITE)
    scan = Mock(wraps=visual_grids)
    monkeypatch.setattr(snap, "visual_grids", scan)
    c = overlay(image, 1)
    sd = c._snap
    sd._only_window = True
    sd.detect(cells[0].center())
    assert c._snap_rect == image.rect()
    scan.assert_not_called()
    sd._only_window = False
    for cell in cells:
        sd.detect(cell.center())
        finish_grid()
        assert c._snap_rect == (cell if with_grid else image.rect())
    scan.assert_called_once()
    point = cells[-1].center()
    native = cells[-1].adjusted(2, 1, -1, -1)
    sd._on_result(snap._Result(sd._active, [native], cells=(native,)))
    assert sd.cells_at(point) == (native,) and c._snap_rect == native
    sd.step_level(1)
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c._sel == image.rect() and c.selection_pixels == image.rect() and not c._grid


def test_grid_sampling_aligned_with_crossings(qapp):
    image = QImage(730, 420, QImage.Format_RGB32)
    image.fill(WHITE)
    with QPainter(image) as p:
        for x in range(0, 730, 91):
            p.fillRect(x, 0, 1, 420, LIGHT)
        for y in range(0, 420, 21):
            p.fillRect(0, y, 730, 1, LIGHT)
    frame = ScreenFrame(qapp.primaryScreen(), image.rect(), QPixmap.fromImage(image), QPoint())
    (grid,) = visual_grids(frame.pixmap.toImage(), frame.physical_origin, image.rect())
    assert len(grid) == 8 * 19


def dense_rows(text, size, verticals=True):
    image = QImage(1000, 620, QImage.Format_RGB32)
    image.fill(WHITE)
    xs, ys = range(32, 513, 80), range(120, 321, 20)
    with QPainter(image) as p:
        p.setPen(LIGHT)
        for y in ys:
            p.drawLine(xs[0], y, xs[-1], y)
        if verticals:
            for x in xs:
                p.drawLine(x, ys[0], x, ys[-1])
        font = QFont("Arial")
        font.setPixelSize(size)
        p.setFont(font)
        p.setPen(DARK)
        for y in ys[:-1]:
            for x in xs[:-1]:
                p.drawText(x + 2, y + 15, text)
    return image


def test_repeated_notes_do_not_close_horizontal_rules(overlay):
    image = dense_rows("Notes", 16, verticals=False)
    c = overlay(image, 1)
    point = QPoint(80, 130)
    c._snap.detect(point)
    finish_grid()
    assert not c._snap.cells_at(point)
    assert c._snap_rect == image.rect()
    assert not visual_grids(image, QPoint(), image.rect())


def test_repeated_digits_do_not_split_cells(overlay):
    image = dense_rows("123.45", 17)
    c = overlay(image, 1)
    point = QPoint(55, 130)
    c._snap.detect(point)
    finish_grid()
    assert sorted(cell.getRect() for cell in c._snap.cells_at(point)) == [
        (33 + col * 80, 121 + row * 20, 80, 20) for col in range(6) for row in range(10)
    ]
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c.selection_pixels == QRect(32, 120, 81, 21)


def test_line_elsewhere_does_not_bridge_one_pixel_gaps(overlay):
    image = dense_rows("", 16)
    with QPainter(image) as p:
        # 表格上方的真线能通过候选筛选，表内同一列的笔画却都与横线差一像素。
        p.fillRect(74, 20, 1, 70, DARK)
        for y in range(120, 320, 20):
            p.fillRect(74, y + 2, 1, 17, DARK)
    c = overlay(image, 1)
    c._snap.detect(QPoint(55, 130))
    finish_grid()
    assert c._snap_rect == QRect(33, 121, 80, 20)


def test_border_stops_at_gap_before_neighbor_text(overlay):
    image = dense_rows("", 16)
    with QPainter(image) as p:
        font = QFont("Arial")
        font.setPixelSize(16)
        p.setFont(font)
        p.setPen(DARK)
        p.drawText(113, 135, "London")
        # 固定 L 左侧留白和竖笔的位置，避免平台字体渲染差异。
        p.fillRect(113, 121, 1, 19, WHITE)
        p.fillRect(114, 123, 1, 12, DARK)
    c = overlay(image, 1)
    c._snap._cells[1, image.rect().getRect()] = (QRect(33, 121, 80, 20),)
    point = QPoint(55, 130)
    c._snap.detect(point)
    finish_grid()
    c.mouse_press(event(point))
    c.mouse_release(event(point))
    assert c.selection_pixels == QRect(32, 120, 81, 21)
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == image.copy(32, 120, 81, 21)


def test_native_window_skips_visual_grid_outside_native_cells(overlay, monkeypatch):
    image, cells = sheet(1, LIGHT, 1)
    c = overlay(image, 1)
    sd = c._snap
    point = cells[0].center()
    native = tuple(cells[1:])
    sd._cells[1, image.rect().getRect()] = native
    scan = Mock(wraps=visual_grids)
    monkeypatch.setattr(snap, "visual_grids", scan)
    sd.detect(point)
    scan.assert_not_called()
    assert c._snap_rect == image.rect()
    assert not sd.cells_at(point)
    assert sd.cells_at(cells[1].center()) == native


@pytest.mark.parametrize("interrupt", ["leave", "close", "native"])
def test_grid_worker_cancellation(overlay, monkeypatch, interrupt):
    from threading import Event, get_ident

    started, release = Event(), Event()
    seen = []

    def delayed(image, origin, window, cancelled):
        seen.append((get_ident(), isinstance(image, QImage), cancelled))
        started.set()
        release.wait(3)
        return ((QRect(0, 0, 200, 200),),)

    monkeypatch.setattr(snap, "visual_grids", delayed)
    image, cells = sheet(1, LIGHT, 1)
    c = overlay(image, 1)
    sd = c._snap
    point = cells[0].center()
    try:
        sd.detect(point)
        assert started.wait(2)
        thread, safe_image, cancelled = seen[0]
        assert thread != get_ident() and safe_image and not cancelled()
        assert c._snap_rect == image.rect()
        if interrupt == "leave":
            sd._windows.clear()
            sd.detect(point)
        elif interrupt == "close":
            c.close()
        else:
            sd._on_result(snap._Result(sd._active, cells, cells=tuple(cells)))
            assert c._snap_rect == cells[0]
        assert cancelled()
        before = QRect(c._snap_rect)
    finally:
        release.set()
        finish_grid()
    assert c._snap_rect == before and not sd._grids
