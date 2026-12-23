"""真实画布拖选文字，跨浮动工具条改色。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPixmap, QTextCursor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from annotate import AnnotationWindow
from styles import apply_theme, tokens as T

RED, BLUE, GREEN = (QColor(T.ANNOTATION_COLORS[i]) for i in (0, 3, 4))


@pytest.fixture
def isolated(qapp, tmp_path):
    (tmp_path / "settings.ini").touch()
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service"):
        yield
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture
def window(qapp, isolated):
    image = QPixmap(400, 240)
    image.fill(T.PAPER_BACKGROUND)
    view = AnnotationWindow(image, QPoint(100, 100))
    view.show()
    qapp.processEvents()
    yield view
    view.close()


def start_text(window):
    window.select_tool("text")
    canvas = window._canvas
    QApplication.processEvents()
    QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=QPoint(40, 40))
    QTest.keyClicks(canvas, "ABCDE")
    return canvas.scene().focusItem()


def drag(window, item, start=1, end=4):
    canvas = window._canvas
    view = canvas.viewport()
    layout = item.document().firstBlock().layout()
    line = layout.lineAt(0)

    def point(pos):
        local = layout.position() + QPointF(line.cursorToX(pos)[0], line.height() / 2)
        return canvas.mapFromScene(item.mapToScene(local))

    QTest.mousePress(view, Qt.LeftButton, pos=point(start))
    QTest.mouseMove(view, point(end))
    QTest.mouseRelease(view, Qt.LeftButton, pos=point(end))
    assert item.textCursor().selectedText() == "BCD"


def swatch(window, tip):
    return next(b for b in window._options.findChildren(QToolButton, "Swatch") if b.toolTip() == tip and b.isVisible())


def colors(item):
    result = []
    cursor = QTextCursor(item.document())
    while cursor.movePosition(QTextCursor.NextCharacter):
        brush = cursor.charFormat().foreground()
        result.append(brush.color() if brush.style() != Qt.NoBrush else item.defaultTextColor())
    return result


def test_drag_preset_keeps_edit_and_tool_preferences(window):
    canvas = window._canvas
    item = start_text(window)
    drag(window, item)
    defaults = {key: QColor(style.color) for key, style in canvas.styles.items()}
    prefs = canvas._settings
    before = {key: prefs.value(key) for key in prefs.allKeys() if key.endswith("/color")}
    window._toolbar.activateWindow()
    QApplication.processEvents()
    QTest.mouseClick(swatch(window, "蓝"), Qt.LeftButton)
    QApplication.processEvents()
    assert colors(item) == [RED, BLUE, BLUE, BLUE, RED]
    assert (item.textCursor().anchor(), item.textCursor().position()) == (1, 4)
    assert item.hasFocus() and canvas._undo.count() == 0
    assert item.style.color == RED and {key: s.color for key, s in canvas.styles.items()} == defaults
    assert {key: prefs.value(key) for key in prefs.allKeys() if key.endswith("/color")} == before
    QTest.keyClicks(canvas, "X")
    assert item.toPlainText() == "AXE"


def choose_color(window, item, value):
    initial = []

    def respond():
        dialog = QApplication.activeModalWidget()
        initial.append(dialog.currentColor())
        # 模拟原生对话框接管焦点时收起选区。
        cursor = item.textCursor()
        cursor.clearSelection()
        item.setTextCursor(cursor)
        if value is None:
            dialog.reject()
        else:
            dialog.setCurrentColor(value)
            dialog.accept()

    QTimer.singleShot(0, respond)
    swatch(window, "当前颜色，点击自定义").click()
    QApplication.processEvents()
    return initial[0]


@pytest.mark.parametrize("accept", [True, False])
def test_custom_color_recovers_selection(window, accept):
    item = start_text(window)
    drag(window, item, 4, 1)
    value = QColor(GREEN)
    value.setAlpha(128)
    choose_color(window, item, value if accept else None)
    assert colors(item) == [RED] + [value if accept else RED] * 3 + [RED]
    assert item.hasFocus() and (item.textCursor().anchor(), item.textCursor().position()) == (4, 1)
    assert window._canvas.style.color == RED and not window._canvas._undo.count()


def reopen(canvas, item):
    view = canvas.viewport()
    center = canvas.mapFromScene(item.sceneBoundingRect().center())
    QTest.mouseDClick(view, Qt.LeftButton, pos=center)
    QTest.mouseRelease(view, Qt.LeftButton, pos=center)
    QTest.keyClick(canvas, Qt.Key_Home)
    assert item.isSelected() and item.hasFocus()


@pytest.mark.parametrize("action", ["copy", "save", "switch", "enter", "reopen"])
def test_export_matches_unselected_pixels(window, qapp, tmp_path, action):
    canvas = window._canvas
    item = start_text(window)
    if action == "reopen":
        canvas.finish_editing()
        reopen(canvas, item)
    drag(window, item)
    if action in ("save", "switch", "enter"):
        canvas.update_style("color", BLUE)
    QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
    assert qapp.clipboard().text() == "BCD"
    window.finished.connect(qapp.clipboard().setPixmap)
    if action == "save":
        path = str(tmp_path / "color.png")
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(path, "PNG (*.png)")):
            window.trigger_action("save")
        actual = QImage(path)
    elif action == "switch":
        window.select_tool("rect")
        actual = canvas.render_to_pixmap().toImage()
    else:
        if action == "enter":
            QTest.keyClick(canvas, Qt.Key_Return, Qt.ControlModifier)
        else:
            window.trigger_action("copy")
        actual = qapp.clipboard().image()
    cursor = item.textCursor()
    selected = cursor.hasSelection()
    cursor.clearSelection()
    item.setTextCursor(cursor)
    expected = canvas.render_to_pixmap().toImage()
    assert actual.convertToFormat(QImage.Format_ARGB32) == expected.convertToFormat(QImage.Format_ARGB32)
    assert not selected and canvas._undo.count() == 1


@pytest.mark.parametrize("existing", [False, True])
def test_other_styles_keep_partial_text_color(window, existing):
    canvas = window._canvas
    item = start_text(window)
    if existing:
        canvas.finish_editing()
        reopen(canvas, item)
    drag(window, item, 4, 1)
    swatch(window, "蓝").click()
    choose_color(window, item, None)
    assert colors(item) == [RED, BLUE, BLUE, BLUE, RED]
    shade = QColor(GREEN)
    shade.setAlpha(128)
    choose_color(window, item, shade)
    expected = [RED, shade, shade, shade, RED]
    assert colors(item) == expected and item.hasFocus()
    assert item.textCursor().selectedText() == "BCD" and canvas._undo.count() == int(existing)
    QTest.keyClick(canvas, Qt.Key_End)
    for key, value in [("font_size", 24), ("text_bold", True), ("text_italic", True), ("text_underline", True),
                       ("text_outline", True), ("outline_color", BLUE), ("text_background", True),
                       ("background_color", GREEN), ("text_alignment", "right")]:
        canvas.update_style(key, value)
        assert getattr(item.style, key) == value and colors(item) == expected, key


@pytest.mark.parametrize("target", [RED, GREEN])
@pytest.mark.parametrize("committed", [False, True])
def test_explicit_whole_box_color_replaces_mixed_text(window, target, committed):
    canvas = window._canvas
    item = start_text(window)
    item.setHtml("<b>A</b>BCD<i>E</i>")
    drag(window, item)
    canvas.update_style("color", BLUE)
    QTest.keyClick(canvas, Qt.Key_End)
    if committed:
        canvas.finish_editing()
    canvas.update_style("color", target)
    assert colors(item) == [target] * 5
    cursor = item.textCursor()
    cursor.setPosition(1)
    assert cursor.charFormat().font().bold()
    cursor.setPosition(5)
    assert cursor.charFormat().fontItalic()
    if committed:
        canvas.update_style("color", target)
        assert canvas._undo.count() == 2
        canvas.undo()
        assert colors(item) == [RED, BLUE, BLUE, BLUE, RED] and item.style.color == RED
        canvas.redo()
        assert colors(item) == [target] * 5 and item.style.color == target


def test_current_color_follows_selection_and_alpha_not_default(window, qapp):
    canvas = window._canvas
    item = start_text(window)
    drag(window, item, 4, 1)
    shade = QColor(BLUE)
    shade.setAlpha(128)
    choose_color(window, item, shade)
    assert choose_color(window, item, None) == shade
    assert swatch(window, "蓝").isChecked()
    swatch(window, "绿").click()
    shade = QColor(GREEN)
    shade.setAlpha(128)
    assert colors(item) == [RED, shade, shade, shade, RED]
    wheel = QWheelEvent(QPointF(50, 50), QPointF(), QPoint(), QPoint(0, -120), Qt.NoButton,
                        Qt.ControlModifier, Qt.NoScrollPhase, False)
    qapp.sendEvent(canvas.viewport(), wheel)
    shade.setAlphaF(0.4)
    assert colors(item) == [RED, shade, shade, shade, RED]
    QTest.keyClick(canvas, Qt.Key_Home)
    for _ in range(2):
        QTest.keyClick(canvas, Qt.Key_Right)
    assert item.textCursor().position() == 2 and not item.textCursor().hasSelection()
    assert choose_color(window, item, None) == RED
    QTest.keyClick(canvas, Qt.Key_End)
    assert swatch(window, "红").isChecked() and choose_color(window, item, None) == RED
    for _ in range(4):
        QTest.keyClick(canvas, Qt.Key_Left, Qt.ShiftModifier)
    assert item.textCursor().selectedText() == "BCDE"
    assert not any(swatch(window, tip).isChecked() for tip in "红黑白蓝绿黄")
    assert choose_color(window, item, None) == shade
    QTest.keyClick(canvas, Qt.Key_Home)
    drag(window, item)
    assert swatch(window, "绿").isChecked() and canvas.style.color == RED
    canvas.finish_editing()
    reopen(canvas, item)
    drag(window, item)
    assert swatch(window, "绿").isChecked()
    canvas.finish_editing()
    assert swatch(window, "红").isChecked()


def test_document_history_does_not_cross_canvas_commits(window):
    canvas = window._canvas
    item = start_text(window)
    drag(window, item)
    canvas.update_style("color", BLUE)
    QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
    assert colors(item) == [RED] * 5 and swatch(window, "红").isChecked()
    QTest.keyClick(canvas, Qt.Key_Y, Qt.ControlModifier)
    blue = [RED, BLUE, BLUE, BLUE, RED]
    assert colors(item) == blue and canvas._undo.count() == 0
    first = canvas.render_to_pixmap().toImage()
    canvas.undo()
    assert item.scene() is None
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == first
    reopen(canvas, item)
    QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
    assert colors(item) == blue and not item.document().isRedoAvailable()
    drag(window, item, 4, 1)
    canvas.update_style("color", GREEN)
    QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
    assert colors(item) == blue and not item.document().isUndoAvailable()
    QTest.keyClick(canvas, Qt.Key_Y, Qt.ControlModifier)
    green = [RED, GREEN, GREEN, GREEN, RED]
    second = canvas.render_to_pixmap().toImage()
    assert second != first and colors(item) == green and canvas._undo.count() == 2
    canvas.undo()
    assert colors(item) == blue and canvas.render_to_pixmap().toImage() == first
    canvas.redo()
    assert colors(item) == green and canvas.render_to_pixmap().toImage() == second
    reopen(canvas, item)
    QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
    canvas.update_style("color", BLUE)
    assert colors(item) == [BLUE] * 5 and item.style.color == RED and item.hasFocus()
    QTest.keyClick(canvas, Qt.Key_Backspace)
    canvas.finish_editing()
    assert item.scene() is None and canvas._undo.count() == 3
    canvas.undo()
    assert colors(item) == green and canvas.render_to_pixmap().toImage() == second


def test_same_effective_foreground_does_not_create_history(window):
    canvas = window._canvas
    item = start_text(window)
    canvas.finish_editing()
    reopen(canvas, item)
    drag(window, item)
    swatch(window, "红").click()
    assert item.textCursor().selectedText() == "BCD" and not item.document().isUndoAvailable()
    canvas.finish_editing()
    assert canvas._undo.count() == 1


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("dpr", [1, 1.25, 1.5, 2])
def test_pin_rich_text_across_paragraphs(qapp, isolated, light_theme, mode, dpr):
    import pin

    apply_theme(qapp, mode)
    image = QPixmap(round(400 * dpr), round(240 * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(T.THEMES[mode]["background"])
    with patch("pin._auto_recognize"), patch("pin._schedule_save"), patch("pin.save_pins"), patch("pin.show_toast"):
        original = pin.show_pin(image)
        original.annotateRequested.emit(original)
        annotation = original.annotation
        try:
            canvas = annotation._canvas
            item = start_text(annotation)
            QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
            data = QMimeData()
            data.setHtml("<p><b>甲𠀀</b></p><p><i>乙丙</i></p>")
            qapp.clipboard().setMimeData(data)
            QTest.keyClick(canvas, Qt.Key_V, Qt.ControlModifier)
            assert item.toPlainText() == "甲𠀀\n乙丙"
            cursor = item.textCursor()
            cursor.movePosition(QTextCursor.Start)
            cursor.movePosition(QTextCursor.NextCharacter)
            cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor, 3)
            assert cursor.selectedText() == "𠀀\u2029乙"
            item.setTextCursor(cursor)
            shade = QColor(BLUE)
            shade.setAlpha(128)
            canvas.update_style("color", shade)
            assert choose_color(annotation, item, None) == shade
            expected = canvas.render_to_pixmap().toImage()
            assert expected.size() == image.size() and expected != image.toImage()
            assert colors(item)[:2] == [RED, shade] and colors(item)[-2:] == [shade, RED]
            cursor = item.textCursor()
            cursor.setPosition(3)
            assert cursor.charFormat().font().bold()
            cursor.setPosition(5)
            assert cursor.charFormat().fontItalic()
            reopen(canvas, item)
            QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
            canvas.update_style("color", GREEN)
            canvas.finish_editing()
            canvas.undo()
            assert canvas.render_to_pixmap().toImage() == expected
            assert colors(item)[:2] == [RED, shade] and colors(item)[-2:] == [shade, RED]
            canvas.redo()
            assert colors(item)[:2] == [GREEN] * 2 and colors(item)[-2:] == [GREEN] * 2
            canvas.undo()
            reopen(canvas, item)
            QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
            QTest.keyClick(canvas, Qt.Key_Return, Qt.ControlModifier)
            assert qapp.clipboard().image() == expected
            assert pin._open_pins[-1].image().toImage() == expected
        finally:
            annotation.close()
            replacement = pin._open_pins[-1]
            replacement._allow_close = True
            replacement.close()


def test_whole_color_for_text_and_shape_is_one_command(window):
    canvas = window._canvas
    item = start_text(window)
    drag(window, item)
    canvas.update_style("color", BLUE)
    window.select_tool("rect")
    view = canvas.viewport()
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(200, 100))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(250, 150))
    rect, = canvas.scene().selectedItems()
    canvas.select_all_marks()
    canvas.update_style("color", GREEN)
    assert rect.style.color == GREEN and colors(item) == [GREEN] * 5
    canvas.undo()
    assert rect.style.color == RED and colors(item) == [RED, BLUE, BLUE, BLUE, RED]
    canvas.redo()
    assert rect.style.color == GREEN and colors(item) == [GREEN] * 5
