"""冻结桌面的物理像素、按格拖选和实际裁剪。"""

import os
from pathlib import Path
import sys
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QThreadPool, QCoreApplication
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPixmap

from capture import DesktopCapture, ScreenFrame, ScreenShotWindow, snap
from capture.visual_grid import local_grids, visual_grids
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
    assert not local_grids(image, QPoint(), image.rect())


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
    assert not local_grids(image, QPoint(), image.rect())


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


def pdf_table(rows=6, cols=8, *, height=54, width=72, broken=False, merged=False):
    image = QImage(cols * width + 66, rows * height + 81, QImage.Format_RGB32)
    image.fill(WHITE)
    cells = []
    with QPainter(image) as p:
        p.setPen(DARK)
        for r in range(rows):
            for c in range(cols):
                if merged and (r, c) == (1, 2):
                    continue
                x, y = 30 + c * width, 30 + r * height
                w = width * (2 if merged and (r, c) == (1, 1) else 1)
                cells.append(QRect(x + 1, y + 1, w, height))
                p.drawRect(x, y, w, height)
                if broken:
                    for a in (x, x + w):
                        p.fillRect(a, y + height // 2, 1, 3, WHITE)
                    for b in (y, y + height):
                        p.fillRect(x + width // 2, b, 3, 1, WHITE)
                p.drawText(x + 6, y + height // 2, str(100 * r + c))
    return image, cells


def press_scanned(c, first):
    pos = c._manager.physical_rect_to_logical(first).center()
    d = c._snap
    d.detect(pos)
    d._on_result(snap._Result(d._active, [c.capture.frames[0].pixmap.rect()]))
    finish_grid()
    finish_grid()
    assert d.pixels == first and d.source == "visual"
    c.mouse_press(event(pos))
    assert c._cell_anchor == first


@pytest.mark.parametrize("dpr", [1, 1.5])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("rows, cols", [(3, 3), (6, 8), (12, 16)])
def test_scanned_drag_actual_crop(overlay, rows, cols, reverse, dpr):
    image, cells = pdf_table(rows, cols, broken=True)
    c = overlay(image, dpr)
    first, last = (cells[-1], cells[0]) if reverse else (cells[0], cells[-1])
    press_scanned(c, first)
    end = c._manager.physical_rect_to_logical(last).center()
    # 两次事件之间可跨过多个块，不能依赖中途收到 mouseMove。
    c.mouse_release(event(end))
    expected = first.united(last).adjusted(-1, -1, 0, 0)
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == image.copy(expected), c.selection_pixels
    assert c.selection_pixels == expected and c.selection_pixels.contains(c._pointer_pixel)


@pytest.mark.parametrize("same_row", [True, False])
def test_scanned_drag_across_disconnected_tables_does_not_clamp(overlay, same_row):
    image, cells = pdf_table(broken=True)
    page = QImage(1500, 480, QImage.Format_RGB32)
    page.fill(WHITE)
    with QPainter(page) as painter:
        painter.drawImage(0, 0, image)
        painter.drawImage(800, 0, image)
    c = overlay(page, 1.5)
    press_scanned(c, cells[0])
    other = (cells[1] if same_row else cells[-1]).translated(800, 0)
    end = c._manager.physical_rect_to_logical(other).center() if same_row else QPointF(818.45, 220.45)
    c.mouse_release(event(end))
    bounds = c.capture.pixel_bounds(c._sel, c.selection_pixels)
    assert not c._grid and bounds.contains(c._pointer_pixel) and bounds.contains(c._drag_pixel)
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == page.copy(bounds)


def test_scanned_drag_reuses_tiles_after_reversal(overlay, monkeypatch):
    image, cells = pdf_table(12, 16, broken=True, merged=True)
    c = overlay(image, 1)
    scan = Mock(wraps=local_grids)
    monkeypatch.setattr(snap, "local_grids", scan)
    press_scanned(c, cells[0])
    assert scan.call_count == 1
    for cell in (cells[4], cells[90], cells[-1]):
        c.mouse_move(event(cell.center()))
        assert c.selection_pixels == cells[0].united(cell).adjusted(-1, -1, 0, 0)
    count = scan.call_count
    assert count > 1
    assert all(call.args[2].width() <= 832 and call.args[2].height() <= 640 for call in scan.call_args_list)
    c.mouse_move(event(cells[1].center(), Qt.AltModifier))
    assert c.selection_pixels is None
    c.mouse_move(event(cells[-1].center()))
    merged = next(cell for cell in cells if cell.width() == 144)
    c.mouse_release(event(merged.center()))
    expected = cells[0].united(merged).adjusted(-1, -1, 0, 0)
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == image.copy(expected)
    assert scan.call_count == count


@pytest.mark.parametrize("native", [True, False])
def test_scanned_drag_respects_native_or_control(overlay, monkeypatch, native):
    image, cells = pdf_table(12, 16, broken=True)
    c = overlay(image, 1)
    d = c._snap
    first, last = cells[0].adjusted(3, 3, -3, -3), cells[-1].adjusted(3, 3, -3, -3)
    start, end = first.center(), last.center()
    d.detect(start)
    finish_grid()
    finish_grid()
    scan = Mock(wraps=local_grids)
    monkeypatch.setattr(snap, "local_grids", scan)
    result = {"cells": (first, last)} if native else {"control": first}
    d._on_result(snap._Result(d._active, [first], **result))
    c.mouse_press(event(start))
    c.mouse_release(event(end))
    expected = first.united(last).adjusted(-1, -1, 0, 0) if native else QRect(start, end)
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == image.copy(expected)
    scan.assert_not_called()


def test_two_complete_rows_need_shared_edges(qapp):
    image, cells = pdf_table(2, 11, height=94, width=58)
    (grid,) = visual_grids(image, QPoint(), image.rect())
    assert set(grid) == set(cells)
    assert not visual_grids(image, QPoint(), image.rect().adjusted(0, 0, 0, -60))
    with QPainter(image) as p:
        p.fillRect(30, 218, 58, 1, WHITE)
    assert not visual_grids(image, QPoint(), image.rect())
    for rows, h in [(1, 94), (2, 16)]:
        image, _ = pdf_table(rows, 11, height=h)
        assert not visual_grids(image, QPoint(), image.rect())
        assert not local_grids(image, QPoint(), image.rect())


@pytest.mark.parametrize("effect", ["noise", "gaps", "merged", "dark", "skew", "tilted", "blur"])
def test_scanned_pdf_cells(qapp, effect):
    import cv2

    image, cells = pdf_table(broken=effect in ("gaps", "merged", "dark"), merged=effect == "merged")
    rgba = np.frombuffer(image.bits(), np.uint8).reshape(image.height(), image.width(), 4)
    if effect == "noise":
        noise = np.random.default_rng(123).normal(0, 10, rgba.shape[:2])
        rgba[:, :, :3] = (rgba[:, :, :3] + noise[:, :, None]).clip(0, 255)
    elif effect == "dark":
        image.invertPixels()
    elif effect == "blur":
        rgba[:] = cv2.GaussianBlur(rgba, (3, 3), .8)
    elif effect in ("skew", "tilted"):
        matrix = cv2.getRotationMatrix2D(image.rect().center().toTuple(), .25 if effect == "skew" else 1, 1)
        rgba[:] = cv2.warpAffine(rgba, matrix, image.size().toTuple(), borderMode=cv2.BORDER_REPLICATE)
    if effect == "tilted":
        assert not local_grids(image, QPoint(), image.rect())
        return
    origin = QPoint(-920, 49)
    (grid,) = local_grids(image, origin, image.rect().translated(origin))
    assert len(grid) == len(cells)
    for cell in cells:
        target = cell.translated(origin)
        actual = next(r for r in grid if r.contains(target.center()))
        assert max(abs(a - b) for a, b in zip(actual.getCoords(), target.getCoords())) <= 2


@pytest.mark.parametrize("effect", ["plain", "shadow", "inverted", "two_rows", "grain"])
def test_faded_scan_with_gaps(qapp, effect):
    import cv2

    image, cells = pdf_table(rows=2 if effect == "two_rows" else 6, broken=True)
    rgba = np.frombuffer(image.bits(), np.uint8).reshape(image.height(), image.width(), 4)
    rgba[:] = cv2.GaussianBlur(rgba, (5, 5), 1.1)
    rgba[:, :, :3] = 205 + rgba[:, :, :3] * .19
    if effect == "shadow":
        rgba[:, :, :3] -= np.linspace(0, 58, image.width(), dtype=np.uint8)[None, :, None]
    if effect == "inverted":
        image.invertPixels()
    if effect == "grain":
        noise = np.random.default_rng(90210).normal(0, 2, rgba.shape[:2])
        rgba[:, :, :3] = (rgba[:, :, :3] + noise[:, :, None]).clip(0, 255)
    grids = local_grids(image, QPoint(), image.rect())
    if effect == "two_rows":
        assert not grids
    else:
        (grid,) = grids
        assert set(grid) == set(cells)


def test_local_grid_repeated_stroke_beside_border(qapp):
    image, cells = pdf_table(broken=True)
    with QPainter(image) as p:
        for y in range(30, 354, 54):
            p.fillRect(109, y + 8, 1, 32, DARK)
    (grid,) = local_grids(image, QPoint(), image.rect())
    assert set(grid) == set(cells)


def test_scan_denoising_does_not_join_open_corners(qapp):
    image, cells = pdf_table()
    with QPainter(image) as p:
        for cell in cells:
            for x in (cell.left() - 1, cell.right()):
                for y in (cell.top() - 1, cell.bottom()):
                    p.fillRect(x - 2, y - 2, 5, 5, WHITE)
    assert not local_grids(image, QPoint(), image.rect())


def test_partial_roi_and_missing_divider(qapp):
    image, cells = pdf_table(broken=True)
    with QPainter(image) as p:
        p.fillRect(102, 50, 1, 18, WHITE)
    (grid,) = local_grids(image, QPoint(), image.rect().adjusted(0, 0, -60, -70))
    assert set(grid) == {r for r in cells[2:] if r.right() < 580 and r.bottom() < 330}


def test_local_grid_same_window_and_control_priority(overlay, monkeypatch):
    image, cells = pdf_table(broken=True)
    page = QImage(1600, 600, QImage.Format_RGB32)
    page.fill(WHITE)
    with QPainter(page) as p:
        p.drawImage(0, 0, image)
        p.drawImage(800, 0, sheet(1, LIGHT, 1)[0])
    c = overlay(page, 1)
    d = c._snap
    scan = Mock(wraps=local_grids)
    monkeypatch.setattr(snap, "local_grids", scan)
    d.detect(QPoint(865, 130))
    finish_grid()
    assert d.source == "visual" and not scan.called
    pos = cells[1].center()
    d.detect(pos)
    stale = d._active
    assert stale.check_role
    finish_grid()
    button = cells[1].adjusted(6, 6, -6, -6)
    assert not d.cells_at(pos)
    d._on_result(snap._Result(stale, [button], control=button))
    assert d.pixels == button and not d.cells_at(pos)
    pos = cells[2].center()
    d.detect(pos)
    d._on_result(snap._Result(d._active, [page.rect()]))
    d._on_result(snap._Result(stale, [button], control=button))
    assert d.pixels == cells[2] and d.cells_at(pos)
    scan.assert_called_once()
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c.selection_pixels == cells[2].adjusted(-1, -1, 0, 0)


@pytest.mark.parametrize("broken", [False, True])
@pytest.mark.parametrize("control_first", [False, True])
def test_two_row_action_never_commits_visual(overlay, broken, control_first):
    image, cells = pdf_table(2, 8, broken=broken)
    c = overlay(image, 1)
    d = c._snap
    button = cells[0].adjusted(6, 6, -6, -6)
    pos = button.center()
    d.detect(pos)
    request = d._active
    if not control_first:
        finish_grid()
        finish_grid()
    c.mouse_press(event(pos))
    c.mouse_release(event(pos))
    assert c._click_timer.isActive() and not c._sel
    d._on_result(snap._Result(request, [button], control=button))
    finish_grid()
    assert c.selection_pixels == button and not c._grid


def test_delayed_local_grid_preserves_selected_parent(overlay):
    image, cells = pdf_table(broken=True)
    c = overlay(image, 1)
    d = c._snap
    pos = cells[0].center()
    text = cells[0].adjusted(3, 9, -3, -9)
    row = cells[0].united(cells[7])
    d.detect(pos)
    d._on_result(snap._Result(d._active, [row, text]))
    d.step_level(1)
    assert d.pixels == row
    finish_grid()
    finish_grid()
    assert d.pixels == row and not d.cells_at(pos)
    d.step_level(-1)
    assert d.pixels == cells[0] and d.cells_at(pos)


def test_local_scan_cancelled_on_tile_change(overlay, monkeypatch):
    from threading import Event

    started, release = Event(), Event()

    def delayed(image, origin, window, cancelled):
        started.set()
        release.wait(3)
        return ((QRect(0, 0, 200, 200),),)

    image, cells = pdf_table(broken=True)
    c = overlay(image, 1)
    d = c._snap
    key = (1, image.rect().getRect()), c.capture.frames[0].screen
    d._grids[key] = ()
    monkeypatch.setattr(snap, "local_grids", delayed)
    try:
        d.detect(cells[0].center())
        assert started.wait(2)
        old, cancel = d._grid_request
        d.detect(cells[-1].center())
        assert cancel.is_set()
        d._on_grid(cancel, ((cells[-1],),))
        assert old not in d._grids and d.pixels == image.rect()
    finally:
        release.set()
        finish_grid()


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
    assert not local_grids(image, QPoint(), image.rect())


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
