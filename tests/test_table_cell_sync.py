"""结果格与原图共用处理后页面的物理像素坐标。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QAbstractAnimation, QPoint, QPointF, QRect, QRectF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from table import TableDialog
from table.analysis import TableResult
from table.deskew import straighten
from table.grid import Candidate, Suggestion
from table.model import CellMerge, GridSpec
from table.pages import ImagePage
from tools.benchmark_font_tables import render
from tools.preview_table_workbench import create_preview


@pytest.fixture(autouse=True)
def _workbench_settings(tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "workbench.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: True)


@pytest.fixture
def desk(qapp):
    dialog = create_preview()
    dialog.resize(1200, 720)
    dialog.show()
    qapp.processEvents()
    dialog.space.set_scale(3)
    yield dialog
    dialog.close()


def _scroll(dialog):
    area = dialog._area
    return QPoint(area.horizontalScrollBar().value(), area.verticalScrollBar().value())


def _finish(dialog, rect):
    assert dialog._canvas.focus_rect() == rect
    move = dialog.space._cell_move
    assert move.state() == QAbstractAnimation.Running
    move.setCurrentTime(move.duration())
    assert move.state() == QAbstractAnimation.Stopped
    view = dialog._area.viewport()
    center = rect.center() * dialog._canvas.scale + dialog._canvas.pos()
    for value, axis, bar in ((center.x(), view.width(), dialog._area.horizontalScrollBar()),
                             (center.y(), view.height(), dialog._area.verticalScrollBar())):
        assert abs(value - axis / 2) <= .5 or (value < axis / 2 and bar.value() == 0) or (
            value > axis / 2 and bar.value() == bar.maximum())


def test_click_navigation_edit_and_pending(desk, qapp):
    table = desk._table
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(table.item(1, 1)).center())
    _finish(desk, QRectF(295, 295, 182, 65))
    QTest.keyClick(table, Qt.Key_Right)
    _finish(desk, QRectF(477, 295, 129, 65))
    QTest.keyClick(table, Qt.Key_Tab)
    _finish(desk, QRectF(606, 295, 152, 65))
    QTest.keyClick(table, Qt.Key_Backtab, Qt.ShiftModifier)
    _finish(desk, QRectF(477, 295, 129, 65))
    table.editItem(table.currentItem())
    QTest.keyClick(desk.cell_editor(), Qt.Key_Return)
    qapp.processEvents()
    _finish(desk, QRectF(606, 295, 152, 65))
    desk._commit_editor()
    QTest.keyClick(table, Qt.Key_F8)
    _finish(desk, QRectF(606, 425, 152, 65))


def test_interrupt_and_reverse_click(desk, qapp):
    space, canvas, table = desk.space, desk._canvas, desk._table
    table.setCurrentCell(1, 0)
    move = space._cell_move
    move.setCurrentTime(60)
    before = _scroll(desk)
    QTest.keyClick(table, Qt.Key_Right)
    assert _scroll(desk) == before
    _finish(desk, QRectF(295, 295, 182, 65))
    table.setCurrentCell(6, 4)
    point = QPoint(385, 327) * 3
    before = _scroll(desk)
    QTest.mouseClick(canvas, Qt.LeftButton, pos=point)
    assert (table.currentRow(), table.currentColumn()) == (1, 1)
    assert canvas.focus_rect() == QRectF(295, 295, 182, 65)
    assert move.state() == QAbstractAnimation.Stopped and _scroll(desk) == before
    table.setCurrentCell(6, 4)
    QTest.mousePress(canvas, Qt.MiddleButton, pos=point)
    assert move.state() == QAbstractAnimation.Stopped
    QTest.mouseMove(canvas, point + QPoint(17, 18))
    QTest.mouseRelease(canvas, Qt.MiddleButton, pos=point + QPoint(17, 18))
    assert _scroll(desk) != before
    table.setCurrentCell(5, 4)
    assert move.state() == QAbstractAnimation.Running
    qapp.sendEvent(canvas, QWheelEvent(point, canvas.mapToGlobal(point), QPoint(), QPoint(0, 120),
                                     Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False))
    assert move.state() == QAbstractAnimation.Stopped and space.scale > 3
    table.setCurrentCell(6, 4)
    assert move.state() == QAbstractAnimation.Running
    desk.show_page(1)
    assert move.state() == QAbstractAnimation.Stopped
    table.setCurrentCell(6, 4)
    assert move.state() == QAbstractAnimation.Running
    desk.close()
    assert move.state() == QAbstractAnimation.Stopped


def test_no_motion_hidden_and_regions(desk):
    table, space = desk._table, desk.space
    with patch("ui.motion.motion_enabled", return_value=False):
        table.setCurrentCell(3, 2)
        assert space._cell_move.state() == QAbstractAnimation.Stopped
        delta = QPointF(541.5, 457.5) * space.scale + desk._canvas.pos() - QRectF(desk._area.viewport().rect()).center()
        assert abs(delta.x()) <= .5 and abs(delta.y()) <= .5
    table.setCurrentCell(0, 0)
    assert space._cell_move.state() == QAbstractAnimation.Running
    space.toggle("source")
    assert space._cell_move.state() == QAbstractAnimation.Stopped
    table.setCurrentCell(5, 4)
    assert space.hidden and space._cell_move.state() == QAbstractAnimation.Stopped
    space.toggle("source")
    table.setCurrentCell(1, 1)
    assert space._cell_move.state() == QAbstractAnimation.Running
    desk._regions_button.click()
    assert desk._regions_mode and space._cell_move.state() == QAbstractAnimation.Stopped


def _result(x, y):
    grid = GridSpec((0, 54, 108, 162, 216, 270), (0, 200, 400, 600),
                    (CellMerge(1, 1, 3, 2),))
    return TableResult(QRect(x, y, 600, 270), (), Suggestion(Candidate(grid, "structure", 1), (), ""))


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("angle,ink", [(-15, "red"), (15, "blue")])
@pytest.mark.parametrize("scale", [1.375, 2.625])
def test_scan_merged_cell_pixels(qapp, light_theme, rotation, angle, ink, scale):
    from PySide6.QtGui import QColor, QTransform
    from styles import tokens as T

    # 纸面原表为 660×370，先做反向变换。零旋转走自动检测，其他组合手动去章与纠偏。
    image = straighten(render(ink)[0], angle).transformed(QTransform().rotate(-rotation))
    page = ImagePage(image, rotation=rotation, correction=-angle if rotation else 0,
                     stamp_removal=bool(rotation))
    output = page.render()
    assert abs(page.correction + angle) < .5 and page.stamp_removal
    x, y = round(output.width() / 2 - 300), round(output.height() / 2 - 120)
    dialog = TableDialog([page], initial_mode="table")
    try:
        dialog.apply_analysis((), [_result(x, y)])
        dialog.resize(1200, 720)
        dialog.show()
        qapp.processEvents()
        dialog.space.set_scale(scale)
        dialog.space.pan(QPoint(1000, 1000))
        table = dialog._table
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(table.item(1, 1)).center())
        rect = QRectF(x + 200, y + 54, 200, 108)
        _finish(dialog, rect)
        canvas = dialog._canvas
        # 底图真实表线与绿色内描边均需命中同一条边，不能仅检查内部记录的矩形。
        assert min(output.pixelColor(x + 200 + i, y + 80).lightness() for i in range(-2, 3)) < 200
        viewport = dialog._area.viewport()
        shot = viewport.grab().toImage()
        left = (x + 200) * scale + canvas.x()
        middle = (y + 108) * scale + canvas.y()
        dpr = shot.devicePixelRatio()
        assert shot.pixelColor(round((left + 1) * dpr - .5), int(middle * dpr)) == QColor(T.LIGHT["table_green"])
    finally:
        dialog.close()


def test_same_index_different_table_and_page(desk):
    desk.apply_analysis((), [_result(30, 40), _result(210, 490)], page=0)
    desk.apply_analysis((), [_result(140, 130)], page=1)
    assert desk._canvas.focus_rect() == QRectF(30, 40, 200, 54)
    desk._tabs.setCurrentIndex(1)
    assert desk._canvas.focus_rect() == QRectF(210, 490, 200, 54)
    desk.show_page(1)
    assert desk._canvas.focus_rect() == QRectF(140, 130, 200, 54)
    desk.show_page(0)
    assert desk._canvas.focus_rect() == QRectF(210, 490, 200, 54)
    desk._table.setCurrentCell(-1, -1)
    assert desk._canvas.focus_rect().isEmpty()
    desk.apply_analysis((), [_result(700, 40)], page=0)
    desk._table.setCurrentCell(1, 2)
    assert desk._canvas.focus_rect().isEmpty()
    assert desk.space._cell_move.state() == QAbstractAnimation.Stopped


def test_same_cell_recenter_comfort_zone_and_edge(desk):
    table = desk._table
    table.setCurrentCell(3, 2)
    _finish(desk, QRectF(477, 425, 129, 65))
    desk.space.pan(QPoint(8, 10))
    before = _scroll(desk)
    point = table.visualItemRect(table.currentItem()).center()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=point)
    assert desk.space._cell_move.state() == QAbstractAnimation.Stopped and _scroll(desk) == before
    desk.space.pan(QPoint(400, 200))
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=point)
    _finish(desk, QRectF(477, 425, 129, 65))
    desk.apply_analysis((), [_result(0, 0)])
    table.setCurrentCell(2, 2)
    _finish(desk, QRectF(400, 108, 200, 54))
    table.setCurrentCell(0, 0)
    _finish(desk, QRectF(0, 0, 200, 54))
    assert desk._area.verticalScrollBar().value() == 0


def test_grid_edit_takes_over(desk):
    from table.editor import ADD_HORIZONTAL
    desk._table.setCurrentCell(0, 0)
    desk._choose_tool(ADD_HORIZONTAL)
    assert desk.space._cell_move.state() == QAbstractAnimation.Stopped
    assert desk._canvas.focus_rect().isEmpty()
    desk._choose_tool(ADD_HORIZONTAL)
    canvas = desk._canvas
    assert canvas.focus_rect() == QRectF(60, 230, 235, 65)
    desk._table.setCurrentCell(6, 4)
    QTest.mousePress(canvas, Qt.LeftButton, pos=canvas.bounds.topLeft() * 3)
    assert canvas._bounds_drag and canvas.focus_rect().isEmpty()
    assert desk.space._cell_move.state() == QAbstractAnimation.Stopped
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=canvas.bounds.topLeft() * 3)
    assert canvas.focus_rect() == QRectF(758, 620, 182, 65)
