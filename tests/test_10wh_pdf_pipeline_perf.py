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
from PySide6.QtGui import QFont, QImage, QPainter, QPdfWriter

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
    pdf_path = tmp_path / "dense_8pt_55r.pdf"
    writer = QPdfWriter(str(pdf_path))
    writer.setResolution(200)
    font = QFont("Helvetica")
    font.setPointSize(8)
    with QPainter(writer) as painter:
        painter.setFont(font)
        xs = [80 + c * 180 for c in range(9)]
        ys = [80 + r * 36 for r in range(57)]
        for y in ys:
            painter.drawLine(xs[0], y, xs[-1], y)
        for x in xs:
            painter.drawLine(x, ys[0], x, ys[-1])
        headers = ("Account", "Code", "Dept", "Debit", "Credit", "Tax", "Net", "Balance")
        for c, label in enumerate(headers):
            painter.drawText(QRect(xs[c] + 6, ys[0] + 4, 168, 28), 0x81, label)
        for r in range(55):
            row_vals = (
                f"Row-{r:03d}",
                f"00{r:04d}",
                f"D{r % 7 + 1}",
                *(f"{1234.56 + r * 1.13 + c * 7.25:,.2f}" for c in range(5)),
            )
            for c, value in enumerate(row_vals):
                painter.drawText(QRect(xs[c] + 6, ys[r + 1] + 4, 168, 28), 0x81, value)
    del writer

    monkeypatch.setattr(OCREngine, "recognize_image", Mock(side_effect=AssertionError("8pt 矢量页不应回退 OCR")))
    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    results = pdf_text.read_pdf_text(*page.pdf_source(), image)
    page.source.close()

    assert results is not None and len(results) == 56 * 8
    assert all(item.pdf_text for item in results)
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analysis.analyze(image, results, structure_recognizer=model)
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert (doc.grid.row_count, doc.grid.column_count) == (56, 8)
    assert doc.rows[1][0] == "Row-000"
    assert doc.rows[1][1] == "000000"
    assert doc.rows[1][3] == "1,234.56"
    assert doc.rows[-1][1] == "000054"


@pytest.mark.parametrize("rect, accepted", [
    (QRectF(50.0, 40.0, 0.0, 0.0), True),
    (QRectF(0.0, 0.0, 0.0, 0.0), False),
    (QRectF(-0.5, 40.0, 0.0, 0.0), False),
    (QRectF(100.0, 40.0, 0.0, 0.0), False),
    (QRectF(50.0, -0.5, 0.0, 0.0), False),
    (QRectF(50.0, 100.0, 0.0, 0.0), False),
    (QRectF(50.0, 40.0, -4.0, -8.0), False),
])
def test_zero_size_glyph_boundary_and_inversion_filtering(monkeypatch, rect, accepted):
    monkeypatch.setattr(pdf_text, "_page_boxes", lambda *args: None)
    pdf, selection, part = Mock(), Mock(), Mock()
    pdf.pagePointSize.return_value = QSizeF(100.0, 100.0)
    selection.text.return_value = "."
    selection.bounds.return_value = []
    part.text.return_value = "."
    part.boundingRectangle.return_value = rect
    pdf.getSelectionAtIndex.return_value = part
    image = QImage(200, 200, QImage.Format_RGB32)

    glyphs = pdf_text._glyphs(pdf, 0, selection, image, "synthetic.pdf")
    if accepted:
        assert len(glyphs) == 1
        ch, box, pos = glyphs[0]
        assert ch == "." and pos == 0 and box.width() > 0 and box.height() > 0
    else:
        assert glyphs == ()


