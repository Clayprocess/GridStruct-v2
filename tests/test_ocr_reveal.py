"""识别正文一次写入，渐显只改变绘制。"""

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, QSettings, Qt, QVariantAnimation
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtTest import QTest
from shiboken6 import isValid

from annotate.toolbar import FloatPanel
from ocr import OCRDocument, OCRResult, OCRState
from styles import apply_theme, tokens as T
from table import TableDialog
from table.analysis import tokens_from_results
from table.pages import ImagePage
from tools.check_ocr_capture_card import flush, records


@pytest.fixture
def pages(qapp, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: True)
    records = [OCRResult(QRect(10, 30 * i, 200, 22), "Invoice 2026. " * 6, .99) for i in range(60)]
    image = QImage(300, 1900, QImage.Format_RGB32)
    image.fill(Qt.white)
    dialog = TableDialog([ImagePage(image, records) for _ in range(2)], initial_mode="text")
    dialog.resize(980, 680)
    dialog.show()
    flush(qapp)
    yield dialog
    dialog.close()
    flush(qapp)


def test_page_switch(pages):
    first = pages.text_pane._text.viewport()
    assert first.graphicsEffect()
    pages.show_page(1)
    assert first.graphicsEffect() is None
    assert pages.text_pane._text.viewport().graphicsEffect()
    pages.show_page(0)
    assert first.graphicsEffect() is None
    pages._show_text_page()
    assert first.graphicsEffect() is None


@pytest.mark.parametrize("action", ["click", "select", "edit", "scroll", "wheel", "destroy"])
def test_interrupt(qapp, pages, action):
    editor = pages.text_pane._text
    view = editor.viewport()
    effect = view.graphicsEffect()
    assert effect and editor.toPlainText() == OCRDocument(pages.pages[0].results).text()
    if action == "click":
        QTest.mouseClick(view, Qt.LeftButton)
    elif action == "select":
        editor.selectAll()
        QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier)
        assert qapp.clipboard().text() == editor.toPlainText()
    elif action == "edit":
        editor.insertPlainText("x")
        editor.undo()
        editor.redo()
    elif action == "scroll":
        editor.verticalScrollBar().setValue(50)
    elif action == "wheel":
        qapp.sendEvent(view, QWheelEvent(QPointF(), QPointF(), QPoint(), QPoint(0, -120),
                                         Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False))
    else:
        pages._remove_pane()
        flush(qapp)
        assert not isValid(view)
    assert not isValid(effect)


def test_document_mode(pages):
    page = pages.pages[1]
    pages.apply_analysis(tokens_from_results(page.results, page.image), (), page=1)
    pages.show_page(1)
    body = pages.text_pane.body
    assert body.viewport().graphicsEffect()
    pages.set_mode("table")
    assert body.viewport().graphicsEffect() is None
    pages.set_mode("text")
    assert body.viewport().graphicsEffect() is None


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_frames(qapp, pages, mode, tmp_path):
    apply_theme(qapp, mode)
    editor = pages.text_pane._text
    check_frames(pages, editor, tmp_path, mode)
    document = OCRDocument(records())
    panel = FloatPanel(mode)
    panel.show()
    panel.set_ocr_document(document, True)
    panel.set_ocr_status("已识别 3 处文字", True, OCRState.COMPLETED)
    panel.set_position_near(QRect(20, 20, 400, 120))
    flush(qapp)
    try:
        editor = panel.ocr_editor
        check_frames(panel, editor, tmp_path, mode + "-card")
        panel.set_ocr_document(document, True)
        assert editor.viewport().graphicsEffect() is None
    finally:
        panel.close()
        panel.deleteLater()
        flush(qapp)


def check_frames(host, editor, folder, name):
    view = editor.viewport()
    anim = view.graphicsEffect().findChild(QVariantAnimation)
    anim.pause()
    assert anim.duration() == T.OCR_FADE_MS
    bounds = QRect(view.mapTo(host, view.rect().topLeft()), view.size())

    def capture():
        return host.grab(bounds).toImage()

    anim.setCurrentTime(0)
    blank = capture()
    anim.setCurrentTime(39)
    assert anim.currentValue() == pytest.approx(.4, abs=.01)
    middle = capture()
    middle.save(str(folder / f"{name}-middle.png"))
    values = []
    anim.valueChanged.connect(values.append)
    anim.setCurrentTime(anim.duration())
    assert values == [1.]
    assert view.graphicsEffect() is None
    final = capture()
    final.save(str(folder / f"{name}-final.png"))
    assert final == capture()

    def strip(image, top, bottom):
        return image.copy(0, int(image.height() * top), image.width(), int(image.height() * (bottom - top)))

    assert strip(middle, 0, .14) == strip(final, 0, .14)
    assert strip(middle, .6, 1) == strip(blank, .6, 1)
    assert strip(middle, .15, .55) not in (strip(blank, .15, .55), strip(final, .15, .55))
