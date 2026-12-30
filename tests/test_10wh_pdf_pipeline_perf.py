"""10WH PR #4 回归与性能门禁：8pt 字框断崖、2D 局部不可信框、候选合并、bisect 打分与 SLANet 静音。"""

from random import Random
import subprocess
import sys
import time
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRect, QRectF, QSizeF
from PySide6.QtGui import QImage
from PySide6.QtPdf import QPdfDocument

from ocr import OCREngine
from table import analysis, candidates, grid, pdf_text
from table.model import CellMerge, GridSpec, Rect, SourceSpan, Token
from table.pages import collect_pages
from table.review import build_document


def _write_raw_pdf(path, streams, *, page_w=595, page_h=842):
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(streams)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for stream in streams:
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            "/Resources << /Font << /F 3 0 R >> >> "
            f"/Contents {len(objects) + 2} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = ["0000000000 65535 f \n"]
    for i, obj in enumerate(objects, 1):
        offsets.append(f"{len(data):010} 00000 n \n")
        data.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode("ascii"))
    size = len(offsets)
    data.extend(
        (
            f"xref\n0 {size}\n{''.join(offsets)}trailer\n"
            f"<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(data)}\n%%EOF\n"
        ).encode("ascii")
    )
    path.write_bytes(data)


def _naive_crossing_ratio(spec, tokens):
    if not tokens:
        return 0.0
    crossed = 0
    for token in tokens:
        box = grid._inset(token.box)
        row, col = spec.cell_at(round(token.box.center_x), round(token.box.center_y))
        h_hit = any(
            box.top < val < box.bottom
            and not any(m.top < idx < m.bottom and m.left <= col < m.right for m in spec.merges)
            for idx, val in enumerate(spec.horizontal_lines[1:-1], start=1)
        )
        v_hit = any(
            box.left < val < box.right
            and (not token.pdf_text or any(left < val < right for _, left, right in token.chars))
            and not any(m.left < idx < m.right and m.top <= row < m.bottom for m in spec.merges)
            for idx, val in enumerate(spec.vertical_lines[1:-1], start=1)
        )
        crossed += h_hit or v_hit
    return crossed / len(tokens)


def _naive_whitespace_support(spec, tokens):
    internal = spec.row_count - 1 + spec.column_count - 1
    if internal <= 0 or not tokens:
        return 0.0
    boxes = [grid._inset(token.box) for token in tokens]
    supported = (
        sum(not any(b.top < v < b.bottom for b in boxes) for v in spec.horizontal_lines[1:-1])
        + sum(not any(b.left < v < b.right for b in boxes) for v in spec.vertical_lines[1:-1])
    )
    return supported / internal


def test_8pt_zero_size_glyph_reads_directly_without_ocr_fallback(qapp, tmp_path, monkeypatch):
    # 使用原始 PDF Type1 文字指令避免 Windows 离屏环境下 QPdfWriter 只写字形轮廓。
    pdf_path = tmp_path / "dense_small_55r.pdf"
    xs = [30.25 + c * 66.0 for c in range(9)]
    ys = [800.75 - r * 13.25 for r in range(57)]
    parts = ["0.5 w "]
    for y in ys:
        parts.append(f"{xs[0]:.2f} {y:.2f} m {xs[-1]:.2f} {y:.2f} l S ")
    for x in xs:
        parts.append(f"{x:.2f} {ys[-1]:.2f} m {x:.2f} {ys[0]:.2f} l S ")
    headers = ("Account", "Code", "Dept", "Debit", "Credit", "Tax", "Net", "Balance")
    for c, label in enumerate(headers):
        parts.append(f"BT /F 7.5 Tf {xs[c] + 3:.2f} {ys[1] + 3:.2f} Td ({label}) Tj ET ")
    for r in range(55):
        ty = ys[r + 2] + 3.0
        row_vals = (
            f"Item{r:03d}",
            f"00{r:04d}",
            f"D{r % 7 + 1}",
            *(f"{1234.56 + r * 1.13 + c * 7.25:,.2f}" for c in range(5)),
        )
        for c, value in enumerate(row_vals):
            parts.append(f"BT /F 7.5 Tf {xs[c] + 3:.2f} {ty:.2f} Td ({value}) Tj ET ")
    _write_raw_pdf(pdf_path, ["".join(parts)])

    monkeypatch.setattr(OCREngine, "recognize_image", Mock(side_effect=AssertionError("小字号矢量页不应回退 OCR")))
    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    source = page.pdf_source()
    assert source is not None
    # 确认样本在跨平台 PDFium 下真实触发了 0x0 小数点字框。
    doc_check = QPdfDocument(None)
    assert doc_check.load(str(pdf_path)) == QPdfDocument.Error.None_
    boxes = pdf_text._page_boxes(str(pdf_path), 0, source[2], doc_check.pagePointSize(0))
    doc_check.close()
    assert boxes and any(b.width() == 0 and b.height() == 0 for b in boxes.values())

    image = page.render()
    results = pdf_text.read_pdf_text(*source, image)
    page.source.close()

    assert results is not None and len(results) == 56 * 8
    assert all(item.pdf_text for item in results)
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analysis.analyze(image, results, structure_recognizer=model)
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert (doc.grid.row_count, doc.grid.column_count) == (56, 8)
    assert doc.rows[1][0] == "Item000"
    assert doc.rows[1][1] == "000000"
    assert doc.rows[1][3] == "1,234.56"
    assert doc.rows[-1][1] == "000054"


