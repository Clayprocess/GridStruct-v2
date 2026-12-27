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
from table import ColumnGroup, TableBlock, capture_layout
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
def panel(qapp, light_theme, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: True)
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


def test_columns_can_switch_to_editable_text(qapp, panel):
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
    assert editor.isReadOnly() and doc.preview and not doc.capture.tables
    assert panel._button_row.width() < panel._ocr_feedback.width() <= 1200 * .8
    assert panel._ocr_layout.current_value == "document"
    assert doc.text().split() == "Company Branch location District Address No. A Left 12 34 Right End".split()
    hover(panel, "location", "位置")
    editor.setTextCursor(editor.document().find("12 34"))
    assert editor._footer.total.text() == "求和 46"
    panel._choose_ocr_layout("paragraph")
    assert not editor.isReadOnly() and editor.toPlainText() == doc.text()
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
    group, = doc.preview.blocks
    assert isinstance(group, ColumnGroup) and len(group.columns) == 3
    assert editor.isReadOnly() and not doc.capture.tables
    assert panel._ocr_feedback.width() > panel._button_row.width()
    panel._choose_ocr_layout("paragraph")
    assert not editor.isReadOnly()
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
        assert isinstance(doc.preview.blocks[0], ColumnGroup) and not doc.capture.tables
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
    panel._choose_ocr_layout("document")
    assert editor.isReadOnly() and len(editor._tables) == 1
    panel.set_ocr_document(None, False)
    assert not editor._tables and not editor.viewportMargins().right()


def test_resize_then_close_keeps_shared_screen(qapp):
    from capture import ScreenManager
    from shiboken6 import isValid

    screens = ScreenManager.instance().screens
    bar = FloatPanel()
    bar.show()
    try:
        present(bar, prepare(*sheet(3)), qapp)
        bar.resize_ocr(QPoint(-30, 0), (1, 0), bar.geometry(), bar._ocr_feedback.size())
    finally:
        bar.close()
        bar.deleteLater()
        flush(qapp)
    assert screens and all(isValid(screen) for screen in screens)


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


@pytest.mark.parametrize("mixed", [False, True])
def test_protected_capture_copy_paths(qapp, tmp_path, monkeypatch, mixed):
    from dataclasses import replace

    image, raw = sheet(3)
    raw[4] = replace(raw[4], text="86031110000235050")
    raw[6] = replace(raw[6], text="00123")
    raw[7] = replace(raw[7], text="=1+2")
    if not mixed:
        raw = raw[1:-1]
    settings = QSettings(str(tmp_path / "copy.ini"), QSettings.IniFormat)
    settings.setValue("ocr/direct_copy", True)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr(controller, "_get_service", Mock())

    def check():
        data = qapp.clipboard().mimeData()
        assert data.hasHtml() and r"mso-number-format:'\@'" in data.html()
        assert "86031110000235050\t12\t00123" in data.text() and "'=1+2\t34" in data.text()
        assert "86031110000235050" in data.html() and "00123" in data.html()
        assert ("Quarterly report" in data.text()) == mixed
        assert ("Closing notes" in data.html()) == mixed
        qapp.clipboard().clear()

    window = AnnotationWindow(QPixmap.fromImage(image), QPoint())
    window.show()
    try:
        window.trigger_action("ocr")
        request = window._ocr._request
        request.capture = request.prepare(request.image, raw, request.cancelled)
        window._ocr._finished(request, raw, "")
        check()
        editor = window._toolbar.ocr_editor
        assert "'=1+2" not in editor.document_model.capture_text()
        editor.selectAll()
        editor.copy()
        check()
        with patch("annotate.window.show_toast"):
            window._toolbar._copy_full.click()
        check()
        assert not window.isVisible()
    finally:
        window.close()
        flush(qapp)


