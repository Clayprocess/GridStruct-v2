"""用合成桌面验证键盘分发、历史帧隔离和工具条所有权。"""

from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit
from shiboken6 import isValid

from capture import DesktopCapture, ScreenFrame, ScreenManager, ScreenshotFlow
from styles import tokens as T
from tools.check_capture_overlay import Detector, check_handles, event

BOX = QRect(60, 70, 280, 140)


@pytest.fixture
def flow(qapp, monkeypatch, tmp_path):
    screen = qapp.primaryScreen()
    area = QRect(0, 0, 640, 400)
    manager = ScreenManager.instance()
    monkeypatch.setattr(manager, "_records", {screen: (area, area, 1)})
    monkeypatch.setattr(manager, "cursor_sample", lambda: (QPoint(80, 90), QPoint(80, 90), screen))
    monkeypatch.setattr("settings.storage.data_directory", lambda: tmp_path)
    monkeypatch.setattr("ocr.controller._get_service", Mock())
    monkeypatch.setattr("capture.overlay.RegionDetector", Detector)
    monkeypatch.setattr("capture.flow.scan_qr", Mock())

    def grab():
        pixmap = QPixmap(area.size())
        pixmap.fill(QColor(T.PAPER_BACKGROUND))
        return DesktopCapture([ScreenFrame(screen, area, pixmap, QPoint())])

    monkeypatch.setattr("capture.flow.capture_virtual_desktop", grab)
    flow = ScreenshotFlow(qapp)
    flow.start()
    yield flow
    flow.cancel()
    flow.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.mark.parametrize("end", [QPoint(), QPoint(2, 2), QPoint(90, 2), QEvent.UngrabMouse, QEvent.WindowDeactivate])
def test_outside_reframe_is_transactional(flow, qapp, end):
    c = flow._win
    window = c._windows[0]
    grid = object()
    pixels = BOX.adjusted(0, 0, -1, -1)
    undo = (BOX, BOX, grid, BOX)
    c._before_trim = undo
    c._set_selection(BOX, pixels, grid)
    panel = flow._panel
    start = QPoint(50, 288)
    menu = panel._carets[0].menu()
    menu.popup(start)
    menu.close()
    c.mouse_press(event(start))
    assert c._sel == BOX and c.selection_pixels == pixels and panel.isVisible()
    if isinstance(end, QPoint):
        c.mouse_release(event(start + end))
    else:
        c.mouse_move(event(start + QPoint(90, 50)))
        assert c.dragging() and c._sel == BOX and not panel.isVisible()
        qapp.sendEvent(window, QEvent(end))
        c.mouse_release(event(start + QPoint(90, 50)))
    assert not c.dragging() and panel.isVisible() and panel._buttons["undo"].isEnabled()
    assert c._sel == BOX and c.selection_pixels == pixels and c._grid is grid and c._before_trim is undo
    QTest.keyClick(window, Qt.Key_1)
    assert flow._ann._capture_region == BOX


@pytest.mark.parametrize("interrupt", ["return", "tool", "escape"])
def test_reframe_interruption(flow, interrupt):
    c = flow._win
    window = c._windows[0]
    c._before_trim = (BOX, BOX, None, BOX)
    c._set_selection(BOX, BOX)
    start, end = QPoint(50, 288), QPoint(250, 345)
    c.mouse_press(event(start))
    c.mouse_move(event(end))
    if interrupt == "return":
        c.mouse_release(event(start))
        assert c._sel == c.selection_pixels == BOX and c.can_undo_trim()
        assert flow._panel.isVisible() and flow._panel._buttons["undo"].isEnabled()
    elif interrupt == "tool":
        QTest.keyClick(window, Qt.Key_1)
        assert flow._ann._capture_region == BOX and flow._ann._toolbar.isVisible()
    else:
        QTest.keyClick(window, Qt.Key_Escape)
        assert flow.idle


def test_outside_drag_commits_only_on_release(flow):
    c = flow._win
    c._before_trim = (BOX, BOX, None, BOX)
    c._set_selection(BOX, BOX, object())
    start, end = QPoint(50, 288), QPoint(250, 345)
    c.mouse_press(event(start))
    c.mouse_move(event(end))
    assert c._sel == BOX and c.selection_pixels == BOX and c._grid and c._before_trim
    c.mouse_release(event(end))
    assert c._sel == QRect(start, end) and flow._panel.isVisible()
    assert c._grid is c._before_trim is c.selection_pixels is None