def test_clipped_column_does_not_taint_right_columns_or_trigger_ocr(qapp, tmp_path, monkeypatch):
    xs = [30 + i * 66 for i in range(9)]
    ys = [800 - i * 18 for i in range(12)]
    parts = ["1.0 w "]
    for y in ys:
        parts.append(f"{xs[0]:.1f} {y:.1f} m {xs[-1]:.1f} {y:.1f} l S ")
    for x in xs:
        parts.append(f"{x:.1f} {ys[-1]:.1f} m {x:.1f} {ys[0]:.1f} l S ")
    headers = ("Account", "Code", "Dept", "Debit", "Credit", "Tax", "Net", "Balance")
    for c, label in enumerate(headers):
        parts.append(f"BT /F 10 Tf {xs[c] + 4:.1f} {ys[1] + 4:.1f} Td ({label}) Tj ET ")
    for r in range(10):
        ty = ys[r + 2] + 4
        if r in (3, 7):
            # 模拟列宽裁切末两字，使 'a'/'l' 落到纯白剪裁区外。
            parts.append(
                f"q {xs[0] + 1:.1f} {ys[r + 2] + 1:.1f} 31.5 14.0 re W n "
                f"BT /F 10 Tf {xs[0] + 4:.1f} {ty:.1f} Td (SubTotal) Tj ET Q "
            )
        else:
            parts.append(f"BT /F 10 Tf {xs[0] + 4:.1f} {ty:.1f} Td (Row-{r:02d}) Tj ET ")
        row_rest = (f"0000{r:02d}", f"D{r + 1}", "-1,234.56", "2,345.67", "345.67", "1,000.00", "9,876.54")
        for c, val in enumerate(row_rest, start=1):
            parts.append(f"BT /F 10 Tf {xs[c] + 4:.1f} {ty:.1f} Td ({val}) Tj ET ")

    pdf_path = tmp_path / "clipped_col0.pdf"
    _write_raw_pdf(pdf_path, ["".join(parts)])
    recognize = Mock(side_effect=AssertionError("列宽裁切空白字符不应触发同行误杀 OCR"))
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)

    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    results = pdf_text.read_pdf_text(*page.pdf_source(), image)
    page.source.close()

    recognize.assert_not_called()
    assert results is not None and all(r.pdf_text for r in results)
    model = Mock()
    model.suggest_grid.return_value = None
    _, (table,) = analysis.analyze(image, results, structure_recognizer=model)
    model.suggest_grid.assert_not_called()
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    assert doc.rows[4] == ("SubTo", "000003", "D4", "-1,234.56", "2,345.67", "345.67", "1,000.00", "9,876.54")
    assert doc.rows[8] == ("SubTo", "000007", "D8", "-1,234.56", "2,345.67", "345.67", "1,000.00", "9,876.54")


def test_2d_dark_redaction_isolates_only_redacted_column(qapp, tmp_path, monkeypatch):
    stream = (
        "0.5 w 40 680 480 60 re S 40 710 m 520 710 l S 200 680 m 200 740 l S 360 680 m 360 740 l S "
        "BT /F 12 Tf 50 720 Td (Item) Tj 160 0 Td (Code) Tj 160 0 Td (Amount) Tj ET "
        "BT /F 12 Tf 50 690 Td (12345678901) Tj ET "
        "0 g 46 684 120 20 re f "
        "0 g BT /F 12 Tf 210 690 Td (000123) Tj 160 0 Td (9,876.54) Tj ET"
    )
    pdf_path = tmp_path / "redacted_col0.pdf"
    _write_raw_pdf(pdf_path, [stream])
    recognize = Mock(return_value=())
    monkeypatch.setattr(OCREngine, "recognize_image", recognize)

    (page,), problems = collect_pages([str(pdf_path)], qapp)
    assert not problems
    image = page.render()
    results = pdf_text.read_pdf_text(*page.pdf_source(), image)
    page.source.close()

    recognize.assert_called_once()
    crop = recognize.call_args.args[0]
    assert crop.width() < image.width() / 2 and crop.height() < image.height() / 3
    texts = [r.text for r in results]
    assert "12345678901" not in texts
    assert "000123" in texts and "9,876.54" in texts
    assert all(r.pdf_text for r in results if r.text in ("000123", "9,876.54"))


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
    # 深底反白字（暗底）
    gray[120:155, 40:140] = 20
    cv2.putText(gray, "R", (60, 145), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 2)
    glyphs.append(("R", QRectF(60, 128, 14, 20), 21))
    # 同行远列干净字（与暗底字同行但隔开列缝，不应被连坐）
    cv2.putText(gray, "9", (400, 145), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    glyphs.append(("9", QRectF(400, 128, 14, 20), 22))
    # 重叠双字
    cv2.putText(gray, "A", (60, 245), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 0, 2)
    glyphs.append(("A", QRectF(60, 228, 16, 20), 23))
    glyphs.append(("B", QRectF(64, 230, 16, 20), 24))

    visible, hidden_boxes = pdf_text._trusted_text(gray, glyphs)
    visible_pos = {pos for _, _, pos in visible}
    assert visible_pos == set(range(20)) | {22}
    assert len(hidden_boxes) == 3  # 暗底 'R' + 重叠 'A'/'B'；纯白裁切 'x' 不进 hidden_boxes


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
