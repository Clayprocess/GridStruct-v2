"""文档树验收只使用程序生成的匿名页面。"""

from collections import Counter
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QRect, QRectF, QSizeF
from PySide6.QtGui import QColor, QImage

from ocr import OCREngine, OCRResult
from styles import tokens as T
from table import ColumnGroup, TableBlock, TableDialog, analysis, build_page_layout, controller, pdf_text
from table.model import GridSpec
from table.pages import ImagePage, collect_pages
from table.review import TableReview


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels, **_kw: None)
    monkeypatch.setattr(OCREngine, "recognize_image", Mock(side_effect=AssertionError("重复 OCR")))


def page_with(*results):
    image = QImage(800, 600, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    return ImagePage(image, results), analysis.tokens_from_results(results, image)


def word(key, x, y, width=250, height=20, **kwargs):
    return OCRResult(QRect(x, y, width, height), key, .99, item_id=key, **kwargs)


def test_columns_with_table_and_spanning_blocks():
    page, tokens = page_with(word("Title", 30, 5, 710, 40), word("left", 30, 55),
                             word("cell", 45, 110), word("after", 30, 180),
                             word("right", 440, 55), word("next", 440, 84),
                             word("wide", 40, 220, 680))
    reviews = [TableReview([tokens[2]], GridSpec((0, 80), (0, 300)), (30, 90)),
               TableReview([tokens[-1]], GridSpec((0, 60), (0, 720)), (30, 210))]
    layout = build_page_layout(page, (800, 600), tokens, reviews)
    title, columns, table = layout.blocks
    assert title.role == "heading" and isinstance(table, TableBlock)
    assert isinstance(columns, ColumnGroup) and len(columns.columns) == 2
    assert isinstance(columns.columns[0].blocks[1], TableBlock)
    assert [s.item_id for b in layout.reading_order() for s in b.sources] == [
        "Title", "left", "cell", "after", "right", "next", "wide"]


@pytest.mark.parametrize("empty", [False, True])
def test_preserve_legacy_fallback_only_in_table_mode(empty):
    page, tokens = page_with(*(() if empty else (word("plain", 30, 20), word("text", 30, 47))))
    _, (t,) = analysis.analyze(page.image, tokens=tokens)
    assert t.source == "fallback"
    review = TableReview(t.tokens, t.suggestion.selected.grid)
    layout = build_page_layout(page, (800, 600), tokens, [review])
    assert [b.text for b in layout.blocks] == ([] if empty else ["plain text"])
    review.edit(0, 0, "changed")
    assert build_page_layout(page, (800, 600), tokens, [review]).pending_regions == (review.region_id,)


def test_small_grids_without_prior_boxes():
    pixels = np.full((2339, 1654, 3), 255, np.uint8)
    for x, y, w, h in [(180, 140, 120, 180), (470, 820, 360, 80), (200, 1300, 900, 300)]:
        pixels[y:y+h+1:h//2, x:x+w+1] = 0
        pixels[y:y+h+1, x:x+w+1:w//2] = 0
    pixels[300:500:50, 850:1200] = 0
    # 粗笔画形成的交点不应被判成表。
    for i in range(3):
        pixels[610+i*24:618+i*24, 700:756] = 0
        pixels[610:666, 700+i*24:708+i*24] = 0
    assert len(analysis.table_regions(pixels)) == 1
    regions = analysis.document_regions(pixels, ())
    assert len(regions) == 3
    for rect, (x, y) in zip(regions, [(240, 230), (650, 860), (650, 1450)]):
        assert rect.contains(x, y)


def test_versions_identity_and_overlapping_manual():
    page, tokens = page_with(word("A", 20, 20))
    grid = GridSpec((0, 80), (0, 300))
    auto = TableReview(tokens, GridSpec((0, 80), (0, 300), region_source="ruled"))
    review = TableReview(tokens, grid)
    reviews = [auto, review]
    layout = build_page_layout(page, (800, 600), tokens, reviews)
    block, = layout.blocks
    assert block.region_id == review.region_id != auto.region_id
    assert layout.pending_regions == (auto.region_id,)
    assert layout.is_current(page, reviews)
    assert not layout.is_current(ImagePage(page.image, page.results), reviews)
    assert not layout.is_current(page, reviews, draft="new")
    review.edit(0, 0, "fixed")
    assert not layout.is_current(page, reviews)
    fixed = build_page_layout(page, (800, 600), tokens, reviews)
    assert fixed.blocks[0].document is review.document
    assert fixed.blocks[0].document.rows == (("fixed",),) and block.document.rows == (("A",),)
    review.replace_source(tokens, grid, (1, 1))
    assert not fixed.is_current(page, reviews)
    review.undo()
    assert not fixed.is_current(page, reviews)
    assert fixed.blocks[0].region_id == review.region_id
    fresh = build_page_layout(page, (800, 600), tokens, reviews)
    page.rotation = 90
    assert not fresh.is_current(page, reviews)
    page.results = (word("B", 20, 20),)
    with pytest.raises(ValueError, match="当前页"):
        build_page_layout(page, (800, 600), tokens, reviews)


@pytest.mark.parametrize("valid", [False, True])
def test_boundary_ownership(valid):
    chars = tuple((c, x, x+14) for c, x in zip("abcd" if valid else "badc", [5, 25, 65, 85]))
    page, tokens = page_with(word("abcd", 0, 10, 100, chars=chars))
    _, (result,) = analysis.analyze(page.image, tokens=tokens, regions=[QRect(50, 0, 60, 50)])
    outside, shared = analysis.unassigned_sources(tokens, [result])
    assert not shared and [t.text for t in outside] == (["ab"] if valid else [])
    review = TableReview(result.tokens, result.suggestion.selected.grid, (50, 0))
    layout = build_page_layout(page, (800, 600), tokens, [review])
    assert layout.pending_sources == (tokens[0].source,)
    assert review.document.rows == ((("cd" if valid else "abcd"),),)
    spans = [s for b in layout.reading_order() for s in b.sources]
    assert Counter(i for s in spans for i in range(s.start, s.end)) == Counter(range(4))


def test_multiple_boundaries_and_repeated_text():
    chars = tuple(("a", x, x + 12) for x in range(5, 160, 20))
    page, tokens = page_with(word("aa aa aa aa", 0, 10, 160, chars=chars))
    rects = [QRect(40, 0, 40, 50), QRect(120, 0, 40, 50)]
    _, tables = analysis.analyze(page.image, tokens=tokens, regions=rects)
    reviews = [TableReview(t.tokens, t.suggestion.selected.grid, (t.rect.x(), 0)) for t in tables]
    layout = build_page_layout(page, (800, 600), tokens, reviews)
    spans = [s for b in layout.reading_order() for s in b.sources]
    assert Counter(i for s in spans for i in range(s.start, s.end) if not tokens[0].text[i].isspace()) == Counter(
        i for i, ch in enumerate(tokens[0].text) if not ch.isspace())
    assert [t.document.rows for t in reviews] == [(("aa",),), (("aa",),)]


def pdf_pages(tmp_path, qapp, *streams, rotate=0):
    # Windows 离屏环境下 QPdfWriter 可能只写轮廓。直接写 PDF 文字指令确保存在可提取的文字层。
    kids = " ".join(f"{6 + 2*i} 0 R" for i in range(len(streams)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H /DescendantFonts [5 0 R] >>",
        "<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> >>",
    ]
    for stream in streams:
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Rotate {rotate} "
                       "/Resources << /Font << /F 3 0 R /C 4 0 R >> >> "
                       f"/Contents {len(objects) + 2} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = ["0000000000 65535 f \n"]
    for i, obj in enumerate(objects, 1):
        offsets.append(f"{len(pdf):010} 00000 n \n")
        pdf.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode("ascii"))
    size = len(offsets)
    pdf.extend((f"xref\n0 {size}\n{''.join(offsets)}trailer\n<< /Size {size} /Root 1 0 R >>\n"
                f"startxref\n{len(pdf)}\n%%EOF\n").encode("ascii"))
    path = tmp_path / "generated.pdf"
    path.write_bytes(pdf)
    pages, problems = collect_pages([str(path)], qapp)
    assert not problems and len(pages) == len(streams)
    return pages


def test_adjacent_pdf_paths_are_separate_slashes_inside_page_only(qapp, tmp_path):
    stream = (
        "BT /F 12 Tf 102 730 Td (A) Tj 20 0 Td (B) Tj 22 0 Td (1) Tj ET "
        "0.6 w 96 700 60 44 re S 96 722 m 156 722 l S 116 700 m 116 744 l S 136 700 m 136 744 l S "
        "102 707 m 110 715 l S 122 707 m 130 715 l S "
        "602 707 m 610 715 l S 102 860 m 110 868 l S "
        "q 136 700 20 22 re W n 180 707 m 188 715 l S Q"
    )
    page, = pdf_pages(tmp_path, qapp, stream)
    image = page.render()
    results = pdf_text.read_pdf_text(*page.pdf_source(), image)
    marks = [r for r in results if not r.pdf_text]
    assert [r.text for r in marks] == ["/", "/"]
    assert all(image.rect().contains(r.box) for r in marks)
    _, (table,) = analysis.analyze(image, results)
    review = TableReview(table.tokens, table.suggestion.selected.grid)
    assert review.document.rows == (("A", "B", "1"), ("/", "/", ""))


def test_dense_pdf_reads_one_text_page(qapp, tmp_path, monkeypatch):
    import pypdfium2 as pdfium

    stream = "0.5 w " + " ".join(
        f"{x} {y} 80 22 re S BT /F 12 Tf {x + 8} {y + 6} Td (XZYXZY) Tj ET"
        for y in range(760, 56, -22) for x in range(50, 530, 80))
    page, = pdf_pages(tmp_path, qapp, stream)
    source = page.pdf_source()
    assert len(page.source.getAllText(0).bounds()) < 32 * 36
    monkeypatch.setattr(pdf_text.QPdfDocument, "getSelectionAtIndex", Mock(side_effect=AssertionError("逐字取框")))
    load = Mock(wraps=pdfium.raw.FPDFText_LoadPage)
    monkeypatch.setattr(pdfium.raw, "FPDFText_LoadPage", load)
    results = controller.read_pdf_text(*source, page.render())
    load.assert_called_once()
    assert [r.text for r in results] == ["XZYXZY"] * 192
    assert all(r.pdf_text and len(r.chars) == 6 for r in results)
    page.source.close()


@pytest.mark.parametrize("qt_only", [False, True])
@pytest.mark.parametrize("amount", ["12.30", "-123.45"])
def test_rotated_pdf_amount_falls_back_to_ocr(qapp, tmp_path, monkeypatch, amount, qt_only):
    if qt_only:
        monkeypatch.setattr(pdf_text, "_page_boxes", lambda *args: None)
    stream = f"BT /F 12 Tf 50 750 Td ({amount}) Tj ET"
    page, = pdf_pages(tmp_path, qapp, stream, rotate=180)
    source = page.pdf_source()
    assert source[2] == amount
    # 倒置页按横坐标排序会将金额倒读，必须交给整页 OCR。
    assert controller.read_pdf_text(*source, page.render()) is None
    page.source.close()


def test_pdf_char_index_mismatch_uses_qt(qapp, tmp_path, monkeypatch):
    import pypdfium2 as pdfium

    page, = pdf_pages(tmp_path, qapp, "BT /F 12 Tf 50 750 Td (XZY) Tj ET")
    monkeypatch.setattr(pdfium.raw, "FPDFText_GetUnicode", lambda layer, pos: ord("Q"))
    monkeypatch.setattr(pdfium.PdfTextPage, "get_charbox", Mock(side_effect=AssertionError("错位字框")))
    results = controller.read_pdf_text(*page.pdf_source(), page.render())
    assert [r.text for r in results] == ["XZY"]
    page.source.close()


def raster(text, color=None):
    import cv2
    pixels = np.full((100, 300, 3) if color else (100, 300), 255, np.uint8)
    cv2.putText(pixels, text, (50, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.4, color or 0, 3)
    space = "RGB" if color else "G"
    return (f"q 180 0 0 60 50 652 cm BI /W 300 /H 100 /CS /{space} /BPC 8 /F /AHx ID\n"
            f"{pixels.tobytes().hex()}>\nEI Q")


@pytest.mark.parametrize("size", [9, 24])
def test_worker_pdf_native_and_scan(qapp, tmp_path, monkeypatch, size):
    native = f"BT /F {size} Tf 50 752 Td (Alpha 123) Tj 0 -40 Td (Beta 456) Tj ET"
    scan = raster("Raster")
    pages = pdf_pages(tmp_path, qapp, native, scan, "BT /F 12 Tf 50 752 Td (Footer) Tj ET " + scan)
    recognize = Mock(return_value=(word("scan", 20, 20),))
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    worker = controller._Worker()
    received, errors = [], []
    worker.recognized.connect(lambda req, result: received.append(result))
    worker.finished.connect(lambda req, result, error: errors.append(error))
    for i, page in enumerate(pages):
        image = page.render()
        request = controller._Request(image, None, None, pdf_source=page.pdf_source())
        worker.run(request)
        assert errors[-1] == ""
        assert recognize.call_count == i
        if i == 0:
            assert [r.text for r in received[0]] == ["Alpha 123", "Beta 456"]
            a, b = received[0]
            assert a.box.bottom() < b.box.top() and a.box.left() > 100
            assert "".join(c for c, *_ in a.chars) == "Alpha123"
            assert all(a.box.left() <= x < right <= a.box.x() + a.box.width() for _, x, right in a.chars)
            assert len(a.polygon) == 4
            page.rotation = 90
            assert page.pdf_source() is None
        elif i == 1:
            assert received[i][0].text == "scan"
            assert recognize.call_args.args[0].size() == image.size()
        else:
            assert [r.text for r in received[i]] == ["Footer", "scan"]
            assert recognize.call_args.args[0].width() < image.width() / 2
    pages[0].source.close()


@pytest.mark.parametrize("case", ["black", "partial", "narrow", "white"])
def test_unreliable_pdf_layer_uses_only_visible_ocr(qapp, tmp_path, monkeypatch, case):
    size = 9 if case == "narrow" else 24
    stream = f"BT /F {size} Tf 50 752 Td (Alpha 123) Tj ET "
    if case == "narrow":
        # 小写 l 的字框宽度在整点坐标下为零，恢复取整范围后仍须识别黑色遮盖。
        stream += "0 g 56 750 2 12 re f"
        visible = (word("A pha 123", 140, 230, 110, 20),)
    else:
        # 同一行的前半段可见时，后半段的原生文字仍不能进入复核和导出。
        start = 115 if case == "partial" else 30
        stream += f"{int(case == 'white')} g {start} 712 300 80 re f"
        visible = (word("Alpha", 140, 200, 160, 50),) if case == "partial" else ()
    page, = pdf_pages(tmp_path, qapp, stream)
    image = page.render()
    source = page.pdf_source()
    assert "123" in source[2]
    recognize = Mock(return_value=visible)
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    worker = controller._Worker()
    received, finished = [], []
    worker.recognized.connect(lambda req, result: received.append(result))
    worker.finished.connect(lambda req, result, error: finished.append((result, error)))
    worker.run(controller._Request(image, None, None, pdf_source=source))
    page.source.close()
    recognize.assert_called_once()
    assert received == [visible]
    ((tokens, (table,)), error), = finished
    assert not error
    review = TableReview(table.tokens, table.suggestion.selected.grid)
    page.results = received[0]
    layout = build_page_layout(page, image.size().toTuple(), tokens, [review])
    expected = [r.text for r in visible]
    assert [b.text for b in layout.reading_order()] == expected
    assert [v for row in review.document.rows for v in row if v] == expected


def reverse_bitmap():
    import cv2
    pixels = np.zeros((70, 333), np.uint8)
    cv2.putText(pixels, "REDACTED", (14, 55), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 3)
    return ("q 120 0 0 25 45 695 cm BI /W 333 /H 70 /CS /G /BPC 8 /F /AHx ID\n"
            f"{pixels.tobytes().hex()}>\nEI Q")


@pytest.mark.parametrize(("secret", "bitmap"), [
    ("12345678901", False), ("12345678", False), ("12345678901", True),
])
def test_pdf_overlay_uses_only_visible_pixels(qapp, tmp_path, monkeypatch, secret, bitmap):
    title = "BT /F 14 Tf 50 752 Td (Title) Tj ET "
    hidden = f"BT /F 14 Tf 50 700 Td ({secret}) Tj ET "
    overlay = reverse_bitmap() if bitmap else "0 g 45 695 120 25 re f 1 g BT /F 14 Tf 50 700 Td (REDACTED) Tj ET"
    page, reference = pdf_pages(tmp_path, qapp, title + hidden + overlay, title + overlay)
    image = page.render()
    reference_image = reference.render()
    assert image == reference_image and secret in page.pdf_source()[2]
    recognize = Mock(return_value=(word("REDACTED", 140, 30, 200, 30),))
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    worker = controller._Worker()
    received, finished = [], []
    worker.recognized.connect(lambda req, results: received.append(results))
    worker.finished.connect(lambda req, result, error: finished.append((result, error)))
    worker.run(controller._Request(image, None, None, pdf_source=page.pdf_source()))
    page.source.close()
    ((tokens, (table,)), error), = finished
    assert not error
    review = TableReview(table.tokens, table.suggestion.selected.grid)
    assert [text for row in review.document.rows for text in row if text] == ["Title", "REDACTED"]
    assert [(r.text, r.pdf_text) for r in received[0]] == [("Title", True), ("REDACTED", False)]
    assert table.text_source == "hybrid"
    assert [token.text for token in tokens] == ["Title", "REDACTED"]
    recognize.assert_called_once()
    crop = recognize.call_args.args[0]
    assert crop.height() < image.height() / 2
    origin = received[0][1].box.translated(-140, -30).topLeft()
    assert crop == reference_image.copy(QRect(origin, crop.size()))


def test_reverse_header_is_read_from_pixels(qapp, tmp_path, monkeypatch):
    stream = ("0 g 45 620 300 30 re f 1 g BT /F 12 Tf 50 630 Td (Title) Tj ET "
              "0 g BT /F 12 Tf 50 580 Td (Body) Tj ET")
    page, = pdf_pages(tmp_path, qapp, stream)
    recognize = Mock(return_value=(word("Title", 140, 30, 80, 25),))
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    image = page.render()
    results = controller.read_pdf_text(*page.pdf_source(), image)
    page.source.close()
    recognize.assert_called_once()
    crop = recognize.call_args.args[0]
    assert crop.width() < image.width() and crop.height() < image.height() / 2
    assert [(r.text, r.pdf_text) for r in results] == [("Body", True), ("Title", False)]


@pytest.mark.parametrize(("digits", "color"), [
    ("7", None), ("42", None), ("123", None), ("12345", (0, 0, 160)), ("12345", (160, 0, 0)),
    ("7", (0, 0, 160)),
])
def test_pdf_local_digits(qapp, tmp_path, monkeypatch, digits, color):
    title = "Title" if color else "Alpha 123"
    size = 14 if color else 24
    stream = f"BT /F {size} Tf 50 752 Td ({title}) Tj ET " + raster(digits, color)
    page, = pdf_pages(tmp_path, qapp, stream)
    image = page.render()
    width = 4 * len(digits)
    local = word(digits, 8, 9, width, 20, polygon=((8, 9), (8+width, 9), (8+width, 29), (8, 29)),
                 chars=tuple((ch, 8 + i*4, 12 + i*4) for i, ch in enumerate(digits)))
    recognize = Mock(return_value=[local])
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    worker = controller._Worker()
    finished = []
    worker.finished.connect(lambda req, result, error: finished.append((result, error)))
    request = controller._Request(image, None, None, pdf_source=page.pdf_source())
    worker.run(request)
    page.source.close()
    recognize.assert_called_once()
    crop = recognize.call_args.args[0]
    assert crop.width() < image.width() / 2 and crop.height() < image.height() / 2
    (native, extra) = request.results
    assert native.text == title and extra.text == digits
    assert extra.box.x() > 100 and extra.box.y() > 300
    assert extra.polygon[0] == extra.box.topLeft().toTuple()
    assert extra.chars[0][1] == extra.box.x()
    ((tokens, (table,)), error), = finished
    assert not error and table.text_source == "hybrid"
    assert [t.text for t in tokens] == [title, digits]
    assert [v for row in TableReview(table.tokens, table.suggestion.selected.grid).document.rows
            for v in row if v] == [title, digits]


def test_decorated_pdf(qapp, tmp_path):
    stream = ("q 1 0 0 RG 3 w 200 720 30 30 re S 0 0 1 rg 50 720 40 30 re f Q "
              "q 0 0.4 0.9 rg 400 710 m 435 710 l 418 745 l h f Q "
              "q 0 0 0.63 RG 2 w 100 730 m 100 750 130 750 130 730 c 130 710 100 710 100 730 c S Q "
              "q 0.63 0 0 RG 2 w 300 730 m 300 750 330 750 330 730 c 330 710 300 710 300 730 c S Q "
              "0 g BT /F 12 Tf 50 630 Td (Title) Tj ET "
              "0.91 g BT /F 10 Tf 50 50 Td (Note) Tj ET "
              "0 G 0.5 w 50 575 10 10 re S [3 2] 0 d 40 540 m 340 540 l S "
              "0 g 80 580 m 80 586 90 586 90 580 c 90 574 80 574 80 580 c f")
    page, = pdf_pages(tmp_path, qapp, stream)
    results = controller.read_pdf_text(*page.pdf_source(), page.render())
    assert [r.text for r in results] == ["Title", "Note"]
    page.correction = 1.2
    assert page.pdf_source() is None
    page.correction = 0
    page.results = results
    dialog = TableDialog([page])
    dialog.apply_analysis(*analysis.analyze(page.render(), results))
    assert dialog._text_source.text() == "PDF 文字层"
    dialog.transform_page(None)
    assert page.pdf_source() is None and not dialog._text_source.text()
    dialog.apply_text_results((word("scan", 5, 5),), 0, page.render())
    assert dialog._text_source.text() == "图像识别"
    dialog.transform_page(None)
    assert page.results == results and dialog._text_source.text() == "PDF 文字层"
    dialog.close()
    page.source.close()


def test_format_controls_and_corrupted_pdf(monkeypatch):
    monkeypatch.setattr(pdf_text, "_page_boxes", lambda *args: None)
    pdf, selection = Mock(), Mock()
    pdf.pagePointSize.return_value = QSizeF(100, 100)
    image = QImage(100, 100, QImage.Format_RGB32)
    for suffix in ("", "\ufffd"):
        text = "A\u00ad\u200b\ufeffB" + suffix
        selection.text.return_value = text
        selection.bounds.return_value = []

        def glyph(index, pos, length):
            value = Mock()
            value.text.return_value = text[pos]
            value.boundingRectangle.return_value = QRectF(10 + pos, 50, 6, 10)
            return value

        pdf.getSelectionAtIndex.side_effect = glyph
        glyphs = pdf_text._glyphs(pdf, 0, selection, image, "generated.pdf")
        assert [(ch, pos) for ch, box, pos in glyphs] == ([] if suffix else [("A", 0), ("B", 4)])


def test_isolated_hidden_letter_is_not_exported(qapp, tmp_path, monkeypatch):
    stream = ("BT /F 14 Tf 50 752 Td (Visible text 0123456789) Tj ET "
              "BT /F 14 Tf 50 700 Td (Z) Tj ET 0 g 45 695 20 25 re f")
    page, = pdf_pages(tmp_path, qapp, stream)
    assert "Z" in page.pdf_source()[2]
    recognize = Mock(return_value=())
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)
    image = page.render()
    results = controller.read_pdf_text(*page.pdf_source(), image)
    recognize.assert_called_once()
    assert recognize.call_args.args[0].height() < image.height() / 2
    assert "".join(r.text for r in results).replace(" ", "") == "Visibletext0123456789"
    page.source.close()


@pytest.mark.parametrize("rules", ["full", "none", "horizontal"])
def test_narrow_pdf_table(qapp, tmp_path, rules):
    def text(value, x, y):
        font, data = ("F", f"({value})") if value.isascii() else ("C", f"<{value.encode('utf-16-be').hex()}>")
        return f"BT /{font} 10 Tf {x} {y} Td {data} Tj ET "

    title = "匿名合成测试明细汇总表"
    stream = ("q 1 0 0 RG 3 w 200 740 30 30 re S 0 0 1 rg 50 740 40 30 re f Q "
              + text(title, 78, 705))
    if rules == "full":
        stream += "0.5 w " + "".join(f"{x} 330 m {x} 690 l S " for x in (48, 91, 161, 198, 242))
    if rules != "none":
        stream += "".join(f"48 {y} m 242 {y} l S " for y in (330, 510, 690))
    expected = []
    for i, top in enumerate((675, 495)):
        names = [f"类别{ch}" for ch in "甲乙丙丁"]
        notes = [f"备注字{ch}" for ch in "甲乙丙丁戊己庚辛壬癸子丑寅卯"]
        number = f"{i}12345678901"
        # 故意交错写入，两列靠得很近，换行后左边缘有轻微缩进。
        for j in (1, 0, *range(2, 14)):
            y = top - 12*j
            stream += text(notes[j], 199 + (j == 0), y)
            if j < 4:
                stream += text(names[j], 50 + (j == 0), y)
            if j == 0:
                stream += text(number, 93, y) + text("2026-", 163, y)
            elif j == 1:
                stream += text("01-02", 163, y)
        expected.append(("".join(names), number, "2026-01-02", "".join(notes)))
    page, = pdf_pages(tmp_path, qapp, stream)
    image = page.render()
    results = controller.read_pdf_text(*page.pdf_source(), image)
    page.source.close()
    assert results
    _, (table,) = analysis.analyze(image, results)
    assert table.text_source == "pdf_text"
    review = TableReview(table.tokens, table.suggestion.selected.grid)
    assert review.document.rows[-2:] == tuple(expected)
    if rules != "full":
        assert review.document.rows[0] == (title, "", "", "")
        assert review.document.grid.merges
    original = review.document.grid
    review.set_grid(GridSpec((0, original.horizontal_lines[-1]), original.vertical_lines))
    review.set_grid(original)
    assert review.document.rows[-2:] == tuple(expected)


def test_pdf_table_keeps_thousands_and_normalizes_fullwidth(qapp, tmp_path):
    # 用真实 PDF 字体指令，避免 Windows 离屏环境把字形写成轮廓。
    stream = "0.5 w " + "".join(f"{x} 600 m {x} 720 l S " for x in (50, 180, 340))
    stream += "".join(f"50 {y} m 340 {y} l S " for y in (600, 640, 680, 720))
    for y, code, value in ((695, "007", "3,751.50"), (655, "008", "－１，２３４．５６"),
                           (615, "009", "-9,876,543.21")):
        stream += f"BT /F 12 Tf 60 {y} Td ({code}) Tj ET "
        stream += (f"BT /F 12 Tf 190 {y} Td ({value}) Tj ET " if value.isascii()
                   else f"BT /C 12 Tf 190 {y} Td <{value.encode('utf-16-be').hex()}> Tj ET ")
    page, = pdf_pages(tmp_path, qapp, stream)
    image = page.render()
    results = controller.read_pdf_text(*page.pdf_source(), image)
    page.source.close()
    assert results and all(item.pdf_text for item in results)
    _, (table,) = analysis.analyze(image, results)
    assert TableReview(table.tokens, table.suggestion.selected.grid).document.rows == (
        ("007", "3,751.50"), ("008", "-1,234.56"), ("009", "-9,876,543.21"),
    )
