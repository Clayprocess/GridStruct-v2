"""合成贴图的真实鼠标、键盘与剪贴板交互。"""

import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QColor, QCursor, QImage, QPixmap
from PySide6.QtTest import QTest

from ocr import OCRDocument, OCRResult
from pin import PinWindow
from styles import tokens as T
from tools.check_pin_cells import sheet


@pytest.fixture
def make_pin(qapp, monkeypatch):
    windows = []
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("ocr.controller._get_service", Mock())

    def create(image, records, capture=None):
        pin = PinWindow(QPixmap.fromImage(image), OCRDocument(records, image, capture=capture))
        windows.append(pin)
        pin._allow_close = True
        pin.move_content_to(QPoint(47, 47))
        pin.show()
        assert QThreadPool.globalInstance().waitForDone(5000)
        qapp.processEvents()
        return pin

    yield create
    for pin in windows:
        if not pin._closed:
            pin.close()
    qapp.clipboard().clear()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def copy(pin, app):
    QTest.keyClick(pin._content, Qt.Key_C, Qt.ControlModifier)
    return app.clipboard().text().removesuffix("\r\n")


def test_table_menu_opens_in_table_mode_before_submission(make_pin, monkeypatch):
    from table import controller

    pin = make_pin(*sheet())
    service = Mock()
    monkeypatch.setattr(controller, "_service", service)
    menu = pin._build_menu()
    next(action for action in menu.actions() if action.text() == "表格识别").trigger()
    request, = service.requested.emit.call_args.args
    dialog = request.dialog
    try:
        assert dialog.mode == "table" and not request.skip_fallback
        assert dialog.entry_document is pin._document and request.results == pin._document.raw_results
        assert not dialog._text_panes
    finally:
        dialog.close()
    service.requested.emit.reset_mock()
    next(action for action in menu.actions() if action.text() == "打开识别工作台").trigger()
    ordinary, = service.requested.emit.call_args.args
    try:
        assert ordinary.dialog.mode == "text" and ordinary.skip_fallback
        assert ordinary.dialog.entry_document is pin._document
    finally:
        ordinary.dialog.close()


def test_background_table_and_shift_select(make_pin, qapp):
    import table
    from threading import get_ident

    threads = []
    analyze = table.capture_tables

    def detect(*args):
        threads.append(get_ident())
        return analyze(*args)

    with patch("table.capture_tables", detect):
        pin = make_pin(*sheet())
    assert len(threads) == 1 and threads[0] != get_ident()
    view = pin._content.viewport()
    QTest.mouseClick(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 100))
    QTest.keyClick(view, Qt.Key_W, Qt.ControlModifier)
    assert pin.isVisible() and copy(pin, qapp) == "USD 1 200"
    assert pin._build_menu().actions()[-1].text() == "关闭贴图"
    QTest.mouseClick(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 150))
    assert copy(pin, qapp).splitlines() == ["USD 1 200", "(20)"]


def drag(view, start, end):
    QTest.mousePress(view, Qt.LeftButton, Qt.ShiftModifier, start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, end)


def test_drag_toggle_interrupt_and_move(make_pin, qapp):
    pin = make_pin(*sheet())
    view = pin._content.viewport()
    start = pin.pos()
    QTest.mousePress(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 50))
    QTest.mouseMove(view, QPoint(175, 198))
    assert copy(pin, qapp).splitlines() == ["金额", "USD 1 200", "(20)"]
    assert pin.pos() == start
    QTest.keyClick(view, Qt.Key_Escape)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 198))
    assert pin.isVisible() and copy(pin, qapp) == "" and not qapp.clipboard().image().isNull()
    drag(view, QPoint(305, 150), QPoint(175, 100))
    assert copy(pin, qapp).splitlines() == ["USD 1 200\t5", "(20)\t8"]
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(175, 150))
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(55, 50))
    assert copy(pin, qapp).splitlines() == ["项目\t\t", "\tUSD 1 200\t5", "\t\t8"]
    QCursor.setPos(view.mapToGlobal(QPoint(10, 10)))
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 10))
    QCursor.setPos(view.mapToGlobal(QPoint(40, 40)))
    QTest.mouseMove(view, QPoint(40, 40))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(10, 10))
    assert pin.pos() == start + QPoint(30, 30) and copy(pin, qapp) == ""
    assert pin._content.cells is None and not qapp.clipboard().image().isNull()
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, QPoint(60, 100))
    QTest.keyClick(view, Qt.Key_Escape)
    assert pin.isVisible()
    QTest.keyClick(view, Qt.Key_Escape)
    assert not pin.isVisible()