def test_table_summary_excludes_identifiers_and_separates_tables(qapp, panel):
    from dataclasses import replace

    image, raw = sheet(2)
    rows = [replace(item, text=text) for item, text in zip(
        raw[1:-1], ("编号", "金额", "101", "10", "102", "20"))]
    doc = prepare(image, rows)
    editor = present(panel, doc, qapp)
    assert editor._numbers().total == "30"
    editor.selectAll()
    assert editor._numbers().total == "30"
    table = editor._tables[0][0]
    cursor = table.cellAt(1, 0).firstCursorPosition()
    cursor.setPosition(table.cellAt(2, 1).lastCursorPosition().position(), QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert editor._numbers().total == "30"
    page = replace(doc.preview, blocks=doc.preview.blocks * 2)
    editor = present(panel, OCRDocument(rows, image, capture=replace(doc.capture, page=page)), qapp)
    assert len(editor._tables) == 2 and editor._numbers() is None


@pytest.mark.parametrize("total", ["10", "13"])
def test_mismatch_is_visible_only_for_incorrect_total(qapp, panel, total):
    from dataclasses import replace

    image, raw = sheet(2)
    rows = [replace(item, text=text) for item, text in zip(
        raw[1:-1], ("项目", "金额", "明细", "10", "合计", total))]
    present(panel, prepare(image, rows), qapp)
    label = panel._ocr_pending
    assert not panel._ocr_buttons["ocr_next"].isVisible()
    if total == "10":
        assert not label.isVisible() and "合计不符" not in label.text()
    else:
        assert label.isVisible() and label.text() == "合计不符 1（仅核本图）"
        assert "差额 +3" in label.toolTip()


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


def paired_list():
    image = QImage(620, 120, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = [OCRResult(QRect(x, 10 + 40*r, 210, 18), value, .99)
               for r, row in enumerate((("Blue tiles", "47"), ("Green tiles", "58")))
               for x, value in zip((20, 360), row)]
    return image, records


def test_paired_list(qapp, panel):
    doc = prepare(*paired_list())
    editor = present(panel, doc, qapp)
    assert editor.isReadOnly() and not doc.capture.tables
    assert panel._button_row.width() < panel._ocr_feedback.width() <= 1200 * .8
    left, right = (editor.cursorRect(editor.document().find(text)) for text in ("Blue tiles", "47"))
    assert left.y() == right.y() and right.x() > editor.viewport().width() // 2
    assert editor._footer.total.text() == "求和 105"
    editor.selectAll()
    editor.copy()
    assert qapp.clipboard().text() == doc.capture_text()
    assert not qapp.clipboard().mimeData().hasHtml()
    panel._choose_ocr_layout("paragraph")
    assert not editor.isReadOnly() and editor.isUndoRedoEnabled()
    editor.insertPlainText("Added")
    with patch("ocr.editor.ask_confirmation", return_value=False):
        panel._choose_ocr_layout("document")
    assert doc.draft and "Added" in doc.draft and not editor.isReadOnly()


@pytest.mark.parametrize(("source", "translated", "value"), [
    ("Blue tiles", "蓝色砖", "ID-735"),
    ("Summary", "摘要", "2031年3月15日"),
    ("Minimum Units in year 3 (2032) Points", "第 3 年 (2032) 最低积分", "4705"),
    ("In 2027, revenue grew by 15%.", "2027 年收入增长了 15%。", "28.5/20"),
    ("Annual report", "年度报告", "-1,234.56"),
    ("Overview", "概览", "2026-09-30"),
    ("Fiscal period", "财务期间", "2025.01-2025.12"),
    ("Invoice number", "发票号码", "INV-2026-01"),
    ("Currency", "币种", "CNY"),
    ("Year 2", "第 2 年", "USD 1,234.56"),
    ("SUMMARY", "摘要", "2031年3月至2031年6月"),
    ("Total cost", "总成本", "AB-CD"),
    ("3-year", "3 年期", "id-735"),
    ("Revenue-2027", "收入-2027", "CNY 235.00"),
])
def test_column_values_survive_translation(qapp, panel, source, translated, value):
    from dataclasses import replace
    from table import CaptureReference
    from tools.check_recognition_workbench import wait

    image, records = paired_list()
    doc = prepare(image, [replace(records[0], text=source), replace(records[1], text=value)])
    assert isinstance(doc.preview.blocks[0], ColumnGroup) and not doc.capture.tables
    present(panel, doc, qapp)
    with patch("translation.is_installed", return_value=True), \
            patch("translation.TranslationClient.translate", return_value=translated) as model:
        panel.show_translation("")
        ref = panel.findChild(CaptureReference)
        for direction in (None, ("en", "zh")):
            ref.direction.set_current_value(direction)
            wait(qapp, ref.copy.isEnabled, "分栏翻译未完成")
            assert [call.args[0] for call in model.call_args_list] == [source]
            assert ref.output.views[0].toPlainText() == translated
            assert ref.output.views[1].toPlainText() == value
            ref.copy.click()
            data = qapp.clipboard().mimeData()
            assert data.text() == f"{translated}\n\n{value}"
            assert f"<p>{translated}</p>" in data.html() and f"<p>{value}</p>" in data.html()


def mixed_page():
    from dataclasses import replace
    image, raw = sheet(4)
    raw[:1] = [OCRResult(QRect(x, 5, 190, 20), text, .99)
               for x, text in ((20, "Blue tiles"), (300, "Green tiles"))]
    values = ["Item name", "Unit count", "Due date", "Cost",
              "Wood blocks", "12", "2031-03-15", "$23.80",
              "Paper bags", "34", "ID-735", "$16.00"]
    raw[2:-1] = [replace(item, text=text) for item, text in zip(raw[2:-1], values)]
    return prepare(image, raw)


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_document_translation(qapp, panel, tmp_path, mode):
    from PySide6.QtWidgets import QTableWidget
    from table import CaptureReference

    apply_theme(qapp, mode)
    panel.refresh_icons(mode)
    doc = mixed_page()
    editor = present(panel, doc, qapp)
    assert isinstance(doc.preview.blocks[0], ColumnGroup)
    assert editor.isReadOnly()
    translations = {"Blue tiles": "蓝色砖", "Green tiles": "绿色砖", "Item name": "名称",
                    "Unit count": "数量", "Due date": "到期日", "Cost": "成本",
                    "Wood blocks": "木块", "Paper bags": "纸袋", "Closing notes": "附注"}

    def translate(text, *args, on_delta, **kwargs):
        value = translations[text]
        on_delta(value[:1])
        on_delta(value[1:])
        return value

    panel.actionTriggered.connect(lambda key: panel.show_translation("") if key == "ocr_translate" else None)
    with patch("translation.is_installed", return_value=True), \
            patch("translation.TranslationClient.translate", side_effect=translate) as model:
        QTest.mouseClick(panel._translate, Qt.LeftButton)
        ref = panel.findChild(CaptureReference)
        anim = ref.output.viewport().graphicsEffect().findChild(QVariantAnimation)
        assert anim.duration() == 250
        deadline = monotonic() + 8
        while ref.task and monotonic() < deadline:
            QTest.qWait(15)
        assert ref.copy.isEnabled() and ref.copy_table.isVisible()
        assert [call.args[0] for call in model.call_args_list] == list(translations)
    left, right, grid, notes = ref.output.views
    assert left.toPlainText() == "蓝色砖" and right.toPlainText() == "绿色砖"
    assert left.x() < right.x() and left.y() == right.y()
    assert isinstance(grid, QTableWidget) and grid.item(1, 0).text() == "木块"
    assert grid.item(0, 3).text() == "成本"
    assert grid.item(1, 2).text() == "2031-03-15" and notes.toPlainText() == "附注"
    assert ref.output.viewport().graphicsEffect() is None
    assert QRect(0, 0, 1200, 820).contains(panel.geometry())
    assert panel.grab().save(str(tmp_path / f"formatted-{mode}.png"))
    ref.copy_table.click()
    data = qapp.clipboard().mimeData()
    assert data.html().count("<td") == 12 and "<td>纸袋</td>" in data.html()
    assert data.text().splitlines()[1] == "木块\t12\t2031-03-15\t$23.80"
    ref.copy.click()
    assert qapp.clipboard().mimeData().html().count("<table>") == 2
    assert qapp.clipboard().text().startswith("蓝色砖\n\n绿色砖\n\n名称\t数量")
    panel._choose_ocr_layout("single")
    assert not ref.isVisible() and not editor.isReadOnly()


def test_layout_switch_cancels_translation(qapp, panel):
    from table import CaptureReference
    present(panel, mixed_page(), qapp)
    with patch("translation.is_installed", return_value=True), patch("ui.translation_preview._Session.submit"):
        panel.show_translation("")
        ref = panel.findChild(CaptureReference)
        task = ref.task
        panel._choose_ocr_layout("lines")
        assert task.cancel.is_set() and not ref.isVisible()


def test_side_by_side_tables(qapp, panel):
    image = QImage(1200, 220, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = []
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for offset in (10, 650):
            for r in range(3):
                for c in range(3):
                    x, y = offset + c * 140, 20 + r * 50
                    painter.drawRect(x, y, 140, 50)
                    records.append(OCRResult(QRect(x+4, y+10, 118, 20), f"R{r} C{c}", .99))
    editor = present(panel, prepare(image, records), qapp)
    (left, first, _), (right, second, _) = editor._tables
    bounds = editor.document().documentLayout().frameBoundingRect
    assert bounds(left).right() < bounds(right).left() and bounds(left).top() == bounds(right).top()
    assert first.isVisible() and second.isVisible() and not first.geometry().intersects(second.geometry())


def test_missing_translation_package(qapp, panel):
    from table import CaptureReference

    present(panel, mixed_page(), qapp)
    with patch("translation.is_installed", return_value=False):
        panel.show_translation("")
        ref = panel.findChild(CaptureReference)
        assert ref.settings.isVisible() and ref.task is None
        assert not ref.copy.isEnabled() and not ref.copy_table.isVisible()
        assert not ref.output.views[0].toPlainText()
        assert not ref.output.views[2].item(1, 0).text()
