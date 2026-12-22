"""合成贴图的真实鼠标、键盘与剪贴板交互。"""

from threading import Event
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QColor, QImage, QPixmap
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
        pin.move(40, 40)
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
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(view, QPoint(40, 40))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(40, 40))
    assert pin.pos() == start + QPoint(30, 30) and copy(pin, qapp) == ""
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
        pin.move(pin.pos() + QPoint(10, 10))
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


def test_cached_merge_dpr_and_rotation(make_pin, qapp):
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
    pin.zoom(2)
    for point in (QPoint(180, 55), QPoint(165, 180), QPoint(220, 165), QPoint(55, 220)):
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert copy(pin, qapp) == "项目\t"
        assert 'colspan="2"' in qapp.clipboard().mimeData().html()
        QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, point)
        assert copy(pin, qapp) == ""
        QTest.keyClick(view, Qt.Key_2)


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