def test_summary_follows_pin_and_avoids_qr(make_pin, qapp):
    pin = make_pin(*sheet())
    view = pin._content.viewport()
    pin._set_qr_text(0, "synthetic", QRect(150, 140, 100, 80))
    QTest.mousePress(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 100))
    assert pin._summary is None
    QTest.mouseMove(view, QPoint(175, 150))
    bar = pin._summary
    assert bar.isVisible() and bar.row.count.text() == "计数 2 ·"
    assert bar.row.total.text() == "求和 1,180" and bar.row.average.text() == "· 均值 590"
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(175, 150))
    QTest.mouseClick(bar.row.total, Qt.LeftButton)
    assert qapp.clipboard().text() == "1180"
    for key in (Qt.Key_2, Qt.Key_2, Qt.Key_2, Qt.Key_1):
        QTest.keyClick(view, key)
        pin.zoom(1.1)
        pin.move_content_to(pin.content_position() + QPoint(10, 10))
        qapp.processEvents()
        assert bar.isVisible() and qapp.primaryScreen().availableGeometry().contains(bar.geometry())
        assert not bar.geometry().intersects(pin._qr_actions.geometry())
        assert copy(pin, qapp).splitlines() == ["USD 1 200", "(20)"]
    QTest.mouseDClick(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(55, 50))
    assert pin._expanded_pos is not None and not bar.isVisible()
    QTest.mouseDClick(view, Qt.LeftButton, Qt.ShiftModifier, QPoint(55, 50))
    assert pin._expanded_pos is None and copy(pin, qapp) == ""
    pin._reset_view()
    drag(view, QPoint(175, 100), QPoint(175, 150))
    bar = pin._summary
    pin.close()
    assert not bar.isVisible()


def test_formula_selection(make_pin, qapp):
    from dataclasses import replace

    image, records = sheet()
    records[3] = replace(records[3], text="+1+2")
    records[4] = replace(records[4], text="-500.00")
    pin = make_pin(image, records)
    drag(pin._content.viewport(), QPoint(60, 100), QPoint(175, 100))
    assert copy(pin, qapp) == "'+1+2\t-500.00"
    assert r"""<td style="mso-number-format:'\@'">+1+2</td><td>-500.00</td>""" in qapp.clipboard().mimeData().html()


@pytest.mark.parametrize("start", [QPoint(45, 100), QPoint(133, 117)])
def test_plain_drag_promotes_cross_cell_only(make_pin, qapp, start):
    from dataclasses import replace
    from table.summary import selection_summary

    image, records = sheet()
    records[0] = replace(records[0], text="编号")
    records[3] = replace(records[3], text="0012345678901234567")
    records[6] = replace(records[6], text="=1+2")
    pin = make_pin(image, records)
    view = pin._content.viewport()
    origin = pin.pos()
    QTest.mousePress(view, Qt.LeftButton, pos=start)
    end = QPoint(180, 150)
    QTest.mouseMove(view, end)
    assert pin._summary.row.total.text() == "求和 1,180"
    assert pin._summary.row.excluded.text() == "· 已排除 2 格"
    cells = pin._content.cells
    stats = selection_summary(cells.block.document, cells.selected)
    assert (pin._summary.row._summary, pin._summary.row._excluded) == (stats.summary, stats.excluded)
    QTest.mouseRelease(view, Qt.LeftButton, pos=end)
    assert pin.pos() == origin and not pin._content.selected_text()
    assert copy(pin, qapp).splitlines() == ["0012345678901234567\tUSD 1 200", "'=1+2\t(20)"]
    data = qapp.clipboard().mimeData()
    assert data.hasHtml() and r"mso-number-format:'\@'" in data.html()
    assert "0012345678901234567" in data.html()

    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(42, 100))
    if start.x() == 133:
        QTest.mouseMove(view, end)
        assert pin._content.cells
    QTest.mouseMove(view, QPoint(78, 100))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(78, 100))
    part = copy(pin, qapp)
    assert part and part in records[3].text and len(part) < len(records[3].text)
    assert pin._content.cells is None and pin._summary is None


