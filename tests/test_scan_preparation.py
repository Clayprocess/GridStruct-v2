"""扫描页预处理与跨窗口识别的像素契约。"""

from threading import Event
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QPainter, QPdfWriter

from ocr import controller as quick
from styles import apply_theme, tokens as T
from table import controller, open_table
from table.pages import ImagePage, collect_pages
from tools.benchmark_font_tables import render
from tools.check_recognition_workbench import flush


@pytest.mark.parametrize("kind", ["red", "blue"])
def test_quick_ocr_only_changes_worker_image(qapp, kind):
    image = render(kind)[0]
    original = image.copy()
    request = quick._Request(image, Event(), prepare=Mock())
    with patch.object(quick.OCREngine, "recognize_image", return_value=[object()]) as recognize:
        quick._Worker().recognize(request)
    cleaned = recognize.call_args.args[0]
    assert request.image == original == image
    assert cleaned != original and cleaned == ImagePage(image).render()
    assert request.prepare.call_args.args[0] == cleaned
    from table.analysis import image_to_bgr

    base = image_to_bgr(render("ruled")[0])
    changed = np.any(image_to_bgr(image) != base, axis=2)
    ink = changed & (base.max(axis=2) < 50)
    paper = changed & (base.min(axis=2) == 255)
    restored = image_to_bgr(cleaned)
    assert ink.any() and restored[ink].max() < 120
    assert paper.any() and restored[paper].min() >= 240