@pytest.mark.parametrize("text, target_idx, rect, accepted", [
    ("1.5", 1, QRectF(50.0, 40.0, 0.0, 0.0), True),
    ("1-5", 1, QRectF(50.0, 40.0, 0.0, 0.0), True),
    (".", 0, QRectF(50.0, 40.0, 0.0, 0.0), False),
    ("195", 1, QRectF(50.0, 40.0, 0.0, 0.0), False),
    ("1.5", 1, QRectF(0.0, 0.0, 0.0, 0.0), False),
    ("1.5", 1, QRectF(-0.5, 40.0, 0.0, 0.0), False),
    ("1.5", 1, QRectF(100.0, 40.0, 0.0, 0.0), False),
    ("1.5", 1, QRectF(50.0, -0.5, 0.0, 0.0), False),
    ("1.5", 1, QRectF(50.0, 100.0, 0.0, 0.0), False),
    ("1.5", 1, QRectF(50.0, 40.0, -4.0, -8.0), False),
])
def test_zero_size_glyph_boundary_and_inversion_filtering(monkeypatch, text, target_idx, rect, accepted):
    monkeypatch.setattr(pdf_text, "_page_boxes", lambda *args: None)
    pdf, selection = Mock(), Mock()
    pdf.pagePointSize.return_value = QSizeF(100.0, 100.0)
    selection.text.return_value = text
    selection.bounds.return_value = []

    def get_part(_index, pos, _length):
        part = Mock()
        part.text.return_value = text[pos]
        if pos == target_idx:
            part.boundingRectangle.return_value = rect
        else:
            part.boundingRectangle.return_value = QRectF(42.0 + pos * 8.0, 32.0, 6.0, 10.0)
        return part

    pdf.getSelectionAtIndex.side_effect = get_part
    image = QImage(200, 200, QImage.Format_RGB32)

    glyphs = pdf_text._glyphs(pdf, 0, selection, image, "synthetic.pdf")
    if accepted:
        assert len(glyphs) == len(text)
        ch, box, pos = glyphs[target_idx]
        assert ch == text[target_idx] and pos == target_idx and box.width() > 0 and box.height() > 0
    else:
        assert glyphs == ()


def test_tiny_isolated_hidden_digit_on_rule_returns_none(qapp, tmp_path):
    pdf_path = tmp_path / "hidden_01pt_digit.pdf"
    _write_raw_pdf(pdf_path, ["BT /F 0.1 Tf 50 720 Td 3 Tr (9) Tj ET 0 g 40 720 480 1 re f"])
    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    assert pdf_text.read_pdf_text(*page.pdf_source(), image) is None
    page.source.close()