@pytest.mark.parametrize("move_inside", [True, False])
@pytest.mark.parametrize("move_outside", [False, True])
def test_plain_drag_past_bottom_keeps_table_copy(make_pin, qapp, move_inside, move_outside):
    from dataclasses import replace

    image, records = sheet()
    records[3] = replace(records[3], text="0012345678901234567")
    records[6] = replace(records[6], text="=1+2")
    pin = make_pin(image, records)
    view = pin._content.viewport()
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(31, 100))
    if move_inside:
        QTest.mouseMove(view, QPoint(130, 150))
        QTest.mouseMove(view, QPoint(130, 183))
        assert pin._content.cells.selected == {(1, 0), (2, 0)}
    outside = QPoint(130, 184)
    if move_outside:
        QTest.mouseMove(view, outside)
    QTest.mouseRelease(view, Qt.LeftButton, pos=outside)
    assert pin._content.cells.selected == {(1, 0), (2, 0)}
    assert copy(pin, qapp).splitlines() == ["0012345678901234567", "'=1+2"]
    data = qapp.clipboard().mimeData()
    assert data.hasHtml() and r"mso-number-format:'\@'" in data.html()
    assert "0012345678901234567" in data.html()


@pytest.mark.parametrize("switch_pin", [False, True])
def test_pin_focus_loss_cancels_lookup_and_hides_card(make_pin, qapp, switch_pin):
    from dataclasses import replace
    from PySide6.QtGui import QFocusEvent

    image, records = sheet()
    records[4] = replace(records[4], text="250 bps")
    if switch_pin:
        other = make_pin(*sheet())
        other.move_content_to(QPoint(397, 307))
    pin = make_pin(image, records)
    popup = pin._content.word_popup
    for visible in (False, True):
        pin.activateWindow()
        qapp.processEvents()
        QTest.mouseMove(pin.windowHandle(), QPoint(8, 8))
        QTest.mouseMove(pin.windowHandle(), pin._content.viewport().mapTo(pin, QPoint(175, 100)))
        assert popup._wait.isActive()
        if visible:
            QTest.qWait(430)
            assert popup.isVisible()
        if switch_pin:
            other.activateWindow()
            qapp.processEvents()
            assert other.isActiveWindow()
        else:
            qapp.sendEvent(pin._content, QFocusEvent(QEvent.FocusOut))
        assert not popup._wait.isActive() and not popup.isVisible()


def test_hover_conversion_and_table_hint(make_pin, qapp):
    from dataclasses import replace
    from capture import ScreenManager
    from shiboken6 import isValid

    screens = ScreenManager.instance().screens
    image, records = sheet()
    records[4] = replace(records[4], text="250 bps")
    pin = make_pin(image, records)
    popup = pin._content.word_popup
    assert popup._wait.interval() == 350
    for point in (QPoint(8, 8), QPoint(175, 100)):
        QTest.mouseMove(pin.windowHandle(), pin._content.viewport().mapTo(pin, point))
    assert "跨格拖选" in pin._content.toolTip()
    QTest.qWait(430)
    assert popup.isVisible() and "2.50%" in popup.meaning.text()
    QTest.mouseClick(popup.meaning, Qt.LeftButton)
    assert qapp.clipboard().text() == "2.50%"
    QTest.mousePress(pin._content.viewport(), Qt.LeftButton, pos=point)
    assert not popup.isVisible()
    QTest.mouseRelease(pin._content.viewport(), Qt.LeftButton, pos=point)
    pin.close()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert screens and all(isValid(screen) for screen in screens)


@pytest.mark.parametrize("ink", ["red", "blue"])
def test_scan_uses_clean_pixels_and_quick_grid(make_pin, ink):
    from ocr import remove_stamps, stamp_regions
    from table.capture import analyze_region
    from tools.benchmark_font_tables import render

    image, records, rows = render(ink)
    cleaned = remove_stamps(image, stamp_regions(image))
    assert cleaned != image
    from table import capture_tables
    with patch("table.capture_tables", wraps=capture_tables) as scan, \
            patch("table.capture.analyze_region", wraps=analyze_region) as analyze:
        pin = make_pin(image, records)
    assert scan.call_args.args[0] == cleaned
    assert analyze.call_args.kwargs["quick"] and analyze.call_args.kwargs["selected_only"]
    assert pin._content.tables[0].document.rows == rows
    assert pin.image().toImage().convertToFormat(image.format()) == image