def test_frozen_overlay_blocks_desktop_without_activation(flow, qapp):
    import ctypes
    from ctypes.wintypes import MSG

    c = flow._win
    window = c._windows[0]
    c._set_selection(BOX)
    QTest.keyClick(window, Qt.Key_1)
    ann = flow._ann
    qapp.processEvents()
    assert ann.windowHandle().transientParent() is None
    assert ann._toolbar.windowHandle().transientParent() is None
    assert window.windowHandle().flags() & Qt.WindowDoesNotAcceptFocus
    assert not window.windowHandle().flags() & Qt.WindowTransparentForInput
    assert window.focusPolicy() == Qt.NoFocus
    message = MSG(message=0x21)
    assert window.nativeEvent(b"windows_generic_MSG", ctypes.addressof(message)) == (True, 4)
    active = qapp.activeWindow()
    assert active in (ann, ann._toolbar)
    QTest.mouseClick(window, Qt.LeftButton, pos=QPoint(50, 288))
    assert qapp.activeWindow() is active and ann._toolbar.isVisible()
    QTest.keyClick(active, Qt.Key_2)
    assert ann._canvas.tool_id == "pencil"
    with patch.object(ann, "confirm_discard", return_value=False) as confirm:
        QTest.keyClick(active, Qt.Key_Escape)
        confirm.assert_called_once()
        assert flow._ann is ann
    QTest.keyClick(active, Qt.Key_Escape)
    assert flow.idle


def test_handles(qapp):
    check_handles()


@pytest.mark.parametrize("letter, arrow, dx, dy", [
    (Qt.Key_W, Qt.Key_Up, 0, -1), (Qt.Key_A, Qt.Key_Left, -1, 0),
    (Qt.Key_S, Qt.Key_Down, 0, 1), (Qt.Key_D, Qt.Key_Right, 1, 0),
])
def test_pixel_shortcuts(flow, letter, arrow, dx, dy):
    c = flow._win
    window = c._windows[0]
    expected = c._pointer_pos + QPoint(dx, dy)
    with patch("capture.overlay.QCursor.setPos") as move, patch.object(c._snap, "detect", create=True):
        QTest.keyClick(window, letter)
        move.assert_called_once_with(expected)
        assert window.loupe._pixel == expected and c._sel.isEmpty()
    for key, expand in ((letter, Qt.AltModifier), (arrow, Qt.ControlModifier)):
        c._set_selection(BOX)
        QTest.keyClick(window, key)
        assert c._sel == BOX.translated(dx, dy)
        QTest.keyClick(flow._panel._buttons["geo"], key, Qt.ShiftModifier)
        assert c._sel == BOX.adjusted(max(dx, 0), max(dy, 0), min(dx, 0), min(dy, 0))
        QTest.keyClick(window, key, expand)
        assert c._sel == BOX.translated(dx, dy)
    QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
    assert c._sel == window.frame.geometry
    with patch("annotate.window.save_image", return_value=True) as save:
        QTest.keyClick(window, Qt.Key_S, Qt.ControlModifier)
        save.assert_called_once()
        assert save.call_args.args[0].size() == window.frame.pixmap.size()


def test_history_restores_source_and_live_selection(flow, qapp, tmp_path):
    for i in range(11):
        c = flow._win
        c.capture.frames[0].pixmap.fill(QColor(T.ANNOTATION_COLORS[i % 6]))
        c._set_selection(BOX.translated(i, 0), BOX.translated(i, 0))
        assert c.confirm()
        flow.cancel()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
        flow.start()
    assert len(flow._history) == 10
    c = flow._win
    live = c.capture
    window = c._windows[0]
    c._set_selection(BOX)
    c.mouse_press(event(BOX.center()))
    QTest.keyClick(window, Qt.Key_Comma)
    assert c.capture is live
    c.mouse_release(event(BOX.center()))
    for i in range(10, 0, -1):
        QTest.keyClick(window, Qt.Key_Comma)
        assert c._sel == c.selection_pixels == BOX.translated(i, 0)
        assert f"历史 {i}/10 · 按 . 前进" in c.size_tip()[1]
        assert window.frame is c.capture.frames[0]
        assert window.loupe.pick(QPoint(5, 5), QPoint(5, 5)) == QColor(T.ANNOTATION_COLORS[i % 6])
    QTest.keyClick(window, Qt.Key_Comma)
    assert c._sel == BOX.translated(1, 0)
    c._set_selection(QRect())
    c._snap.regionDetected.emit(BOX)
    assert c._snap_rect.isNull()
    for _ in range(11):
        QTest.keyClick(window, Qt.Key_Period)
    assert c.capture is live and c._sel == BOX and c.selection_pixels is None
    assert "历史" not in c.size_tip()[1]
    QTest.keyClick(window, Qt.Key_Comma)
    QTest.keyClick(window, Qt.Key_W)
    assert c.selection_pixels == BOX.translated(10, -1)
    QTest.keyClick(window, Qt.Key_C, Qt.ControlModifier)
    assert flow.idle and qapp.clipboard().image().pixelColor(0, 0) == QColor(T.ANNOTATION_COLORS[4])
    assert not any(p.suffix != ".ini" for p in tmp_path.rglob("*") if p.is_file())


@pytest.fixture
def recalled(flow, qapp):
    flow._win._set_selection(BOX)
    assert flow._win.confirm()
    flow.cancel()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    flow.start()
    c = flow._win
    QTest.keyClick(c._windows[0], Qt.Key_Comma)
    assert c._sel == BOX
    return c


