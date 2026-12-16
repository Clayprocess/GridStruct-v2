"""聚光灯、放大镜和本地 OCR 遮罩的像素与历史回归。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame

from annotate import AnnotationCanvas, FloatPanel
from annotate.privacy import RedactionItem, apply_redactions, matching_boxes, sensitive
from annotate.toolbar import TOOL_GROUPS
from ocr import OCRResult
from styles import apply_theme, tokens as T
from tools.check_ui_kit import check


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
    assert matching_boxes(rows, QRectF(40, 130, 55, 20), 1.5) == [rows[i].box for i in (0, 1, 4)]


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
    assert pixel(output, x, y) == pixel(output, 50, 50) == QColor(T.REDACTION_COLOR)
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
        for caret, (name, tools) in zip(panel._carets, TOOL_GROUPS):
            assert caret.iconSize().width() == 12 and not caret.icon().isNull()
            assert panel._buttons[name].geometry().right() < caret.x()
            assert [a.text().split("\t")[0] for a in caret.menu().actions()] == [t[1] for t in tools]
        assert any(panel._carets[-1].geometry().right() < sep.x() < panel._buttons["text"].x()
                   for sep in row.findChildren(QFrame, "FloatPanelSeparator"))
        panel.close()
        panel.deleteLater()
