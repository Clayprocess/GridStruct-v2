"""聚光灯、放大镜和本地 OCR 遮罩的像素与历史回归。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame, QToolButton

from annotate import AnnotationCanvas, FloatPanel
from annotate.items import MosaicMarkItem
from annotate.options import ToolOptions
from annotate.privacy import RedactionItem, apply_redactions, matching_boxes, sensitive
from annotate.toolbar import TOOL_GROUPS
from ocr import OCRResult
from styles import apply_theme, tokens as T
from tools.check_ui_kit import check
from ui import tinted_icon


@pytest.mark.parametrize("text", [
    "卡号 ６２２２ ００００ １２３４ ５６７８", "账户 1234567890", "138-0013-8000",
    "客户+test＠example.org", "金额：123", "￥1,234.56", "USD 30", "1.50元", "12.00",
])
def test_sensitive(text):
    assert sensitive(text)


@pytest.mark.parametrize("text", ["订单 12345", "Aster", "退款申请", "v1.02.3", "demo@localhost"])
def test_ordinary(text):
    assert not sensitive(text)


def test_matching_boxes():
    rows = [
        OCRResult(QRect(10, 10, 90, 20), "Ａ BC", 1),
        OCRResult(QRect(10, 40, 90, 20), "aBc", 1),
        OCRResult(QRect(10, 70, 90, 20), "ABC123", 1),
        OCRResult(QRect(10, 100, 90, 20), "13800138000", 1),
    ]
    assert matching_boxes(rows, None, 1) == [rows[-1].box]
    assert matching_boxes(rows, QRectF(15, 15, 52, 26), 1) == [rows[0].box, rows[1].box]
    assert not matching_boxes(rows, QRectF(110, 20, 30, 40), 1)
    assert not matching_boxes([], QRectF(1, 1, 50, 50), 1)
    rows.append(OCRResult(QRect(0, 130, 100, 20), "客户ABC", 1,
                          chars=(("客", 0, 30), ("户", 30, 60), ("ABC", 60, 150))))
    assert matching_boxes(rows, QRectF(40, 130, 55, 20), 1.5) == [
        rows[0].box, rows[1].box, QRect(40, 130, 60, 20)
    ]


@pytest.mark.parametrize("key,label,value,longer", [
    ("13800138000", "Phone ", "138 0013 8000", "138001380001"),
    ("demo@example.org", "Contact  ", "Demo@Example.org", "xdemo@example.org"),
    ("Aster", "Customer\t", "ＡＳＴＥＲ", "Asters"),
])
@pytest.mark.parametrize("dpr", [1, 1.5])
def test_labeled_matches_keep_word_boundaries_and_glyph_ranges(key, label, value, longer, dpr):
    text = label + value + "   paid"
    chars = tuple((ch, x * 10 * dpr, (x + 1) * 10 * dpr)
                  for x, ch in enumerate(text) if not ch.isspace())
    rows = [
        OCRResult(QRect(0, 10, 180, 20), key, 1),
        OCRResult(QRect(0, 40, len(text) * 10, 20), text, 1, chars=chars),
        OCRResult(QRect(0, 70, 300, 20), longer, 1),
        OCRResult(QRect(0, 100, 300, 20), "  " + label + key + "  ", 1),
    ]
    target = QRect(len(label) * 10, 40, len(value) * 10, 20)
    # 没有逐字位置时宁可保留整框，不能估算英文标签宽度而漏掉首字。
    for seed in (rows[0].box, target):
        first, labeled, last = matching_boxes(rows, QRectF(seed), dpr)
        assert first == rows[0].box and last == rows[3].box
        assert labeled.contains(target)
        assert labeled.left() >= len(label.rstrip()) * 10
        assert labeled.right() < text.index("paid") * 10


def test_multiple_matches_in_one_row():
    text = "Phone 13800138000 / 13800138000"
    chars = tuple((ch, x * 10, (x + 1) * 10) for x, ch in enumerate(text) if not ch.isspace())
    row = OCRResult(QRect(0, 0, 310, 20), text, 1, chars=chars)
    first, second = matching_boxes([row], QRectF(60, 0, 110, 20), 1)
    assert first.contains(QRect(60, 0, 110, 20)) and first.right() < 180
    assert second.contains(QRect(200, 0, 110, 20)) and second.left() >= 190


@pytest.mark.parametrize("parts", [("8603111000023505", "0"), ("1234.", "56")])
@pytest.mark.parametrize("tool", ["smart", "same"])
def test_wrapped_cell_masks_all_sources(qapp, tmp_path, parts, tool):
    from threading import Event
    from PySide6.QtCore import QPoint
    from annotate import AnnotationWindow
    from tools.check_pin_cells import sheet

    image, rows = sheet()
    top = OCRResult(QRect(30, 84, 94, 17), parts[0], 1)
    tail = OCRResult(QRect(30, 106, 18, 17), parts[1], 1)
    full = OCRResult(rows[6].box, "".join(parts), 1)
    rows[4] = OCRResult(rows[4].box, "1200", 1)
    rows[6] = full
    rows[3:4] = [tail, top]
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service"):
        window = AnnotationWindow(QPixmap.fromImage(image), QPoint())
        try:
            window.select_tool(tool)
            if tool == "same":
                window._canvas.matchRequested.emit(QRectF(top.box.united(tail.box)))
            request = window._privacy._request
            request.capture = request.prepare(image, rows, Event())
            assert request.capture.tables[0].document.rows[1][0] == full.text
            window._privacy._finished(request, rows, "")
            masks = window._canvas.redactions()
            for item in (top, tail, full):
                assert any(mask.boundingRect().contains(QRectF(item.box)) for mask in masks)
            assert len(masks) == 3
            window._canvas.undo()
            assert not window._canvas.redactions()
        finally:
            window.close()


@pytest.mark.parametrize("dpr", [1, 1.5])
@pytest.mark.parametrize("selection", [None, QRectF(140, 44, 112, 40), QRectF(150, 112, 100, 18)])
def test_shared_ocr_box_masks_only_wrapped_account(qapp, tmp_path, dpr, selection):
    from types import SimpleNamespace
    from PySide6.QtCore import QPoint
    from annotate import AnnotationWindow
    from table import TableBlock
    from table.analysis import _inside, tokens_from_results
    from table.model import GridSpec, Rect
    from table.review import TableReview

    image = QPixmap(round(320 * dpr), round(160 * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(T.PAPER_BACKGROUND)
    number = "8603111000023505"
    chars = (("1", 108, 120), ("2", 120, 139)) + tuple(
        (ch, 138 + i * 7, 145 + i * 7) for i, ch in enumerate(number))
    rows = [
        OCRResult(QRect(108, 44, 142, 16), "12 " + number, 1,
                  chars=tuple((ch, left * dpr, right * dpr) for ch, left, right in chars)),
        OCRResult(QRect(110, 66, 28, 16), "34", 1),
        OCRResult(QRect(140, 66, 12, 16), "0", 1),
        OCRResult(QRect(150, 112, 100, 18), number + "0", 1),
    ]
    # 固定分格，第一行的首个账号字框压到列线左侧，第二行尾数紧贴列线。
    rect = Rect(*(round(x * dpr) for x in (20, 30, 260, 90)))
    grid = GridSpec((0, rect.height), (0, rect.width // 2, rect.width))
    tokens = _inside(tokens_from_results(rows, image), QRect(rect.left, rect.top, rect.width, rect.height))
    review = TableReview(tokens, grid, (rect.left, rect.top))
    assert review.document.rows[0] == ("1234", number + "0")
    block = TableBlock(rect, review.region_id, review.sources, review.document)
    capture = SimpleNamespace(ordered=rows, page=None, tables=(block,))
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service"):
        window = AnnotationWindow(image, QPoint())
        try:
            window.select_tool("smart" if selection is None else "same")
            if selection is not None:
                window._canvas.matchRequested.emit(selection)
            request = window._privacy._request
            request.capture = capture
            window._privacy._finished(request, rows, "")
            masks = [item.boundingRect() for item in window._canvas.redactions()]
            assert len(masks) == 3 and all(mask.left() >= 140 for mask in masks)
            for box in (QRectF(140, 44, 110, 16), QRectF(rows[2].box), QRectF(rows[3].box)):
                assert any(mask.contains(box) for mask in masks)
        finally:
            window.close()


@pytest.mark.parametrize("selection", [None, QRectF(45, 90, 102, 18), QRectF(45, 130, 102, 18)])
@pytest.mark.parametrize("prefix", ["", "12 "])
def test_continuous_account_crosses_shifted_column(selection, prefix):
    from PySide6.QtGui import QImage
    from table import TableBlock
    from table.analysis import tokens_from_results
    from table.model import GridSpec, Rect
    from table.review import TableReview

    account = "86031110000235050"
    chars = ()
    if prefix:
        chars = (("1", 8, 14), ("2", 14, 20)) + tuple(
            (ch, 45 + 6 * i, 51 + 6 * i) for i, ch in enumerate(account))
    box = QRect(8, 90, 139, 18) if prefix else QRect(45, 90, 102, 18)
    row = OCRResult(box, prefix + account, 1, chars=chars)
    other = OCRResult(QRect(45, 130, 102, 18), account, 1)
    tokens = tokens_from_results([row], QImage(220, 150, QImage.Format_RGB32))
    grid = GridSpec((0, 120), (0, 30, 140, 220))
    review = TableReview(tokens, grid)
    assert review.document.rows[0] == (prefix.strip(), account[:-1], "0")
    block = TableBlock(Rect(0, 0, 220, 120), review.region_id, review.sources, review.document)
    masks = matching_boxes([row, other], selection, 1, (block,), margin=2)
    assert len(masks) == 2 and all(mask.left() >= 30 for mask in masks)
    for y in (90, 130):
        assert any(QRectF(mask).contains(QRectF(43, y - 2, 106, 22)) for mask in masks)


def test_continuous_account_with_partial_glyphs_keeps_both_neighbors():
    from PySide6.QtGui import QImage
    from table import TableBlock
    from table.analysis import tokens_from_results
    from table.model import GridSpec, Rect
    from table.review import TableReview

    row = OCRResult(QRect(27, 90, 137, 18), "12 86031110000235050 34", 1, chars=(("1", 27, 34),))
    tokens = tokens_from_results([row], QImage(220, 150, QImage.Format_RGB32))
    review = TableReview(tokens, GridSpec((0, 120), (0, 42, 140, 151, 220)))
    assert review.document.rows[0] == ("12", "8603111000023505", "0", "34")
    block = TableBlock(Rect(0, 0, 220, 120), review.region_id, review.sources, review.document)
    mask, = matching_boxes([row], None, 1, (block,), margin=2)
    assert 42 <= mask.left() < 44 and 147 < mask.right() <= 151


def test_shared_box_keeps_account_outside_table():
    from table import TableBlock
    from table.analysis import _inside, tokens_from_results
    from table.model import GridSpec, Rect
    from table.review import TableReview
    from PySide6.QtGui import QImage

    text = "86031110000235050 12"
    chars = tuple((ch, i * 10, i * 10 + 10) for i, ch in enumerate(text) if not ch.isspace())
    row = OCRResult(QRect(0, 10, 200, 20), text, 1, chars=chars)
    tokens = tokens_from_results([row], QImage(300, 40, QImage.Format_RGB32))
    review = TableReview(_inside(tokens, QRect(180, 0, 120, 40)), GridSpec((0, 40), (0, 60, 120)))
    block = TableBlock(Rect(180, 0, 300, 40), review.region_id, review.sources, review.document)
    assert review.document.rows[0] == ("12", "")
    for selection in (None, QRectF(0, 10, 170, 20)):
        assert matching_boxes([row], selection, 1, (block,)) == [QRectF(0, 10, 170, 20)]


@pytest.fixture(params=[1, 1.5])
def canvas(qapp, tmp_path, request):
    scale = request.param
    source = QPixmap(round(360 * scale), round(180 * scale))
    source.setDevicePixelRatio(scale)
    source.fill(T.LIGHT["card"])
    with QPainter(source) as painter:
        painter.fillRect(40, 40, 20, 20, QColor(T.ANNOTATION_COLORS[4]))
    with patch("settings.storage.data_directory", return_value=tmp_path):
        view = AnnotationCanvas(source)
        view.resize(360, 180)
        view.show()
        qapp.processEvents()
        yield view
        view.close()
        view.deleteLater()


def draw(canvas, tool, start=(30, 30), end=(70, 70)):
    canvas.set_tool_by_id(tool)
    canvas._tool.on_press(canvas.scene(), QPointF(*start), canvas._undo)
    canvas._tool.on_move(QPointF(*end))
    canvas._tool.on_release(QPointF(*end), canvas._undo)
    return canvas._selected_marks()[0]


def pixel(image, x, y):
    return image.pixelColor((QPointF(x, y) * image.devicePixelRatio()).toPoint())


def test_mosaic_mode(canvas):
    panel = ToolOptions(canvas)
    canvas.set_tool_by_id("mosaic")
    buttons = {b.toolTip(): b for b in panel.findChildren(QToolButton, "Segment")}
    assert list(panel._mode_buttons) == ["blur", "pixel", "solid"]
    assert all(not b.text() for b in panel._mode_buttons.values())
    assert buttons["模糊"].isChecked()
    marks = []
    for mode, x, tip in (("blur", 50, "模糊"), ("pixel", 150, "像素马赛克"), ("solid", 250, "纯色遮盖（不可还原）")):
        if mode != "blur":
            buttons[tip].click()
            assert buttons[tip].isChecked()
            assert all(not buttons[other].isChecked() for other in ("模糊", "像素马赛克", "纯色遮盖（不可还原）") if other != tip)
        pos = QPointF(x, 50)
        canvas._tool.on_press(canvas.scene(), pos, canvas._undo)
        canvas._tool.on_release(pos, canvas._undo)
        mark = next(item for item in canvas.scene().items(pos) if isinstance(item, MosaicMarkItem))
        assert mark.style.mosaic_mode == mode
        marks.append((mark, mode))
        apply_redactions(canvas, [QRect(x, 90, 20, 20)])
        mask = next(item for item in canvas.scene().items(QPointF(x, 100)) if isinstance(item, RedactionItem))
        assert mask.style.mosaic_mode == mode
        marks.append((mask, mode))
    # 切换模式不影响已画好的旧块，只影响新画和新触发。
    buttons["模糊"].click()
    assert all(item.style.mosaic_mode == expected for item, expected in marks)
    panel.deleteLater()


def test_spotlight(canvas):
    before = canvas.render_to_pixmap().toImage()
    draw(canvas, "spotlight")
    after = canvas.render_to_pixmap().toImage()
    assert pixel(after, 50, 50) == pixel(before, 50, 50)
    assert pixel(after, 10, 10).lightness() < pixel(before, 10, 10).lightness()
    draw(canvas, "spotlight", (90, 90), (135, 135))
    both = canvas.render_to_pixmap().toImage()
    assert pixel(both, 50, 50) == pixel(before, 50, 50)
    assert pixel(both, 110, 110) == pixel(before, 110, 110)
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == after
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == before
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == after


@pytest.mark.parametrize("mask_first", [False, True])
def test_magnifier_respects_privacy(canvas, mask_first):
    boxes = [QRect(40, 40, 20, 20)]
    if mask_first:
        apply_redactions(canvas, boxes)
    lens = draw(canvas, "magnifier").lens()
    x, y = lens.center().toTuple()
    if not mask_first:
        enlarged = canvas.render_to_pixmap().toImage()
        assert pixel(enlarged, x + 16, y) == QColor(T.ANNOTATION_COLORS[4])
        assert pixel(enlarged, 50, 50) == QColor(T.ANNOTATION_COLORS[4])
        apply_redactions(canvas, boxes)
    output = canvas.render_to_pixmap().toImage()
    for point in ((x + 16, y), (58, 50)):
        assert pixel(output, *point) not in (QColor(T.ANNOTATION_COLORS[4]), QColor(T.LIGHT["card"]))
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() != output
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == output


def test_batch_undo_and_cancel_one(canvas):
    canvas.set_tool_by_id("smart")
    boxes = [QRect(40, 40, 20, 20), QRect(150, 30, 96, 28)]
    before = canvas.render_to_pixmap().toImage()
    assert apply_redactions(canvas, boxes * 2) == 2
    assert apply_redactions(canvas, boxes) == 0 and canvas._undo.count() == 1
    masked = canvas.render_to_pixmap().toImage()
    QTest.mouseClick(canvas.viewport(), Qt.LeftButton, pos=canvas.mapFromScene(QPointF(50, 50)))
    single = canvas.render_to_pixmap().toImage()
    assert sum(isinstance(item, RedactionItem) for item in canvas.scene().items()) == 1
    assert pixel(single, 50, 50) == pixel(before, 50, 50)
    assert pixel(single, 175, 45) == pixel(masked, 175, 45)
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == masked
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == before
    canvas.redo()
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == single


def test_annotation_ui_gate():
    assert not [issue for issue in check() if issue.startswith(("annotate/", "styles/"))]
    assert [group for group, _ in TOOL_GROUPS] == [
        "geo", "pen", "lines", "mosaic", "text", "serial", "eraser"
    ]


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_toolbar(qapp, tmp_path, mode):
    with patch("settings.storage.data_directory", return_value=tmp_path):
        apply_theme(qapp, mode)
        panel = FloatPanel(mode)
        panel.ensurePolished()
        panel._fit_rows(QRect(0, 0, 1920, 1080))
        row = panel._button_row
        assert T.OCR_CARD_WIDTH <= row.width() <= 622 and row.height() == 44
        assert len(panel._carets) == 4
        assert "下拉含智能脱敏、同类打码" in panel._buttons["mosaic"].toolTip()
        assert "含聚光灯、局部放大镜" in panel._buttons["geo"].toolTip()
        for caret, (name, tools) in zip(panel._carets, TOOL_GROUPS):
            assert caret.iconSize().width() == 12 and not caret.icon().isNull()
            assert panel._buttons[name].geometry().right() < caret.x()
            assert [a.text().split("\t")[0] for a in caret.menu().actions()] == [t[1] for t in tools]
        assert any(panel._carets[-1].geometry().right() < sep.x() < panel._buttons["text"].x()
                   for sep in row.findChildren(QFrame, "FloatPanelSeparator"))
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("index, tool, icon", [
    (0, "mosaic", "checkerboard"), (1, "smart", "eye-off"), (2, "same", "select-all"),
])
def test_mosaic_dropdown_memory(qapp, tmp_path, index, tool, icon):
    from settings import get_settings

    source = QPixmap(200, 100)
    source.fill(T.LIGHT["card"])

    def session():
        canvas = AnnotationCanvas(source)
        panel = FloatPanel("light")
        panel.toolSelected.connect(canvas.set_tool_by_id)
        canvas.toolChanged.connect(panel.mark_tool)
        return canvas, panel

    with patch("settings.storage.data_directory", return_value=tmp_path):
        canvas, panel = session()
        panel._buttons["mosaic"].click()
        assert canvas.tool_id == "mosaic" and canvas.style.mosaic_mode == "blur"
        canvas.update_style("mosaic_mode", "pixel")
        canvas.update_style("mosaic_shape", "rect")
        menu = panel._carets[3].menu()
        menu.actions()[1].trigger()
        assert canvas.tool_id == get_settings().value("annotation/mosaic_tool") == "smart"
        if tool != "smart":
            menu.actions()[index].trigger()
        assert canvas.tool_id == get_settings().value("annotation/mosaic_tool") == tool
        button = panel._buttons["mosaic"]
        for other in ("rect", "arrow", "text"):
            panel.set_tool(other)
            assert panel.selected_tool() == other and button.property("tool_id") == tool
            assert panel._icon_names["mosaic"] == icon
            button.click()
            assert panel.selected_tool() == canvas.tool_id == tool
        panel.deleteLater()
        canvas.deleteLater()
        qapp.processEvents()

    # 换路径重读磁盘内容，避免模拟重启时命中 QSettings 的进程内缓存。
    restart = tmp_path / "restart"
    restart.mkdir()
    (restart / "settings.ini").write_bytes((tmp_path / "settings.ini").read_bytes())
    for folder in (tmp_path, restart):
        with patch("settings.storage.data_directory", return_value=folder):
            canvas, panel = session()
            button = panel._buttons["mosaic"]
            expected = tinted_icon(icon, T.GEMINI["light"]["text"])
            assert button.icon().pixmap(button.iconSize()).toImage() == expected.pixmap(button.iconSize()).toImage()
            menu = panel._carets[3].menu()
            menu.aboutToShow.emit()
            assert [a for a in menu.actions() if a.isChecked()] == [menu.actions()[index]]
            assert panel.selected_tool() is None
            button.click()
            assert panel.selected_tool() == canvas.tool_id == tool
            menu.actions()[0].trigger()
            pos = QPointF(50, 50)
            canvas._tool.on_press(canvas.scene(), pos, canvas._undo)
            canvas._tool.on_release(pos, canvas._undo)
            mark = next(item for item in canvas.scene().items(pos) if isinstance(item, MosaicMarkItem))
            assert (mark.style.mosaic_mode, mark.style.mosaic_shape) == ("pixel", "rect")
            panel.deleteLater()
            canvas.deleteLater()


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_smart_primary_feedback(qapp, tmp_path, mode):
    from PySide6.QtCore import QPoint
    from annotate import AnnotationWindow
    from settings import get_settings

    source = QPixmap(480, 300)
    source.fill(T.PAPER_BACKGROUND)
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service") as service:
        service.return_value.active = None
        window = AnnotationWindow(source, QPoint(), mode)
        bar = window._toolbar
        button = bar._buttons["mosaic"]
        try:
            bar._carets[3].menu().actions()[1].trigger()
            request = window._privacy._request
            assert window._privacy.running and button.isChecked() and bar.selected_tool() == "smart"
            assert "识别中" in button.accessibleName() and bar._smart_progress.isVisible()
            button.click()
            assert window._privacy._request is request and not request.cancelled.is_set()
            assert bar._smart_progress.isVisible()
            window.trigger_action("undo")
            assert not bar._smart_progress.isVisible() and "识别中" not in button.accessibleName()
            assert get_settings().value("annotation/mosaic_tool") == "smart"
            button.click()
            assert window._privacy.running
            rows = [OCRResult(QRect(20, 30, 120, 24), "13800138000", 1)]
            window._privacy._finished(window._privacy._request, rows, "")
            assert button.isChecked() and "脱敏复核" in button.toolTip() and not bar._smart_progress.isVisible()
            assert len(window._canvas.redactions()) == 1
            window.trigger_action("undo")
            assert not window._canvas.redactions()
            window._options.hide()
            button.click()
            assert window._options.isVisible() and not window._canvas.redactions()
            window.select_tool("rect")
            assert not button.isChecked() and bar._icon_names["mosaic"] == "eye-off"
            assert "复核" not in button.toolTip()
            button.click()
            assert bar.selected_tool() == window._canvas.tool_id == "smart"
            assert window._options.isVisible() and "脱敏复核" in button.toolTip()
            assert not window._canvas.redactions() and window._canvas._undo.canRedo()
            assert service.return_value.requested.emit.call_count == 2
            for expected in ("mosaic", "same", "mosaic"):
                QTest.keyClick(window._canvas, Qt.Key_4)
                assert window._canvas.tool_id == expected
        finally:
            window.close()


def test_smart_after_same_uses_cached_text_once(qapp, tmp_path):
    from PySide6.QtCore import QPoint
    from annotate import AnnotationWindow

    source = QPixmap(480, 300)
    source.fill(T.PAPER_BACKGROUND)
    rows = [OCRResult(QRect(20, 30, 120, 24), "Example", 1),
            OCRResult(QRect(20, 90, 120, 24), "13800138000", 1)]
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service") as service:
        service.return_value.active = None
        window = AnnotationWindow(source, QPoint())
        try:
            window.select_tool("same")
            canvas = window._canvas
            canvas.matchRequested.emit(QRectF(rows[0].box))
            window._privacy._finished(window._privacy._request, rows, "")
            assert len(canvas.redactions()) == 1
            window.select_tool("smart")
            assert len(canvas.redactions()) == 2
            canvas.undo()
            window.select_tool("same")
            window.select_tool("smart")
            assert len(canvas.redactions()) == 1 and canvas._undo.canRedo()
            service.return_value.requested.emit.assert_called_once()
        finally:
            window.close()


@pytest.mark.parametrize("tool", ["mosaic", "smart", "same"])
def test_redaction_preference(canvas, tool):
    panel = ToolOptions(canvas)
    canvas.set_tool_by_id(tool)
    assert panel._mode_buttons["blur"].isChecked()
    panel._mode_buttons["solid"].click()
    assert canvas._undo.isClean()
    canvas._settings.sync()
    restarted = AnnotationCanvas(canvas.scene_background())
    assert restarted.styles["mosaic"].mosaic_mode == "solid"
    canvas.set_tool_by_id("mosaic")
    assert panel._mode_buttons["solid"].isChecked()
    assert all(control.isHidden() for control in panel._mosaic_controls)
    for mode in ("pixel", "blur"):
        panel._mode_buttons[mode].click()
        assert all(not control.isHidden() for control in panel._mosaic_controls)
        assert AnnotationCanvas(canvas.scene_background()).styles["mosaic"].mosaic_mode == mode
    # 兼容旧版 annotation/mosaic/solid 布尔键，切换后移除旧键。
    canvas._settings.setValue("annotation/mosaic/solid", True)
    legacy = AnnotationCanvas(canvas.scene_background())
    assert legacy.styles["mosaic"].mosaic_mode == "solid"
    legacy.set_mosaic_mode("pixel")
    assert not legacy._settings.contains("annotation/mosaic/solid")
    assert AnnotationCanvas(canvas.scene_background()).styles["mosaic"].mosaic_mode == "pixel"
    panel.deleteLater()
    restarted.deleteLater()
    legacy.deleteLater()


@pytest.mark.parametrize("dpr", [1, 1.5])
@pytest.mark.parametrize("action", ["pin", "copy", "table"])
def test_solid_output(qapp, tmp_path, dpr, action):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QImage
    from annotate import AnnotationWindow

    source = QPixmap(round(480 * dpr), round(300 * dpr))
    source.setDevicePixelRatio(dpr)
    source.fill(T.LIGHT["card"])
    boxes = [QRect(40, y, 180, 24) for y in (40, 100, 160)]
    with QPainter(source) as painter:
        painter.setPen(QColor(T.REDACTION_COLOR))
        for box in boxes:
            painter.drawText(box, Qt.AlignCenter, "13800138000")
    with patch("settings.storage.data_directory", return_value=tmp_path):
        with patch("ocr.controller._get_service") as service:
            service.return_value.active = None
            window = AnnotationWindow(source, QPoint())
        canvas = window._canvas
        canvas.set_tool_by_id("mosaic")
        window._options._mode_buttons["solid"].click()
        canvas.update_style("mosaic_shape", "rect")
        draw(canvas, "mosaic", (40, 40), (220, 64))
        # 选中刚画好的矩形纯色遮罩后切换模式，不能回改该旧遮罩。
        window._options._mode_buttons["blur"].click()
        assert canvas._selected_marks()[0].style.mosaic_mode == "solid"
        window._options._mode_buttons["solid"].click()
        canvas.scene().clearSelection()
        canvas.update_style("mosaic_shape", "brush")
        canvas._tool.on_press(canvas.scene(), QPointF(40, 112), canvas._undo)
        canvas._tool.on_release(QPointF(220, 112), canvas._undo)
        rows = [OCRResult(boxes[2], "13800138000", 1)]
        controller = window._privacy
        window.select_tool("smart")
        controller._finished(controller._request, rows, "")
        assert any(isinstance(i, RedactionItem) for i in canvas.scene().items())
        solid = window._render().toImage()
        target = QColor(T.REDACTION_COLOR)
        assert target.alpha() == 255
        for box in boxes:
            colors = [(x, y) for y in range(round(box.y() * dpr), round((box.y() + box.height()) * dpr))
                      for x in range(round(box.x() * dpr), round((box.x() + box.width()) * dpr))]
            assert all(solid.pixelColor(x, y) == target for x, y in colors)
        # 切换回模糊后旧纯色块仍保持纯色，后续新块才是模糊。
        window._options._mode_buttons["blur"].click()
        assert window._render().toImage() == solid
        path = str(tmp_path / "masked.png")
        canvas._settings.setValue("image_format", "jpg")
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(path, "PNG (*.png)")) as choose, \
                patch("export.image.show_toast"):
            window.trigger_action("save")
        assert choose.call_args.args[3] == "PNG (*.png)"
        assert QImage(path).convertToFormat(solid.format()) == solid
        if action == "copy":
            window.finished.connect(qapp.clipboard().setPixmap)
            window.trigger_action(action)
            assert qapp.clipboard().image() == solid
            qapp.clipboard().clear()
        else:
            with patch("pin.show_pin" if action == "pin" else "table.open_table") as output:
                window.trigger_action(action)
                assert output.call_args.args[0].toImage() == solid
                if action == "pin":
                    assert output.call_args.kwargs["document"] is None
                else:
                    assert output.call_args.args[1] is None
        window.deleteLater()


def test_solid_erase_delete_and_overlap(canvas):
    canvas.set_tool_by_id("mosaic")
    canvas.set_mosaic_mode("solid")
    canvas.update_style("mosaic_shape", "rect")
    before = canvas.render_to_pixmap().toImage()
    mark = draw(canvas, "mosaic")
    masked = canvas.render_to_pixmap().toImage()
    canvas._delete_marks([mark])
    assert canvas.render_to_pixmap().toImage() == before
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == masked
    canvas.set_tool_by_id("eraser")
    canvas._tool.on_press(canvas.scene(), QPointF(50, 50), canvas._undo)
    canvas._tool.on_release(QPointF(50, 50), canvas._undo)
    assert canvas.render_to_pixmap().toImage() == before
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == masked
    draw(canvas, "spotlight", (100, 100), (140, 140))
    assert pixel(canvas.render_to_pixmap().toImage(), 50, 50) == QColor(T.REDACTION_COLOR)


@pytest.mark.parametrize("tool", ["smart", "same"])
def test_change_mode_while_recognizing(qapp, tmp_path, tool):
    from PySide6.QtCore import QPoint
    from annotate import AnnotationWindow

    source = QPixmap(480, 300)
    source.fill(T.LIGHT["card"])
    rows = [OCRResult(QRect(40, y, 180, 24), "13800138000", 1) for y in (100, 160)]
    with QPainter(source) as painter:
        for row in rows:
            painter.drawText(row.box, Qt.AlignCenter, row.text)
    with patch("settings.storage.data_directory", return_value=tmp_path), patch("ocr.controller._get_service") as service:
        service.return_value.active = None
        window = AnnotationWindow(source, QPoint())
        try:
            canvas = window._canvas
            apply_redactions(canvas, [QRect(10, 10, 30, 30)])
            old_mask = next(i for i in canvas.scene().items() if isinstance(i, RedactionItem))
            copied = []
            window.finished.connect(copied.append)
            window.select_tool(tool)
            if tool == "same":
                canvas.matchRequested.emit(QRectF(rows[0].box))
            request = window._privacy._request
            window._options._mode_buttons["solid"].click()
            assert window._privacy.running and window._privacy._request is request
            assert not request.cancelled.is_set() and window._pending_redactions
            window.trigger_action("copy")
            assert not copied
            window._privacy._finished(request, rows, "")
            window.trigger_action("copy")
            assert old_mask.style.mosaic_mode == "blur"
            output = copied[0].toImage()
            for row in rows:
                assert all(output.pixelColor(x, y) == QColor(T.REDACTION_COLOR)
                           for x in range(40, 220) for y in range(row.box.y(), row.box.y() + 24))
        finally:
            window.close()


@pytest.mark.parametrize("operation", ["delete", "erase", "undo"])
def test_saved_solid_history(canvas, operation):
    canvas.set_tool_by_id("mosaic")
    canvas.set_mosaic_mode("solid")
    canvas.update_style("mosaic_shape", "rect")
    mark = draw(canvas, "mosaic")
    solid = canvas.render_to_pixmap().toImage()
    canvas._undo.setClean()
    if operation == "delete":
        canvas._delete_marks([mark])
    elif operation == "erase":
        canvas.set_tool_by_id("eraser")
        canvas._tool.on_press(canvas.scene(), QPointF(50, 50), canvas._undo)
        canvas._tool.on_release(QPointF(50, 50), canvas._undo)
    else:
        canvas.undo()
    assert not canvas._undo.isClean()
    canvas.set_mosaic_mode("blur")
    if operation == "undo":
        canvas.redo()
    else:
        canvas.undo()
    assert canvas._undo.isClean() and canvas.render_to_pixmap().toImage() == solid
    # 切换偏好不改变已保存状态，也不改写旧纯色块。
    canvas.set_mosaic_mode("pixel")
    assert canvas._undo.isClean() and canvas.render_to_pixmap().toImage() == solid


def test_mixed_redactions_keep_solid_in_lens(canvas):
    panel = ToolOptions(canvas)
    canvas.set_tool_by_id("mosaic")
    canvas.set_mosaic_mode("solid")
    canvas.update_style("mosaic_shape", "rect")
    solid_mark = draw(canvas, "mosaic")
    canvas.set_mosaic_mode("blur")
    assert solid_mark.style.mosaic_mode == "solid"
    apply_redactions(canvas, [QRect(40, 40, 20, 20)])
    lens = draw(canvas, "magnifier").lens()
    mixed = canvas.render_to_pixmap().toImage()
    assert pixel(mixed, *lens.center().toTuple()) == QColor(T.REDACTION_COLOR)
    canvas.set_mosaic_mode("pixel")
    assert canvas.render_to_pixmap().toImage() == mixed
    panel.deleteLater()