def test_history_return_redetects_stationary_pointer(recalled, monkeypatch):
    c = recalled
    point = BOX.center()
    c.mouse_move(event(point))
    detector = Detector()
    detector.result = BOX
    monkeypatch.setattr("capture.overlay.RegionDetector", lambda **kwargs: detector)
    QTest.keyClick(c._windows[0], Qt.Key_Period)
    assert c._sel.isNull() and c._snap.requests == [point]
    assert c._snap_rect == c._snap_shown == BOX


def test_history_blocks_longshot_until_live(flow, recalled):
    c = recalled
    window = c._windows[0]
    panel = flow._panel
    flow._longshot = Mock(is_active=True)
    actions = []
    c.actionRequested.connect(actions.append)
    QTest.keyClick(window, Qt.Key_L)
    flow.start_longshot()
    flow._longshot.start_region.assert_not_called()
    assert not actions and flow._win is c and not c._frozen
    assert panel._buttons["longshot"].isHidden() and not panel._overflow["longshot"].isVisible()
    QTest.keyClick(window, Qt.Key_Period)
    c._set_selection(BOX)
    assert panel._overflow["longshot"].isVisible()
    QTest.keyClick(window, Qt.Key_L)
    flow._longshot.start_region.assert_called_once_with(c.capture, BOX, None)


def test_history_annotation_blocks_longshot(flow, recalled):
    assert recalled.confirm()
    ann = flow._ann
    requests = []
    ann.longshotRequested.connect(requests.append)
    QTest.keyClick(ann._canvas, Qt.Key_L)
    assert not requests and flow._ann is ann and not flow._longshot_timer.isActive()
    assert ann._toolbar._buttons["longshot"].isHidden() and not ann._toolbar._overflow["longshot"].isVisible()


def test_one_panel_and_single_dispatch(flow, qapp):
    c = flow._win
    c._set_selection(BOX)
    panel = flow._panel
    editor = QLineEdit(panel)
    editor.show()
    panel.activateWindow()
    editor.setFocus()
    QTest.keyClicks(editor, "wasdt,.")
    assert editor.text() == "wasdt,." and c._sel == BOX
    editor.hide()
    c.mouse_press(event(BOX.topLeft()))
    c.mouse_move(event(BOX.topLeft() + QPoint(10, 10)))
    assert not panel.isVisible()
    c.mouse_release(event(BOX.topLeft() + QPoint(10, 10)))
    assert panel.isVisible() and panel._button_row.height() == T.OVERLAY_HEIGHT
    with patch("annotate.window.AnnotationWindow._request_redaction") as redact:
        panel.set_tool("smart")
        redact.assert_called_once_with(None)
    assert flow._ann._toolbar is panel and flow._panel is None
    assert not panel._buttons["undo"].isEnabled()
    flow.cancel()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not isValid(panel)


def test_smart_primary_scans_once_per_capture(flow):
    flow._win._set_selection(BOX)
    flow._panel._carets[3].menu().actions()[1].trigger()
    controller = flow._ann._privacy
    first = controller._request
    controller._finished(first, [], "")
    flow._ann.select_tool("arrow")
    flow._ann._toolbar._buttons["mosaic"].click()
    assert not controller.running and "未检测到敏感信息" in flow._ann._options.notice.text()
    flow.cancel()

    flow.start()
    flow._win._set_selection(BOX)
    panel = flow._panel
    button = panel._buttons["mosaic"]
    assert button.accessibleName() == "智能脱敏" and panel.selected_tool() is None
    button.click()
    assert flow._ann._toolbar is panel and panel.selected_tool() == "smart"
    second = flow._ann._privacy._request
    assert second is not None and second is not first
    button.click()
    assert flow._ann._privacy._request is second and not second.cancelled.is_set()


def test_reused_panel_ocr_reopen(flow, qapp, light_theme, monkeypatch):
    from ocr import OCRDocument
    from tools.check_ocr_capture_card import records, flush
    from ui import TranslationPreview

    monkeypatch.setattr("translation.is_installed", lambda: False)
    c = flow._win
    c._set_selection(BOX)
    bar = flow._panel
    assert c.confirm()
    window = flow._ann
    assert bar is window._toolbar
    document = OCRDocument(records(), window._render())
    assert window._ocr.adopt_document(document, window._render())
    flush(qapp)

    def check_editor(editor):
        bar.activateWindow()
        editor.setFocus()
        flush(qapp)
        assert editor.hasFocus()
        with patch.object(window, "_on_action") as action:
            QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
            QTest.keyClicks(editor, "topl")
            action.assert_not_called()
        assert editor.hasFocus()

    card = bar._ocr_feedback
    check_editor(bar.ocr_editor)
    initial = bar.height()
    bar._translate.click()
    flush(qapp)
    preview = card.findChild(TranslationPreview)
    assert preview.isVisible() and bar.height() > initial
    check_editor(preview.output)
    preview.settings.click()
    flush(qapp)
    dialog = qapp.activeModalWidget()
    assert dialog.isVisible() and dialog.windowHandle().flags() & Qt.WindowStaysOnTopHint
    dialog.reject()
    flush(qapp)
    bar.hide()
    preview.close()
    bar.show()
    flush(qapp)
    assert bar.height() == initial == bar.sizeHint().height()
    assert card.height() == card.sizeHint().height()