@pytest.mark.parametrize("text", ["TOTAL", "1000.00", "OVERDUE", "OK"])
def test_large_red_text(qapp, text):
    pixels = np.full((370, 660, 3), 255, np.uint8)
    cv2.putText(pixels, text, (10, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (220, 0, 0), 4)
    image = QImage(pixels.data, 660, 370, pixels.strides[0], QImage.Format_RGB888)
    assert ImagePage(image).render() is image


def test_colored_rows_and_text_stay_intact(qapp):
    image = render("highlight")[0]
    pixels = np.frombuffer(image.bits(), np.uint8).reshape(370, 660, 4)
    pixels[:, :30, :3] = (150, 249, 250)
    pixels[60:98, :, :3] = (220, 81, 41)
    cv2.putText(pixels, "OVERDUE 123.45", (36, 42), cv2.FONT_HERSHEY_SIMPLEX, 1, (25, 35, 228, 255), 2)
    assert ImagePage(image).render() is image
    with QPainter(image) as painter:
        painter.drawImage(380, 100, render("red")[0], 380, 100, 200, 200)
    cleaned = ImagePage(image).render()
    assert cleaned != image
    assert cleaned.copy(0, 0, 660, 99) == image.copy(0, 0, 660, 99)


@pytest.mark.parametrize("text", [True, False])
def test_native_pdf_skips_both_detectors(qapp, tmp_path, text):
    path = str(tmp_path / "native.pdf")
    writer = QPdfWriter(path)
    with QPainter(writer) as painter:
        if text:
            painter.drawText(100, 200, "Native")
        painter.setPen(QColor(T.LIGHT["destructive"]))
        painter.drawEllipse(200, 300, 450, 450)
    del writer
    (page,), _ = collect_pages([path], None)
    with patch("table.pages.detect_skew") as skew, patch("table.pages.stamp_regions") as regions:
        assert page.render() == page._original()
        skew.assert_not_called()
        regions.assert_not_called()
    page.source.close()


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_stamp_tools_protect_edits_and_cancel(qapp, light_theme, mode, monkeypatch):
    apply_theme(qapp, mode)
    monkeypatch.setattr(controller, "_service", Mock())
    image = render("blue")[0]
    dialog = open_table(image)
    try:
        dialog.set_mode("table")
        flush(qapp)
        bar = dialog.space.image_tools
        stamp = bar.stamp
        assert stamp.isChecked() and "还原" in stamp.toolTip()
        assert dialog._source_name.text() == "截图 · 已去章"
        assert stamp.grab().toImage().pixelColor(4, 16) == QColor(T.GEMINI[mode]["hover"])
        initial = controller._active[dialog]
        assert initial.image == dialog._canvas._pixmap.toImage() != image
        with patch.object(dialog.session, "has_table_edits", return_value=True), patch(
                "table.dialog.ask_confirmation", return_value=False) as confirm:
            stamp.click()
            confirm.assert_called_once()
            assert stamp.isChecked() and not initial.cancelled
        stamp.click()
        assert not stamp.isChecked() and initial.cancelled
        assert dialog._source_name.text() == "截图"
        original = controller._active[dialog]
        assert original.image == image
        controller._Service._recognized(None, initial, ["过期"])
        assert dialog.pages[0].results is None
        stamp.click()
        assert original.cancelled and controller._active[dialog].image == initial.image
        assert dialog._source_name.text() == "截图 · 已去章"
    finally:
        dialog.close()
        flush(qapp)


@pytest.mark.parametrize("angle", [-15, -8, 8, 15])
def test_deskew_geometry_and_reset(qapp, monkeypatch, angle):
    from table.deskew import straighten

    monkeypatch.setattr(controller, "_service", Mock())
    image = straighten(render("blue")[0], angle)
    dialog = open_table(image)
    try:
        flush(qapp)
        page = dialog.pages[0]
        assert abs(page.correction + angle) < .5 and page.stamp_removal
        assert dialog.space.waiting.image == controller._active[dialog].image == page.render()
        dialog.transform_page(90)
        assert page.rotation == 90 and page.render() == controller._active[dialog].image
        dialog.transform_page(0)
        assert page.correction == 0
        dialog.transform_page(None)
        dialog.transform_page(-90)
        assert page.render() == image
    finally:
        dialog.close()
        flush(qapp)


@pytest.mark.parametrize("angle", [0, .2, 18])
def test_upright_or_out_of_range_keeps_pixels(qapp, angle):
    from table.deskew import straighten

    image = straighten(render("ruled")[0], angle).convertToFormat(QImage.Format_Grayscale8)
    page = ImagePage(image)
    assert page.render() is image and page.source_to_render.isIdentity()


def test_transform_tracks_physical_pixels(qapp):
    from PySide6.QtCore import QPointF

    image = QImage(400, 240, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(image) as painter:
        painter.fillRect(58, 87, 5, 5, QColor(T.LIGHT["foreground"]))
    image.setDevicePixelRatio(1.5)
    page = ImagePage(image, rotation=90, correction=-8)
    output = page.render()
    pos = page.source_to_render.map(QPointF(60.5, 89.5))
    assert output.pixelColor(int(pos.x()), int(pos.y())) == QColor(T.LIGHT["foreground"])
    assert output.devicePixelRatio() == 1.5


def test_scan_pdf_switch_keeps_page_decisions(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    monkeypatch.setattr(controller, "_service", Mock())
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    path = str(tmp_path / "scan.pdf")
    writer = QPdfWriter(path)
    writer.setResolution(200)
    with QPainter(writer) as painter:
        for index, kind in enumerate(("blue", "ruled")):
            if index:
                writer.newPage()
            painter.drawImage(0, 0, render(kind)[0].scaledToWidth(writer.width()))
    del writer
    dialog = controller.open_document(paths=[path])
    try:
        flush(qapp)
        initial = controller._active[dialog]
        assert initial.image == dialog.space.waiting.image and dialog.pages[0].stamp_removal
        dialog.space.image_tools.stamp.click()
        assert initial.cancelled
        plain = dialog.pages[0].render()
        assert plain != initial.image and controller._active[dialog].image == plain
        dialog.show_page(1)
        assert not dialog.pages[1].stamp_removal and not dialog.space.image_tools.stamp.isChecked()
        controller._Service._recognized(None, initial, ["过期"])
        dialog.show_page(0)
        assert dialog.pages[0].results is None and dialog.space.waiting.image == plain
    finally:
        dialog.close()
        flush(qapp)


def test_pending_unrotated_ocr_is_cancelled(qapp, monkeypatch):
    monkeypatch.setattr(controller, "_service", Mock())
    image = render("tilt+8")[0]
    request = quick._Request(image, Event())
    dialog = open_table(image, pending_ocr=(Mock(), request))
    try:
        flush(qapp)
        assert request.cancelled.is_set()
        assert controller._active[dialog].image == dialog.space.waiting.image != image
    finally:
        dialog.close()
        flush(qapp)


def test_entry_draft_is_not_discarded(qapp, monkeypatch):
    from ocr import OCRDocument

    monkeypatch.setattr(controller, "_service", Mock())
    image, raw, _ = render("blue")
    doc = OCRDocument(raw, image)
    doc.set_draft("已核对")
    dialog = open_table(image, text_document=doc)
    try:
        flush(qapp)
        assert dialog.entry_document is doc and dialog.pages[0].render() == image
        with patch("table.dialog.ask_confirmation", return_value=False) as confirm:
            dialog.space.image_tools.stamp.click()
            confirm.assert_called_once()
        assert dialog.entry_document.draft == "已核对" and not dialog.space.image_tools.stamp.isChecked()
    finally:
        dialog.close()
        flush(qapp)
