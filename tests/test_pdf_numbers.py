"""PDF 字形在 Qt 取整后的典型几何。所有内容均为合成。"""

from PySide6.QtCore import QRectF

from table.pdf_text import _lines


def test_low_punctuation_and_compatibility_glyphs():
    text = "－１，２３４．５６⽬⽅⾦ﬃ"
    boxes = [(i * 14, 0, 10, 11) for i in range(len(text))]
    boxes[0] = (0, 5, 10, 1)
    boxes[2] = (27, 10, 2, 4)
    boxes[6] = (84, 10, 2, 2)
    # 字符流先写右栏，不能按流序把两栏倒置。连字展开后仍要能逐字分格。
    glyphs = [(ch, QRectF(*box), i) for i, (ch, box) in enumerate(zip(text, boxes))]
    glyphs.extend((ch, QRectF(i * 7 - 80, 0, 6, 11), len(text) + i) for i, ch in enumerate("00092"))
    left, right = _lines(glyphs, text + "00092")
    assert left.text == "00092"
    assert right.text == "-1,234.56目方金ffi"
    assert "".join(ch for ch, _, _ in right.chars) == right.text
    assert all(l < r for _, l, r in right.chars)
    assert sorted(right.chars, key=lambda x: x[1] + x[2]) == list(right.chars)


def test_numeric_stream_order_is_local():
    text = "1,234.56"
    boxes = [(i * 7, 0, 6, 11) for i in range(len(text))]
    boxes[1] = (2, 10, 2, 3)
    boxes[5] = (34, 10, 2, 2)
    glyphs = [(ch, QRectF(*box), i) for i, (ch, box) in enumerate(zip(text, boxes))]
    # 下一行有两笔相邻的数，不能吞掉列缝或越过换行找邻居。
    for i, ch in enumerate("0029"):
        glyphs.append((ch, QRectF(i * 7 + (12 if i >= 2 else 0), 14, 6, 11), i + len(text) + 1))
    assert [r.text for r in _lines(glyphs, text + "\n0029")] == [text, "00", "29"]


def test_pdfium_fragment_breaks_in_fullwidth_numbers():
    text = "０\r\n０\r\n７ ８"
    boxes = [(0, 0), (14, 3), (28, 6), (42, 8)]
    glyphs = [(text[i], QRectF(x, 0, 7, 11), i) for x, i in boxes]
    assert [line.text for line in _lines(glyphs, text)] == ["007 8"]


def test_fullwidth_numbers_do_not_bridge_column_gap():
    text = "００２９"
    glyphs = [(ch, QRectF(x, 0, 6, 11), i) for i, (ch, x) in enumerate(zip(text, (0, 7, 26, 33)))]
    assert [line.text for line in _lines(glyphs, text)] == ["00", "29"]


def test_fullwidth_rounding_after_pdf_coordinate_conversion():
    # 各平台均复测 200 DPI 下两个方向的点到像素比例略有差异的情形。
    glyphs = [("１", QRectF(0, 0, 8, 22.22328), 0),
              ("２", QRectF(30.22521, 0, 14, 22.22328), 1)]
    assert [line.text for line in _lines(glyphs, "１２")] == ["12"]


def test_safe_compatibility_forms_keep_explicit_spaces():
    text = "ＡＢ　﹣１﹐２３４﹒５６\u00a0Ｃ\u202fＤ\u2009Ｅ"
    glyphs = [(ch, QRectF(i * 7, 0, 6, 11), pos)
              for i, (pos, ch) in enumerate((p, c) for p, c in enumerate(text) if not c.isspace())]
    line, = _lines(glyphs, text)
    assert line.text == "AB -1,234.56 C D E"