def test_all_pins_menu_on_text_and_background(make_pin, qapp, monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtGui import QContextMenuEvent
    import pin

    settings = QSettings(str(tmp_path / "keys.ini"), QSettings.IniFormat)
    settings.setValue("hotkey/toggle_pins", "F7")
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    first, second = make_pin(*sheet()), make_pin(*sheet())
    monkeypatch.setattr(pin, "_open_pins", [first, second])
    monkeypatch.setattr(pin, "_hidden_pins", set())
    view = first._content.viewport()
    for pos in (QPoint(8, 8), QPoint(175, 100)):
        labels = []

        def choose():
            menu = qapp.activePopupWidget()
            menu.close()
            for action in menu.actions():
                if action.text() == "全部贴图":
                    for child in action.menu().actions():
                        labels.append(child.text())
                        if child.text() == "隐藏全部贴图\tF7":
                            child.trigger()

        QTimer.singleShot(0, choose)
        qapp.sendEvent(view, QContextMenuEvent(QContextMenuEvent.Mouse, pos, view.mapToGlobal(pos)))
        assert labels == ["整齐排列全部贴图", "隐藏全部贴图\tF7"]
        assert not first.isVisible() and not second.isVisible()
        pin.toggle_pins()
        assert first.isVisible() and second.isVisible()


def test_copy_unwrap_and_clean_menu(make_pin, qapp):
    from dataclasses import replace
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication

    image, records = sheet()
    records[3] = replace(records[3], text="第一\r\n行\t说明")
    pin = make_pin(image, records)
    view = pin._content.viewport()
    plain = "复制选中单元格（去折行）"
    clean = "清洗为 Excel 数字并复制"
    assert not {plain, clean}.intersection(a.text() for a in pin._build_menu().actions())
    drag(view, QPoint(60, 100), QPoint(175, 150))
    assert copy(pin, qapp).splitlines() == ["第一行 说明\tUSD 1 200", "乙\t(20)"]
    actions = {}

    def choose():
        menu = QApplication.activePopupWidget()
        actions.update((a.text(), a) for a in menu.actions())
        menu.close()
        if clean in actions:
            actions[clean].trigger()

    pos = QPoint(175, 100)
    QTimer.singleShot(0, choose)
    qapp.sendEvent(view, QContextMenuEvent(QContextMenuEvent.Mouse, pos, view.mapToGlobal(pos)))
    assert plain in actions and clean in actions
    assert qapp.clipboard().text().splitlines() == ["第一行 说明\t1200", "乙\t-20"]
    assert copy(pin, qapp).splitlines() == ["第一行 说明\tUSD 1 200", "乙\t(20)"]


@pytest.mark.parametrize("cached", [False, True], ids=["scan", "cache"])
@pytest.mark.parametrize("columns, width", [(1, 13), (3, 10), (3, 11), (3, 12), (3, 13)])
def test_prose_does_not_activate(make_pin, qapp, cached, columns, width):
    from table import capture_layout

    image = QImage(1200, 240, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    lines = ["雨停后我们沿着河岸继续往前走", "花园里的树木已经长出了新叶", "远处的山坡渐渐被夕阳照亮了"]
    records = [OCRResult(QRect(20 + 380*c, 20 + 35*r, 300, 23), text[:width], .99)
               for r in range(5) for c, text in enumerate(lines[:columns])]
    capture = capture_layout(image, records, Event()) if cached else None
    pin = make_pin(image, records, capture)
    assert not pin._content.tables and not pin._summary
    QTest.mouseClick(pin._content.viewport(), Qt.LeftButton, Qt.ShiftModifier, QPoint(50, 30))
    assert copy(pin, qapp) == "" and not qapp.clipboard().image().isNull()


@pytest.mark.parametrize("cached", [False, True], ids=["scan", "cache"])
@pytest.mark.parametrize("field", ["表头", "短字段", "编号"])
def test_chinese_borderless_table_still_selectable(make_pin, qapp, cached, field):
    from table import capture_layout

    image = QImage(1200, 240, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    rows = [["滨江新区第一实验小学", "滨江新区建设路东校区", "春季开放时间另行通知"] for _ in range(5)]
    if field == "表头":
        rows[0] = ["名称", "地址", "备注"]
    else:
        for i, row in enumerate(rows):
            row[0] = "东校区" if field == "短字段" else f"滨江新区第一实验小学{i}"
    records = [OCRResult(QRect(20 + 380*c, 20 + 35*r, 300, 23), text, .99)
               for r, row in enumerate(rows) for c, text in enumerate(row)]
    capture = capture_layout(image, records, Event()) if cached else None
    pin = make_pin(image, records, capture)
    QTest.mouseClick(pin._content.viewport(), Qt.LeftButton, Qt.ShiftModifier, QPoint(50, 65))
    assert copy(pin, qapp) == rows[1][0]


@pytest.mark.parametrize("zoom", [1, 2])
def test_cached_merge_dpr_and_rotation(make_pin, qapp, zoom):
    from dataclasses import replace
    from table import capture_layout
    from table.model import CellMerge

    image, records = sheet()
    layout = capture_layout(image, records, Event())
    block, = layout.page.blocks
    grid = block.document.grid.with_merge(CellMerge(0, 0, 1, 2))
    block = replace(block, document=replace(block.document, grid=grid))
    layout = replace(layout, page=replace(layout.page, blocks=(block,)))
    image.setDevicePixelRatio(2)
    records = [replace(r, box=QRect(r.box.topLeft()/2, r.box.size()/2)) for r in records]
    with patch("table.capture_tables") as detect:
        pin = make_pin(image, records, layout)
        detect.assert_not_called()
    view = pin._content.viewport()
    pin.zoom(zoom)
    for pixel in (QPoint(180, 55), QPoint(165, 180), QPoint(220, 165), QPoint(55, 220)):
        point = (pixel * zoom + QPoint(7, 7)) / pin.devicePixelRatioF()
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert copy(pin, qapp) == "项目\t"
        assert 'colspan="2"' in qapp.clipboard().mimeData().html()
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert copy(pin, qapp) == ""
        QTest.keyClick(view, Qt.Key_2)


@pytest.mark.parametrize("dpr", [1.25, 1.5, 2])
def test_cached_merge_on_scaled_screen(dpr):
    target = f"{Path(__file__).resolve()}::test_cached_merge_dpr_and_rotation"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=str(dpr),
               QT_SCREEN_SCALE_FACTORS="1")
    subprocess.run([sys.executable, "-m", "pytest", "-q", target], env=env, check=True, timeout=45)


def test_fractional_cell_boundary(make_pin):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QMouseEvent

    pin = make_pin(*sheet())
    view = pin._content
    pin.zoom(1.25)
    for x in (139.9, 140.1):
        pos = QPointF(7 + 1.25 * x, 7 + 1.25 * 100)
        event = QMouseEvent(QEvent.MouseMove, pos, pos, Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        assert view._pixel(event).x() == pytest.approx(x)


def test_late_result_after_ocr_invalidated(make_pin, qapp):
    image, records = sheet()
    pin = make_pin(image, records)
    drag(pin._content.viewport(), QPoint(175, 100), QPoint(175, 150))
    controller = pin._ocr_controller
    controller.invalidate()
    assert pin._summary is None and not pin._content.tables
    controller.adopt_document(OCRDocument(records, image), QPixmap.fromImage(image))
    assert QThreadPool.globalInstance().waitForDone(5000)
    controller.invalidate()
    qapp.processEvents()
    assert not pin._content.tables


def test_fast_ctrl_toggle_on_blank_part_of_cell(make_pin, qapp):
    pin = make_pin(*sheet())
    view = pin._content.viewport()
    point = QPoint(250, 125)
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
    assert copy(pin, qapp) == "USD 1 200"
    QTest.mouseDClick(view, Qt.LeftButton, Qt.ControlModifier, point)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ControlModifier, point)
    assert pin.isVisible() and copy(pin, qapp) == ""


def test_automatic_ocr_borderless_table(qapp, monkeypatch):
    from time import monotonic
    from ocr import OCREngine, controller
    from tests.test_capture_document import sheet as report

    image, results = report(4, ruled=False)
    service = controller._Service(qapp)
    monkeypatch.setattr(controller, "_get_service", lambda: service)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    recognize = Mock(return_value=results)
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    pin = PinWindow(QPixmap.fromImage(image))
    pin._allow_close = True
    pin.show()
    try:
        pin.recognize_in_background()
        deadline = monotonic() + 5
        while not pin._content.tables and monotonic() < deadline:
            QTest.qWait(10)
        recognize.assert_called_once()
        drag(pin._content.viewport(), QPoint(165, 115), QPoint(165, 155))
        assert copy(pin, qapp).splitlines() == ["12", "34"]
        assert pin._summary.row.total.text() == "求和 46"
    finally:
        pin.close()
        service.shutdown()
        qapp.clipboard().clear()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_double_click_and_output_keys(make_pin, qapp, tmp_path, monkeypatch):
    image, records = sheet()
    pin = make_pin(image, records)
    view = pin._content.viewport()
    point = QPoint(175, 100)
    QTest.mouseClick(view, Qt.LeftButton, pos=point)
    QTest.mouseDClick(view, Qt.LeftButton, pos=point)
    QTest.mouseRelease(view, Qt.LeftButton, pos=point)
    assert qapp.clipboard().text() == "USD 1 200" and pin.isVisible()
    QTest.keyClick(view, Qt.Key_1)
    assert pin._rotation == 270
    QTest.keyClick(view, Qt.Key_2)
    assert pin._rotation == 0
    QTest.mouseClick(view, Qt.LeftButton, pos=QPoint(8, 8))
    QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
    assert qapp.clipboard().image() == image
    path = tmp_path / "pin.png"
    monkeypatch.setattr("pin.window.QFileDialog.getSaveFileName", lambda *_: (str(path), "PNG (*.png)"))
    QTest.keyClick(view, Qt.Key_S, Qt.ControlModifier)
    assert QImage(str(path)) == image
    QTest.mouseDClick(view, Qt.LeftButton, pos=QPoint(8, 8))
    assert pin._closed
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(8, 8))


def test_toggle_visible_pins(qapp, monkeypatch, tmp_path):
    import pin
    from main import _bind_hotkeys
    from PySide6.QtCore import QSettings
    from tray import create_tray

    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr(pin, "_schedule_save", Mock())
    monkeypatch.setattr(pin, "save_pins", Mock())
    monkeypatch.setattr(pin, "_open_pins", [])
    monkeypatch.setattr(pin, "_hidden_pins", set())
    callbacks = dict.fromkeys(("pin", "screenshot", "record", "document", "selection"), Mock())
    tray = create_tray(qapp, callbacks)
    keys = Mock()
    keys.register.side_effect = range(1, 10)
    settings = QSettings(str(tmp_path / "keys.ini"), QSettings.IniFormat)
    apply, _ = _bind_hotkeys(keys, callbacks, settings, tray)
    assert not apply({"toggle_pins": "F7"})
    toggle = keys.register.call_args.args[1]
    menu = tray.contextMenu()
    action = next(a for a in menu.actions() if a.text() == "隐藏全部贴图\tF7")
    try:
        first = pin.show_text_pin("first", QPoint(70, 80))
        first.set_topmost(False)
        first.set_locked(True)
        first.set_opacity(.65)
        second = pin.show_text_pin("second")
        other = pin.show_text_pin("editing")
        other.hide()
        before = first.geometry(), first.state(), first.windowOpacity()
        action.trigger()
        assert not first.isVisible() and not second.isVisible()
        menu.aboutToShow.emit()
        assert action.text() == "显示全部贴图\tF7"
        second._allow_close = True
        second.close()
        new = pin.show_text_pin("new")
        toggle()
        assert first.isVisible() and new.isVisible() and not other.isVisible()
        assert (first.geometry(), first.state(), first.windowOpacity()) == before
        assert not pin.pins_hidden()
        menu.aboutToShow.emit()
        assert action.text() == "隐藏全部贴图\tF7"
    finally:
        for window in list(pin._open_pins):
            window._allow_close = True
            window.close()
        tray.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
