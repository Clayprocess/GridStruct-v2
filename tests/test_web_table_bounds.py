"""网页表格的合成截图由 QPainter 绘制，固定像素以免系统字体改变断线位置。"""

from pathlib import Path
from threading import Event

import numpy as np
import pytest
from PySide6.QtGui import QImage, QPainter

from ocr import OCREngine
from table import analysis, grid
from table.capture import capture_layout
from table.model import CellMerge, GridSpec, Rect, Token


FIXTURES = Path(__file__).with_name("fixtures")


def _layout(image):
    results = OCREngine().recognize_image(image)
    layout = capture_layout(image, results, Event())
    table, = layout.tables
    assert table.document.source == "ruled"
    return layout, table.document.rows


def test_web_table_wrapped_names_and_header(qapp):
    # 浅黄列边与断开的浅灰横线连通，原始框从名称中间、表头下方开始。
    image = QImage(str(FIXTURES / "web_table.png"))
    raw, = analysis.table_regions(analysis.image_to_bgr(image))
    assert 120 <= raw.left() <= 140 and raw.top() > 32
    layout, rows = _layout(image)
    assert rows[0] == ("Mappin g标识", "机构名称", "机构编号", "对应机构", "对应编号", "币种", "金额", "备注")
    assert len(rows) == 5
    for i, tail in enumerate(("甲分公司", "分公司", "乙分公司", "分公司"), 1):
        assert rows[i] == ("", "星海科技发展股份有限公司" + tail, f"{i:014}", "星辰科技有限公司",
                           f"{i:011}", "人民币", "-123.45", "样例")
    assert len(tuple(layout.page.reading_order())) == 1


@pytest.mark.parametrize("index, labels", [
    (0, ("币种：人民币", "单位：元")),
    (1, ("日期：2026-12-31", "编制单位：甲分公司")),
    (2, ("机构明细汇总表", "续表")),
])
def test_outside_title_metadata_and_adjacent_prose(qapp, index, labels):
    # 三种表外行分别紧邻同一张无顶线表，左侧另有一栏正文。
    sheet = QImage(str(FIXTURES / "web_table_outside.png"))
    image = sheet.copy(0, 80, 700, 200)
    with QPainter(image) as painter:
        painter.drawImage(0, 0, sheet.copy(0, 40 * index, 700, 40))
    layout, rows = _layout(image)
    assert rows == (("甲分公司", "人民币", "123.45"),) * 3
    for text in (*labels, "左侧正文第1段", "左侧正文第2段", "左侧正文第3段"):
        assert text in layout.text


def _token(x, y, width=40, text="明细"):
    return Token(text, 1., Rect(x, y, x + width, y + 16))


def _region(tokens, *, sides=False, barrier=False):
    image = np.full((200, 400, 3), 255, np.uint8)
    image[70:191:40, 70:331] = 0
    image[70:191, 150:251:100] = 0
    if sides:
        image[70:191, 70:331:260] = 0
    if barrier:
        image[62, 70:331] = 0
    ((rect, _),), source, _ = analysis._auto_regions(image, tokens)
    assert source == "ruled"
    return rect


def test_crossing_requires_distinct_rows_and_no_vertical_frame():
    crossing = [_token(x, y) for x in (45, 310) for y in (80, 122)]
    rect = _region(crossing)
    assert (rect.left(), rect.right() + 1) == (43, 352)
    assert _region(crossing, sides=True) == _region([], sides=True)
    assert _region([_token(45, 80), _token(44, 81)]) == _region([])
    assert _region([_token(12, y) for y in (80, 122)]) == _region([])


def test_header_needs_two_columns_without_intervening_text_or_frame():
    data = [_token(x, y) for x in (90, 175) for y in (80, 122)]
    header = [_token(90, 41), _token(175, 41)]
    assert _region(header + data).top() == 39
    assert _region(header + data, sides=True) == _region(data, sides=True)
    assert _region(header + data, barrier=True) == _region(data, barrier=True)
    assert _region(header + [_token(90, 70, 180)] + data) == _region(data)
    narrow = [_token(22, 41, 36)]
    assert _region(narrow + header + data).left() == 20
    assert _region(narrow + header + data + [_token(25, 122, 30)]).left() == _region(data).left()
    for outside in ([_token(90, 41, 160)], [_token(90, 41, 15), _token(110, 41, 15)],
                    [_token(90, 41, text="日期:"), header[1]],
                    [header[0], _token(175, 41, text="（续）")],
                    [_token(90, 21), _token(175, 21), _token(90, 45, 180)]):
        assert _region(outside + data) == _region(data)


def test_crossing_cannot_overlap_another_table():
    image = np.full((200, 500, 3), 255, np.uint8)
    for x in (10, 260):
        image[70:191:40, x:x+210] = 0
        image[70:191, x+60:x+161:100] = 0
    tokens = [_token(200, y, 100) for y in (80, 125)]
    areas, source, _ = analysis._auto_regions(image, tokens)
    assert source == "ruled"
    assert [rect for rect, _ in areas] == analysis.table_regions(image)


@pytest.mark.parametrize("case", ["false_row", "padding", "manual", "merge", "framed", "occupied"])
def test_empty_structure_row(case):
    image = np.full((100, 160, 3), 255, np.uint8)
    image[16:100:42, :] = 0
    if case == "framed":
        image[[2, 98], :] = 0
        image[:, [2, 80, 158]] = 0
    if case == "padding":
        image[2] = 0
        image[16] = 255
    tokens = [_token(x, y) for x in (10, 90) for y in (30, 70)]
    if case == "occupied":
        tokens.append(_token(10, 0))
    merges = (CellMerge(0, 0, 1, 2),) if case == "merge" else ()
    spec = GridSpec((0, 16, 58, 100), (0, 80, 160), merges)
    source = "manual" if case == "manual" else "ruled"
    result = grid.suggest(image, tokens, spec, region_source=source)
    candidate, = [c for c in (result.selected, *result.alternatives) if c.strategy == grid.STRUCTURE]
    assert candidate.grid.row_count == (2 if case in ("false_row", "padding") else 3)
    assert candidate.grid.merges == merges
