"""快捷 OCR 只用合成页面，验证同一份文字证据从后台到剪贴板。"""

import csv
from io import StringIO
from threading import Event, get_ident
from time import monotonic, sleep
from unittest.mock import Mock, patch

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRect, QSettings, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QTextCursor
from PySide6.QtTest import QTest

from annotate import AnnotationWindow, FloatPanel
from ocr import OCRDocument, OCREngine, OCRResult, OCRState, controller
from styles import apply_theme, tokens as T
from table import TableBlock, capture_layout
from tools.check_ocr_capture_card import flush


def sheet(columns=9, *, ruled=True):
    image = QImage(120 * columns + 40, 250, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = [OCRResult(QRect(20, 5, 320, 20), "Quarterly report", .99)]
    rows = [("Item", "Amount", "Rate"), ("location", "12", "250 bps"), ("A&B", "34", "open")]
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for r, row in enumerate(rows):
            for c in range(columns):
                x, y = 20 + 120*c, 55 + 42*r
                if ruled:
                    painter.drawRect(x, y, 120, 42)
                text = row[c] if c < len(row) else f"R{r}C{c}"
                records.append(OCRResult(QRect(x+10, y+10, 85, 20), text, .99))
    records.append(OCRResult(QRect(20, 210, 320, 20), "Closing notes", .99))
    return image, records


def prepare(image, results):
    return OCRDocument(results, image, capture=capture_layout(image, results, Event()))


@pytest.fixture
def panel(qapp, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: True)
    apply_theme(qapp, "light")
    bar = FloatPanel()
    bar.show()
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen:
        screen.return_value.availableGeometry.return_value = QRect(0, 0, 1200, 820)
        yield bar
    qapp.clipboard().clear()
    bar.close()
    bar.deleteLater()
    flush(qapp)


def present(panel, doc, app):
    panel.set_ocr_document(doc, True)
    panel.set_ocr_status("已识别", True, OCRState.COMPLETED)
    panel.set_position_near(QRect(750, 40, 420, 160))
    flush(app)
    return panel.ocr_editor


def hover(panel, word, meaning):
    editor = panel.ocr_editor
    cursor = editor.document().find(word)
    cursor.setPosition(cursor.selectionStart() + 1)
    point = editor.cursorRect(cursor).center()
    view = editor.viewport()
    QTest.mouseMove(panel.windowHandle(), view.mapTo(panel, point + QPoint(3, 0)))
    QTest.mouseMove(panel.windowHandle(), view.mapTo(panel, point))
    assert panel.word_popup._wait.interval() == 350
    QTest.qWait(420)
    assert panel.word_popup.isVisible() and meaning in panel.word_popup.meaning.text()
    panel.word_popup.dismiss()


def test_columns_are_editable(qapp, panel):
    image = QImage(830, 300, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    raw = [OCRResult(QRect(x, y, w, h), text, .99) for text, x, y, w, h in [
        ("No. A", 680, 10, 125, 18), ("Company", 15, 30, 279, 40),
        ("location", 310, 30, 140, 14), ("Branch", 15, 68, 195, 12),
        ("District", 310, 48, 160, 14), ("Address", 310, 66, 410, 14),
        ("Left", 15, 160, 300, 18), ("Right", 420, 160, 300, 18),
        ("12 34", 15, 187, 300, 18), ("End", 420, 187, 300, 18),
    ]]
    with patch("table.analysis.SlanetPlus") as model:
        doc = prepare(image, raw)
        model.assert_not_called()
    editor = present(panel, doc, qapp)
    assert not editor.isReadOnly() and doc.preview is None
    assert panel._ocr_feedback.width() == panel._button_row.width()
    assert doc.text().split() == "Company Branch location District Address No. A Left 12 34 Right End".split()
    hover(panel, "location", "位置")
    editor.setTextCursor(editor.document().find("12 34"))
    assert editor._footer.total.text() == "求和 46"
    panel._choose_ocr_layout("single")
    assert "\n" not in editor.toPlainText()
    editor.insertPlainText("Edited")
    assert doc.draft and "Edited" in doc.draft


def test_three_prose_columns_are_not_a_borderless_table(qapp, panel):
    image = QImage(1360, 340, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    columns = [
        ("The path through the old garden", "follows the river to the north",
         "before turning into the woods", "where the morning light shines",
         "through the leaves overhead."),
        ("Every spring the local school", "opens its doors to the public",
         "and the children show visitors", "how they grow fresh vegetables",
         "in the small courtyard behind it."),
        ("On the far side of the valley", "the first train of the morning",
         "climbs towards the quiet town", "and stops at the old station",
         "just as the sun begins to rise."),
    ]
    # 模拟 Arial 21px 样本的十五个识别框，按横行交错输入，不能依赖引擎的返回顺序。
    raw = [OCRResult(QRect(x, 20 + 30*r, 300, 23), text, .99)
           for r, row in enumerate(zip(*columns)) for x, text in zip((20, 470, 920), row)]
    with patch("table.analysis.SlanetPlus") as model:
        doc = prepare(image, raw)
        model.assert_not_called()
    editor = present(panel, doc, qapp)
    assert doc.preview is None and not editor.isReadOnly()
    assert panel._ocr_feedback.width() == panel._button_row.width()
    assert editor.toPlainText() == doc.capture_text() == "\n".join(" ".join(col) for col in columns)
    panel._choose_ocr_layout("lines")
    assert editor.toPlainText() == doc.capture_text() == "\n\n".join("\n".join(col) for col in columns)


@pytest.mark.parametrize("evidence", ["prose", "header", "number", "ruled"])
def test_long_columns_with_and_without_table_evidence(evidence):
    image = QImage(960, 210, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    rows = [["雨停后我们沿着河岸继续往前走", "花园里的树木已经长出了新叶", "远处的山坡渐渐被夕阳照亮"]
            for _ in range(4)]
    if evidence == "header":
        rows[0] = ["名称", "地址", "备注"]
    if evidence == "number":
        for i, row in enumerate(rows):
            row[0] = f"ID-{i:04}"
    raw = []
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                x, y = 15 + 310*c, 15 + 42*r
                if evidence == "ruled":
                    painter.drawRect(x, y, 310, 42)
                raw.append(OCRResult(QRect(x+10, y+10, 260, 22), text, .99))
    doc = prepare(image, raw)
    if evidence == "prose":
        assert doc.preview is None
        assert [item.text for item in doc.results] == [text for col in zip(*rows) for text in col]
    else:
        block, = doc.preview.reading_order()
        assert block.document.rows == tuple(map(tuple, rows))


@pytest.mark.parametrize("columns", [4, 9])
@pytest.mark.parametrize("ruled", [False, True])
def test_table_evidence(ruled, columns):
    with patch("table.analysis.SlanetPlus") as model:
        doc = prepare(*sheet(columns, ruled=ruled))
        model.assert_not_called()
    table, = [b for b in doc.preview.reading_order() if isinstance(b, TableBlock)]
    assert table.document.source == ("ruled" if ruled else "borderless")
    assert table.document.grid.column_count == columns
    assert table.document.rows[1][:3] == ("location", "12", "250 bps")
    assert doc.capture_text().startswith("Quarterly report\n\nItem\tAmount\tRate")
    assert doc.capture_text().endswith("\n\nClosing notes")


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_card(qapp, panel, tmp_path, mode):
    apply_theme(qapp, mode)
    panel.refresh_icons(mode)
    doc = prepare(*sheet())
    editor = present(panel, doc, qapp)
    card = panel._ocr_feedback
    assert editor.isReadOnly() and not doc.draft
    assert panel._button_row.width() < card.width() <= 1200 * .8
    assert QRect(0, 0, 1200, 820).contains(panel.geometry())
    assert T.OCR_FADE_MS == 250
    view = editor.viewport()
    anim = view.graphicsEffect().findChild(QVariantAnimation)
    anim.pause()
    assert anim.duration() == 250

    def frame(ms):
        anim.setCurrentTime(ms)
        bounds = QRect(view.mapTo(panel, QPoint()), view.size())
        shot = panel.grab(bounds).toImage()
        assert shot.save(str(tmp_path / f"{mode}-{ms}.png"))
        return np.frombuffer(shot.constBits(), np.uint8).reshape(shot.height(), -1).astype(int)

    blank, middle, final = frame(0), frame(39), frame(250)
    assert view.graphicsEffect() is None
    # 深色文字抗锯齿离屏合成有一级舍入差。上沿已清晰，中央半透，下方仍是空白。
    h = len(final)
    assert abs(middle - final)[:h//8].max() <= 1
    assert np.array_equal(middle[3*h//5:], blank[3*h//5:])
    band = slice(h//5, h//2)
    assert abs(middle - blank)[band].max() > 10 and abs(middle - final)[band].max() > 10
    assert panel.grab().save(str(tmp_path / f"capture-{mode}.png"))
    shot = editor.viewport().grab().toImage()
    line = QColor(T.THEMES[mode]["table_grid"])
    assert any(sum(shot.pixelColor(x, y) == line for x in range(shot.width())) > .8 * shot.width()
               for y in range(shot.height()))
    table, button, _ = editor._tables[0]
    assert editor._footer.total.text() == "求和 46"
    assert not editor.horizontalScrollBar().maximum()
    assert button.isVisible() and button.visibleRegion().boundingRect() == button.rect()
    with patch("annotate.ocr_card.show_toast"):
        QTest.mouseClick(button, Qt.LeftButton)
    data = qapp.clipboard().mimeData()
    rows = list(csv.reader(StringIO(data.text()), delimiter="\t"))
    assert rows[2][:3] == ["A&B", "34", "open"] and all(len(row) == 9 for row in rows)
    assert data.html().count("<td") == 27 and "A&amp;B" in data.html()
    assert panel.isVisible()
    editor.selectAll()
    editor.copy()
    assert qapp.clipboard().text() == doc.capture_text()
    editor.moveCursor(QTextCursor.Start)
    hover(panel, "location", "位置")
    hover(panel, "250 bps", "2.50%")
    cursor = table.cellAt(1, 1).firstCursorPosition()
    cursor.setPosition(table.cellAt(2, 1).lastCursorPosition().position(), QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert editor._footer.total.text() == "求和 46"
    assert editor._footer.total.isVisible()
    panel.resize_ocr(QPoint(-180, 0), (1, 0), panel.geometry(), card.size())
    flush(qapp)
    assert card.width() < 900 and not doc.draft
    panel._choose_ocr_layout("lines")
    assert not editor.isReadOnly() and not editor._tables
    panel._choose_ocr_layout("paragraph")
    assert editor.isReadOnly() and len(editor._tables) == 1
    panel.set_ocr_document(None, False)
    assert not editor._tables and not editor.viewportMargins().right()


def test_very_wide_table(qapp, panel):
    editor = present(panel, prepare(*sheet(18)), qapp)
    bar = editor.horizontalScrollBar()
    assert bar.maximum() > 0 and editor._tables[0][1].isVisible()
    bar.setValue(bar.maximum())
    assert editor._tables[0][1].isVisible()
    assert editor.status.geometry().bottom() < bar.mapTo(editor, QPoint()).y()


def test_failed_layout_keeps_ocr(qapp):
    image, raw = sheet(3)
    worker = controller._Worker()
    failed = Mock(side_effect=ValueError("合成异常"))
    request = controller._Request(image, Event(), failed)
    delivered = []
    worker.finished.connect(lambda req, results, error: delivered.append((req.capture, results, error)))
    with patch.object(OCREngine, "recognize_image", return_value=raw):
        worker.recognize(request)
    assert delivered == [(None, raw, "")]


def test_capture_worker_and_copy(qapp, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    settings.setValue("ocr/layout", "single")
    settings.setValue("ocr/direct_copy", True)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    service = controller._Service(qapp)
    monkeypatch.setattr(controller, "_get_service", lambda: service)
    image, raw = sheet(4)
    ocr = Mock(return_value=raw)
    monkeypatch.setattr(OCREngine, "recognize_image", ocr)
    threads = []

    def analyze(*args):
        threads.append(get_ident())
        return capture_layout(*args)

    monkeypatch.setattr("table.capture_layout", analyze)
    window = AnnotationWindow(QPixmap.fromImage(image), QPoint(20, 20))
    window.show()
    try:
        window.trigger_action("ocr")
        deadline = monotonic() + 5
        while window._ocr.running and monotonic() < deadline:
            qapp.processEvents()
            sleep(.005)
        assert threads and threads[0] != get_ident()
        ocr.assert_called_once()
        assert window._ocr.state is OCRState.COMPLETED
        doc = window._toolbar.ocr_document
        assert doc.preview and doc.draft is None
        assert qapp.clipboard().text() == doc.capture_text()
        qapp.clipboard().clear()
        with patch("annotate.window.show_toast"):
            window._toolbar._copy_full.click()
        assert qapp.clipboard().text() == doc.capture_text()
        assert not window.isVisible()
    finally:
        service.shutdown()
        window.close()
        flush(qapp)
