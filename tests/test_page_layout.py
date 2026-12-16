"""文档树验收只使用程序生成的匿名页面。"""

from collections import Counter
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage

from ocr import OCREngine, OCRResult
from styles import tokens as T
from table import ColumnGroup, TableBlock, analysis, build_page_layout, controller
from table.model import GridSpec
from table.pages import ImagePage, collect_pages
from table.review import TableReview


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", lambda self, pixels: None)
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


def pdf_pages(tmp_path, qapp, *streams):
    # Windows 离屏环境下 QPdfWriter 可能只写轮廓。直接写 PDF 文字指令确保存在可提取的文字层。
    kids = " ".join(f"{4 + 2*i} 0 R" for i in range(len(streams)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for stream in streams:
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                       "/Resources << /Font << /F 3 0 R >> >> "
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


def raster(text):
    import cv2
    pixels = np.full((100, 300), 255, np.uint8)
    cv2.putText(pixels, text, (50, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 0, 3)
    return ("q 180 0 0 60 50 652 cm BI /W 300 /H 100 /CS /G /BPC 8 /F /AHx ID\n"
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
        else:
            assert received[i][0].text == "scan"
    pages[0].source.close()


@pytest.mark.parametrize("case", ["black", "partial", "narrow", "white", "7", "42", "123"])
def test_unreliable_pdf_layer_uses_only_visible_ocr(qapp, tmp_path, monkeypatch, case):
    size = 9 if case == "narrow" else 24
    stream = f"BT /F {size} Tf 50 752 Td (Alpha 123) Tj ET "
    if case.isdigit():
        stream += raster(case)
        visible = (word("Alpha 123", 140, 200, 280, 50), word(case, 220, 430, 40, 50))
    elif case == "narrow":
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