def _naive_trusted_text(gray, glyphs):
    rows = np.zeros(gray.shape[0], dtype=bool)
    boxes = [box.toAlignedRect() for _, box, _ in glyphs]
    active = []
    for box in sorted(boxes, key=QRect.top):
        x, y, w, h = box.getRect()
        glyph = gray[y:y + h, x:x + w]
        pad = max(2, h // 8)
        patch = gray[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
        if np.ptp(glyph) < 6 or patch.sum() - glyph.sum() < 150 * (patch.size - glyph.size):
            rows[y:y + h] = True
        active = [other for other in active if other.bottom() >= y]
        for other in active:
            overlap = box.intersected(other)
            if (overlap.width() > .35 * min(w, other.width())
                    and overlap.height() > .4 * min(h, other.height())):
                rows[other.top():max(y + h, other.bottom() + 1)] = True
        active.append(box)
    visible = [glyph for glyph, box in zip(glyphs, boxes) if not rows[box.top():box.bottom() + 1].any()]
    return visible, rows


def test_invisible_minus_with_vector_dash_and_tj_kerning_preserves_negative_amount(qapp, tmp_path):
    # 覆盖 [-150 (123456)] TJ 字距偏移与 (123.45) Tj 小数两种不可见负号 + 矢量短横场景，
    # 确认 1D 行级回退严格还原 -123456 与 -123.45，绝不变正、绝不拼出双小数点。
    stream = (
        "0.5 w "
        "40 630 240 120 re S "
        "40 660 m 280 660 l S 40 690 m 280 690 l S 40 720 m 280 720 l S "
        "160 630 m 160 750 l S "
        "BT /F 14 Tf 50 730 Td (Item) Tj 120 0 Td (Amount) Tj ET "
        "BT /F 14 Tf 50 700 Td (Row1) Tj 120 0 Td (100000) Tj ET "
        "BT /F 14 Tf 50 670 Td (Row2) Tj ET "
        "BT /F 14 Tf 170 670 Td 3 Tr (-) Tj 0 Tr [-150 (123456)] TJ ET "
        "0 g 170 675.5 4.5 1 re f "
        "BT /F 14 Tf 50 640 Td (Row3) Tj ET "
        "BT /F 14 Tf 170 640 Td 3 Tr (-) Tj 0 Tr (123.45) Tj ET "
        "0 g 170 645.5 4.5 1 re f"
    )
    pdf_path = tmp_path / "invisible_minus_e2e.pdf"
    _write_raw_pdf(pdf_path, [stream])
    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    engine = OCREngine()
    results = pdf_text.read_pdf_text(*page.pdf_source(), image, recognizer=engine)
    page.source.close()

    assert results is not None
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analysis.analyze(image, results, structure_recognizer=model)
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert doc.rows == (
        ("Item", "Amount"),
        ("Row1", "100000"),
        ("Row2", "-123456"),
        ("Row3", "-123.45"),
    )


def test_clipped_amount_31pt_never_silently_truncates_as_pdf_text(qapp, tmp_path):
    # 31pt 裁宽把 1234.56 末尾截断时，1D 行级隔离必须交由局部 OCR，绝不能静默以 pdf_text=True 输出 1234。
    stream = (
        "0.5 w "
        "40 660 240 90 re S "
        "40 690 m 280 690 l S 40 720 m 280 720 l S "
        "160 660 m 160 750 l S "
        "BT /F 12 Tf 50 730 Td (Item) Tj 120 0 Td (Amount) Tj ET "
        "BT /F 12 Tf 50 700 Td (Row1) Tj 120 0 Td (9876.54) Tj ET "
        "BT /F 12 Tf 50 670 Td (Row2) Tj ET "
        "q 168 662 31 24 re W n BT /F 12 Tf 170 670 Td (1234.56) Tj ET Q"
    )
    pdf_path = tmp_path / "clipped_amount_31pt.pdf"
    _write_raw_pdf(pdf_path, [stream])
    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    engine = OCREngine()
    with patch.object(engine, "recognize_image", wraps=engine.recognize_image) as spy:
        results = pdf_text.read_pdf_text(*page.pdf_source(), image, recognizer=engine)
    page.source.close()

    assert results is not None
    assert spy.call_count >= 1
    assert not any(r.pdf_text and r.text == "1234" for r in results)
    assert any(r.pdf_text and r.text == "9876.54" for r in results)


def test_trusted_text_integral_and_overlap_equivalence():
    gray = np.full((600, 1200), 255, dtype=np.uint8)
    glyphs = []
    # 正常黑字
    for i in range(20):
        x = 20 + i * 24
        cv2.putText(gray, "8", (x, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
        glyphs.append(("8", QRectF(x, 40, 14, 20), i))
    # 空白裁切字（ptp == 0, 亮底）
    glyphs.append(("x", QRectF(600, 40, 14, 20), 20))
    # 独立干净行
    for i in range(10):
        x = 20 + i * 24
        cv2.putText(gray, "5", (x, 108), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
        glyphs.append(("5", QRectF(x, 90, 14, 20), 21 + i))
    # 深底反白字（暗底）
    gray[150:185, 40:140] = 20
    cv2.putText(gray, "R", (60, 175), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 2)
    glyphs.append(("R", QRectF(60, 158, 14, 20), 31))
    # 同行远列字（1D 策略应同批隔离，与基线严格一致）
    cv2.putText(gray, "9", (400, 175), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    glyphs.append(("9", QRectF(400, 158, 14, 20), 32))
    # 重叠双字
    cv2.putText(gray, "A", (60, 245), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    glyphs.append(("A", QRectF(60, 228, 16, 20), 33))
    glyphs.append(("B", QRectF(64, 230, 16, 20), 34))
    # 随机补充多行跨桶宽字与紧邻字（行间留白），检验与基线逐行严格等价
    rng = Random(2026)
    pos = 35
    for row_y in range(280, 560, 32):
        for _ in range(16):
            x = rng.randrange(10, 1140)
            w = rng.randrange(6, 42)
            if pos % 5 != 0:
                gray[row_y + 2:row_y + 18, x + 2:x + w - 2] = 0
            glyphs.append(("k", QRectF(x, row_y, w, 20), pos))
            pos += 1

    expected_visible, expected_rows = _naive_trusted_text(gray, glyphs)
    actual_visible, actual_rows = pdf_text._trusted_text(gray, glyphs)
    assert actual_visible == expected_visible
    assert np.array_equal(actual_rows, expected_rows)

    # 细负号仅占行中段时，单轮按同基线已隐藏字形整高补齐，低位小数点不漏网且不波及下一行。
    thin_gray = np.full((200, 300), 255, dtype=np.uint8)
    for x in (40, 56, 76):
        cv2.putText(thin_gray, "8", (x, 78), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    thin_gray[76:80, 70:74] = 0
    cv2.putText(thin_gray, "9", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    thin_glyphs = [
        ("-", QRectF(26, 68, 10, 3), 0),
        ("1", QRectF(40, 56, 14, 24), 1),
        ("2", QRectF(56, 56, 14, 24), 2),
        (".", QRectF(70, 76, 4, 4), 3),
        ("3", QRectF(76, 56, 14, 24), 4),
        ("9", QRectF(40, 118, 14, 24), 5),
    ]
    vis_thin, rows_thin = pdf_text._trusted_text(thin_gray, thin_glyphs)
    assert [ch for ch, _, _ in vis_thin] == ["9"]
    assert not rows_thin[118:142].any()


def test_stacked_broken_upper_table_above_ruled_lower_table_not_dropped():
    pixels = np.full((1200, 1000, 3), 255, np.uint8)
    xs = (200, 350, 500)
    # 上 2x2 表（y=100，行距 32，三条竖线在 y=117、145 各断 3px）
    for y in (100, 132, 164):
        pixels[y:y + 2, 200:502] = 0
    for x in xs:
        pixels[100:166, x:x + 2] = 0
        pixels[117:120, x:x + 2] = 255
        pixels[145:148, x:x + 2] = 255
    # 下 6x2 表（y=200，行距 32）
    for y in range(200, 200 + 6 * 32 + 1, 32):
        pixels[y:y + 2, 200:502] = 0
    for x in xs:
        pixels[200:200 + 6 * 32 + 2, x:x + 2] = 0
    tokens = []
    for r in range(2):
        y = 108 + r * 32
        for c in range(2):
            tokens.append(Token(f"U{r}{c}", 0.99, Rect(xs[c] + 15, y, xs[c] + 125, y + 18)))
    for r in range(6):
        y = 208 + r * 32
        for c in range(2):
            tokens.append(Token(f"L{r}{c}", 0.99, Rect(xs[c] + 15, y, xs[c] + 125, y + 18)))
    tokens = tuple(tokens)

    regions = analysis.document_regions(pixels, tokens)
    assert len(regions) == 2
    image = QImage(pixels.data, 1000, 1200, pixels.strides[0], QImage.Format_BGR888).copy()
    model = Mock()
    model.suggest_grid.return_value = None
    _, tables = analysis.analyze(image, tokens=tokens, structure_recognizer=model)
    assert len(tables) == 2
    assert sum(len(t.tokens) for t in tables) == 16
    assert [(t.suggestion.selected.grid.row_count, t.suggestion.selected.grid.column_count)
            for t in tables] == [(2, 2), (6, 2)]


def test_borderless_45r_merges_aligned_candidates_and_caps_rule_masks():
    h, w = 2339, 1654
    pixels = np.full((h, w, 3), 255, np.uint8)
    pixels[140:143, 80:1574] = 0
    pixels[188:190, 80:1574] = 0
    pixels[2060:2063, 80:1574] = 0
    xs = (90, 340, 620, 900, 1180, 1400)
    tokens = tuple(
        Token(f"V{r}_{c}", 0.99, Rect(x, 152 + r * 42, x + 90, 174 + r * 42))
        for r in range(45) for c, x in enumerate(xs)
    )
    assert len(candidates._aligned(tokens)) == 1
    with patch.object(grid, "rule_masks", wraps=grid.rule_masks) as rule_mock:
        regions = analysis.document_regions(pixels, tokens)
    assert regions == []
    assert rule_mock.call_count <= 2


def test_scan_marks_and_local_divider_reuse_crop_rules_and_ink():
    # 30 行扫描有线表：行高 < 形态学核长，同时触发 _scan_marks 与 _has_local_divider。
    pixels = np.full((1720, 700, 3), 255, np.uint8)
    for y in range(40, 1661, 54):
        pixels[y:y + 2, 40:641] = 0
    for x in range(40, 641, 200):
        pixels[40:1661, x:x + 2] = 0
    tokens = tuple(
        Token("1" if c == 0 else "12345", 0.99, Rect(60 + c * 200, 56 + r * 54, 140 + c * 200, 76 + r * 54),
              source=SourceSpan(f"t-{r}-{c}", 0, 1 if c == 0 else 5))
        for r in range(30) for c in range(3)
    )
    image = QImage(pixels.data, 700, 1720, pixels.strides[0], QImage.Format_BGR888).copy()
    model = Mock()
    model.suggest_grid.return_value = None
    with (patch.object(grid, "rule_masks", wraps=grid.rule_masks) as rule_mock,
          patch.object(grid, "_rule_ink", wraps=grid._rule_ink) as ink_mock):
        _, (table,) = analysis.analyze(image, tokens=tokens, structure_recognizer=model)
    assert table.suggestion.selected.grid.row_count == 30
    assert rule_mock.call_count == 2
    assert ink_mock.call_count == 2


def test_bisect_crossing_ratio_and_whitespace_support_match_linear():
    rng = Random(2026)
    w, h = 1600, 2600
    h_lines = tuple(range(0, h + 1, 26))[:101]
    if h_lines[-1] != h:
        h_lines = (*h_lines[:-1], h)
    v_lines = tuple(round(i * w / 12) for i in range(13))
    merges = tuple(CellMerge(r * 5, 0, r * 5 + 1, 2) for r in range(20))
    spec = GridSpec(h_lines, v_lines, merges)

    for pdf_mode in (False, True):
        tokens = []
        for _ in range(400):
            x0 = rng.randrange(-10, w - 20)
            y0 = rng.randrange(-10, h - 10)
            tw = rng.randrange(4, 180)
            th = rng.randrange(4, 48)
            chars = tuple((str(i % 10), x0 + i * 6, x0 + (i + 1) * 6) for i in range(max(1, tw // 6)))
            tokens.append(Token("1234", 0.99, Rect(x0, y0, x0 + tw, y0 + th), chars=chars, pdf_text=pdf_mode))
        insets = tuple(grid._inset(t.box) for t in tokens)
        assert grid._crossing_ratio(spec, tokens) == _naive_crossing_ratio(spec, tokens)
        assert grid._crossing_ratio(spec, tokens, insets=insets) == _naive_crossing_ratio(spec, tokens)
        assert grid._whitespace_support(spec, tokens) == _naive_whitespace_support(spec, tokens)
        assert grid._whitespace_support(spec, tokens, insets=insets) == _naive_whitespace_support(spec, tokens)

    # 100x12 密表打分耗时门禁（宽松上限适配慢速 CI runner，本地 ~1 ms）。
    dense = tuple(
        Token(f"{r}.{c}", 0.99, Rect(v_lines[c] + 10, h_lines[r] + 5, v_lines[c] + 70, h_lines[r] + 21), pdf_text=True)
        for r in range(100) for c in range(12)
    )
    insets = tuple(grid._inset(t.box) for t in dense)
    t0 = time.perf_counter_ns()
    assert grid._crossing_ratio(spec, dense, insets=insets) == 0.0
    assert grid._whitespace_support(spec, dense, insets=insets) == 1.0
    elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
    assert elapsed_ms < 50, f"100x12 密表 bisect 打分耗时异常：{elapsed_ms:.2f} ms"


def test_slanet_silences_ort_warning_storm():
    code = (
        "import numpy as np; from table.slanet import SlanetPlus; "
        "img = np.full((240, 360, 3), 255, np.uint8); "
        "img[20:220:50, 20:340] = 0; img[20:220, 20:340:80] = 0; "
        "SlanetPlus().structure(img)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "VerifyOutputSizes" not in proc.stderr
    assert "MergeShapeInfo" not in proc.stderr


def test_can_skip_structure_allows_pdf_graze_but_never_skips_deep_cross_or_merge():
    h_lines = (0, 40, 80, 120, 160, 200, 240, 280, 320, 360, 400)
    v_lines = (0, 100, 200, 300, 400, 500, 600)
    spec = GridSpec(h_lines, v_lines)
    rules = grid.RuleEvidence(
        horizontal_lines=tuple(grid.RuleLine(y, 1.0, 0, 600) for y in h_lines),
        vertical_lines=tuple(grid.RuleLine(x, 1.0, 0, 400) for x in v_lines),
        strong=True,
        image_width=600,
        image_height=400,
        local_divider=False,
    )
    cand = grid.Candidate(spec, grid.RULES, 0.95)
    base_tokens = [
        Token("12.34", 1.0, Rect(v_lines[c] + 10, h_lines[r] + 8, v_lines[c] + 60, h_lines[r] + 28),
              chars=tuple((ch, v_lines[c] + 10 + i * 10, v_lines[c] + 20 + i * 10) for i, ch in enumerate("12.34")),
              pdf_text=True)
        for r in range(10) for c in range(6)
    ]

    # 1) 1 个 PDF 框下沿仅擦线 1px（<= 2% 且非深跨）→ 允许跳过 SLANet。
    grazed = list(base_tokens)
    grazed[0] = Token("12.34", 1.0, Rect(10, 18, 60, 43), chars=base_tokens[0].chars, pdf_text=True)
    assert 0 < grid._crossing_ratio(spec, grazed) <= 0.02
    assert grid.can_skip_structure(cand, grazed, rules)

    # 2) 1 个 PDF 框深跨竖线（如跨列合并标题，两侧延伸 > 2px）→ 绝不跳过 SLANet！
    deep_v = list(base_tokens)
    deep_v[0] = Token("HEADER", 1.0, Rect(75, 8, 125, 28),
                      chars=tuple((ch, 75 + i * 8, 83 + i * 8) for i, ch in enumerate("HEADER")),
                      pdf_text=True)
    assert grid.can_skip_structure(cand, deep_v, rules) is False

    # 3) 1 个 PDF 框深跨横线（跨行合并格）→ 绝不跳过 SLANet！
    deep_h = list(base_tokens)
    deep_h[0] = Token("SPAN", 1.0, Rect(10, 26, 60, 56), chars=base_tokens[0].chars, pdf_text=True)
    assert grid.can_skip_structure(cand, deep_h, rules) is False

    # 4) OCR 扫描件只要有擦线就不跳过（保持原行为）。
    ocr_grazed = [Token(t.text, t.score, t.box, t.chars, pdf_text=False) for t in grazed]
    assert grid.can_skip_structure(cand, ocr_grazed, rules) is False
