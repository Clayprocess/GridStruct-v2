"""紧贴文字边缘的窄小裁图 OCR 兜底、坐标逆映射、空白防误识与取消回归测试。"""

import math
import os
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QLinearGradient, QPainter

from ocr import OCRDocument, OCREngine
from ocr.engine import _PriorityGate
from styles import tokens as T


_WIN_LATIN_FAMILY = ""
_WIN_CJK_FAMILY = ""


@pytest.fixture(scope="module", autouse=True)
def _win_offscreen_fonts(qapp):
    """Windows 离屏插件不枚举系统字体；模块结束后卸载，避免污染后续用例的字体度量。"""
    global _WIN_LATIN_FAMILY, _WIN_CJK_FAMILY
    if sys.platform != "win32":
        yield
        return
    fonts_dir = Path(os.environ["WINDIR"]) / "Fonts"
    loaded_ids = []
    for filename, is_cjk in (("arial.ttf", False), ("msyh.ttc", True)):
        font_id = QFontDatabase.addApplicationFont(str(fonts_dir / filename))
        if font_id >= 0:
            loaded_ids.append(font_id)
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                if is_cjk:
                    _WIN_CJK_FAMILY = families[0]
                else:
                    _WIN_LATIN_FAMILY = families[0]
    try:
        yield
    finally:
        for font_id in loaded_ids:
            QFontDatabase.removeApplicationFont(font_id)
        _WIN_LATIN_FAMILY = ""
        _WIN_CJK_FAMILY = ""


def _isolated_engine(mock_engine=None):
    engine = object.__new__(OCREngine)
    engine._engine = mock_engine
    engine._lock = _PriorityGate()
    return engine


def _qimage_to_bgr(image: QImage) -> np.ndarray:
    converted = image.convertToFormat(QImage.Format_BGR888)
    w, h = converted.width(), converted.height()
    rows = np.frombuffer(converted.constBits(), dtype=np.uint8).reshape(h, converted.bytesPerLine())
    return rows[:, :w * 3].reshape(h, w, 3).copy()


def _render_tight_crop(qapp, text: str, *, font_px: int = 15, pad_x: int = 1, pad_y: int = 1,
                       bg: QColor, fg: QColor, extra_left: int = 0, extra_top: int = 0,
                       fixed_size: tuple[int, int] | None = None, dpr: float = 1.0) -> tuple[QImage, tuple[int, int, int, int]]:
    font = QFont()
    if sys.platform == "win32":
        family = _WIN_CJK_FAMILY if any(ord(ch) > 127 for ch in text) else _WIN_LATIN_FAMILY
        if family:
            font.setFamily(family)
    font.setPixelSize(font_px)
    canvas = QImage(640, 120, QImage.Format_RGB32)
    canvas.fill(bg)
    with QPainter(canvas) as painter:
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(QRect(20, 20, 600, 80), Qt.AlignLeft | Qt.AlignVCenter, text)
    arr = _qimage_to_bgr(canvas)
    bg_bgr = arr[0, 0].astype(np.int16)
    diff = np.abs(arr.astype(np.int16) - bg_bgr).max(axis=2)
    ys, xs = np.where(diff > 15)
    assert xs.size > 0 and ys.size > 0
    x0 = max(0, int(xs.min()) - pad_x - extra_left)
    x1 = min(arr.shape[1], int(xs.max()) + 1 + pad_x)
    y0 = max(0, int(ys.min()) - pad_y - extra_top)
    y1 = min(arr.shape[0], int(ys.max()) + 1 + pad_y)
    crop = canvas.copy(x0, y0, x1 - x0, y1 - y0)
    gt = (int(xs.min()) - x0, int(ys.min()) - y0, int(xs.max()) - x0 + 1, int(ys.max()) - y0 + 1)
    if fixed_size is not None:
        fw, fh = fixed_size
        out = QImage(fw, fh, QImage.Format_RGB32)
        out.fill(bg)
        ox = (fw - crop.width()) // 2
        oy = (fh - crop.height()) // 2
        with QPainter(out) as painter:
            painter.drawImage(ox, oy, crop)
        crop = out
        gt = (gt[0] + ox, gt[1] + oy, gt[2] + ox, gt[3] + oy)
    if dpr != 1.0:
        crop.setDevicePixelRatio(dpr)
    return crop, gt


def _assert_geometry_in_bounds(results, image: QImage):
    w, h = image.width(), image.height()
    dpr = image.devicePixelRatio()
    logical_w = math.ceil(w / dpr)
    logical_h = math.ceil(h / dpr)
    for item in results:
        assert len(item.polygon) == 4
        for x, y in item.polygon:
            assert 0.0 <= x <= float(w)
            assert 0.0 <= y <= float(h)
        assert not item.box.isEmpty()
        assert 0 <= item.box.left() and item.box.left() + item.box.width() <= logical_w
        assert 0 <= item.box.top() and item.box.top() + item.box.height() <= logical_h
        for _, left, right in item.chars:
            assert 0.0 <= left < right <= float(w)
    document = OCRDocument(results, image)
    assert OCRDocument.from_payload(document.to_payload(), image).text() == document.text()


@pytest.mark.parametrize("name,text,font_px,pad,theme,fixed_size", [
    ("light_tight_id", "123-45678-9", 15, 1, "light", None),
    ("dark_tight_110x24", "123-45678-9", 16, 2, "dark", (110, 24)),
    ("light_amount", "88,420.50", 15, 1, "light", None),
    ("dark_amount", "88,420.50", 15, 1, "dark", None),
    ("light_zh_code", "科目代码1001", 15, 1, "light", None),
    ("dark_zh_code", "科目代码1001", 15, 1, "dark", None),
    ("light_zh_label", "测试编号A01", 14, 1, "light", None),
    ("muted_gray_bg", "123-45678-9", 14, 1, "muted", None),
])
def test_real_ppocrv6_recovers_tight_single_line_crops(qapp, name, text, font_px, pad, theme, fixed_size):
    palette = T.DARK if theme == "dark" else T.LIGHT
    bg = QColor(palette["muted"] if theme == "muted" else palette["background"])
    fg = QColor(palette["foreground"])
    image, _ = _render_tight_crop(qapp, text, font_px=font_px, pad_x=pad, pad_y=pad,
                                  bg=bg, fg=fg, fixed_size=fixed_size)

    engine = OCREngine()
    engine._ensure()
    # 先确认未做补白兜底时首轮 det 确实漏检，避免测试未走兜底分支而假绿。
    raw = engine._engine(_qimage_to_bgr(image), return_word_box=True, return_single_char_box=True)
    assert raw.boxes is None or len(raw.boxes) == 0, f"{name}: 期望首轮裸 det 返回空以覆盖兜底路径"

    results = engine.recognize_image(image)
    assert results, f"{name}: 兜底识别仍返回空"
    joined = "".join(item.text.replace(" ", "") for item in results)
    assert joined == text, f"{name}: 期望 {text!r}，实际 {joined!r}"
    _assert_geometry_in_bounds(results, image)


def test_real_ppocrv6_inverse_maps_offset_and_hidpi_coordinates(qapp):
    image, gt = _render_tight_crop(
        qapp, "123-45678-9", font_px=15, pad_x=2, pad_y=2,
        bg=QColor(T.DARK["background"]), fg=QColor(T.DARK["foreground"]),
        extra_left=24, extra_top=6, dpr=1.5,
    )
    engine = OCREngine()
    results = engine.recognize_image(image)
    assert len(results) == 1
    assert results[0].text.replace(" ", "") == "123-45678-9"
    _assert_geometry_in_bounds(results, image)
    # 偏移 24px 的文字逆映射后左边界应明显右移，证明坐标按缩放与补白精确回算而非铺满全图。
    poly_left = min(point[0] for point in results[0].polygon)
    assert abs(poly_left - gt[0]) <= 8.0, f"逆映射左边界偏移过大: poly_left={poly_left}, gt={gt}"


def test_real_ppocrv6_blank_and_non_text_small_crops_stay_empty(qapp):
    cases = []
    for color in (QColor(T.LIGHT["background"]), QColor(T.DARK["background"]), QColor(T.LIGHT["muted"]),
                  QColor(Qt.black), QColor(Qt.gray)):
        img = QImage(110, 24, QImage.Format_RGB32)
        img.fill(color)
        cases.append(img)

    # 双色纯色块（与 tools/smoke_check.py::sample 相同构型）
    split = QImage(100, 40, QImage.Format_RGB32)
    split.fill(QColor(T.LIGHT["background"]))
    with QPainter(split) as painter:
        painter.fillRect(0, 0, 50, 40, QColor(T.LIGHT["foreground"]))
    cases.append(split)

    # 低对比度与高对比度渐变
    for c1, c2 in ((QColor(T.LIGHT["muted"]), QColor(T.LIGHT["background"])),
                   (QColor(Qt.black), QColor(Qt.white))):
        grad_img = QImage(110, 24, QImage.Format_RGB32)
        with QPainter(grad_img) as painter:
            grad = QLinearGradient(0, 0, 110, 0)
            grad.setColorAt(0, c1)
            grad.setColorAt(1, c2)
            painter.fillRect(0, 0, 110, 24, grad)
        cases.append(grad_img)

    # 空表格单元格边框与无字进度条色块
    empty_cell = QImage(110, 24, QImage.Format_RGB32)
    empty_cell.fill(QColor(T.LIGHT["background"]))
    with QPainter(empty_cell) as painter:
        painter.setPen(QColor(T.LIGHT["border"]))
        painter.drawRect(0, 0, 109, 23)
    cases.append(empty_cell)

    bar = QImage(110, 24, QImage.Format_RGB32)
    bar.fill(QColor(T.LIGHT["muted"]))
    with QPainter(bar) as painter:
        painter.fillRect(6, 8, 60, 8, QColor(T.LIGHT["accent"]))
    cases.append(bar)

    engine = OCREngine()
    for idx, img in enumerate(cases):
        assert engine.recognize_image(img) == [], f"空白/无字小图样本 #{idx} 出现误识"


def test_cancelled_skips_padded_retry_and_rec_fallback(qapp):
    image, _ = _render_tight_crop(
        qapp, "123-45678-9", font_px=15, pad_x=1, pad_y=1,
        bg=QColor(T.LIGHT["background"]), fg=QColor(T.LIGHT["foreground"]),
    )

    # 1) 首轮推理中取消：不进入补白重检，也不调用 recognize_txt
    cancelled = Event()
    det_calls = 0
    rec_calls = 0

    class MockCancelAfterPass1:
        def __call__(self, arr, **kwargs):
            nonlocal det_calls
            det_calls += 1
            cancelled.set()
            return SimpleNamespace(boxes=None, txts=[], scores=[])

        def recognize_txt(self, crops):
            nonlocal rec_calls
            rec_calls += 1
            return SimpleNamespace(txts=("123-45678-9",), scores=(0.99,))

    engine = _isolated_engine(MockCancelAfterPass1())
    assert engine.recognize_image(image, cancelled=cancelled) == []
    assert det_calls == 1 and rec_calls == 0

    # 2) 补白重检中取消：不进入直走 rec 兜底
    cancelled2 = Event()
    det_calls2 = 0
    rec_calls2 = 0

    class MockCancelAfterPass2:
        def __call__(self, arr, **kwargs):
            nonlocal det_calls2
            det_calls2 += 1
            if det_calls2 == 2:
                cancelled2.set()
            return SimpleNamespace(boxes=None, txts=[], scores=[])

        def recognize_txt(self, crops):
            nonlocal rec_calls2
            rec_calls2 += 1
            return SimpleNamespace(txts=("123-45678-9",), scores=(0.99,))

    engine2 = _isolated_engine(MockCancelAfterPass2())
    assert engine2.recognize_image(image, cancelled=cancelled2) == []
    assert det_calls2 == 2 and rec_calls2 == 0


def test_normal_image_and_large_blank_have_zero_extra_calls(qapp):
    calls = []

    def hit_first(arr, **kwargs):
        calls.append(arr.shape)
        return SimpleNamespace(
            boxes=np.array([[[10, 10], [180, 10], [180, 36], [10, 36]]]),
            txts=["88,420.50"],
            scores=np.array([0.99]),
        )

    normal = QImage(400, 260, QImage.Format_RGB32)
    normal.fill(QColor(T.LIGHT["background"]))
    engine = _isolated_engine(hit_first)
    results = engine.recognize_image(normal)
    assert len(results) == 1 and results[0].text == "88,420.50"
    assert calls == [(260, 400, 3)]

    # 正常大图首轮无结果也不触发小图补白重检
    empty_calls = []

    def empty_infer(arr, **kwargs):
        empty_calls.append(arr.shape)
        return SimpleNamespace(boxes=None, txts=[], scores=[])

    engine_empty = _isolated_engine(empty_infer)
    assert engine_empty.recognize_image(normal) == []
    assert empty_calls == [(260, 400, 3)]

    # 纯白小图首轮空后经对比度拦截，不白跑二次推理
    blank_calls = []
    small_blank = QImage(110, 24, QImage.Format_RGB32)
    small_blank.fill(QColor(T.LIGHT["background"]))
    engine_blank = _isolated_engine(lambda arr, **kw: (blank_calls.append(arr.shape), SimpleNamespace(boxes=None, txts=[], scores=[]))[1])
    assert engine_blank.recognize_image(small_blank) == []
    assert blank_calls == [(24, 110, 3)]


def test_direct_rec_fallback_and_mock_compatibility(qapp):
    text_crop, _ = _render_tight_crop(
        qapp, "测试编号A01", font_px=15, pad_x=1, pad_y=1,
        bg=QColor(T.LIGHT["background"]), fg=QColor(T.LIGHT["foreground"]),
    )

    class MockWithRec:
        def __init__(self, txt, score):
            self.txt = txt
            self.score = score
            self.det_calls = 0
            self.rec_calls = 0

        def __call__(self, arr, **kwargs):
            self.det_calls += 1
            return SimpleNamespace(boxes=None, txts=[], scores=[])

        def recognize_txt(self, crops):
            self.rec_calls += 1
            return SimpleNamespace(txts=(self.txt,), scores=(self.score,))

    # 1) 有效单行文字条经 rec 兜底返回全框坐标
    good = MockWithRec("测试编号A01", 0.96)
    res = _isolated_engine(good).recognize_image(text_crop)
    assert good.det_calls == 2 and good.rec_calls == 1
    assert len(res) == 1 and res[0].text == "测试编号A01"
    _assert_geometry_in_bounds(res, text_crop)

    # 2) 低置信度或纯符号幻觉被门槛拦截
    for txt, score in (("测试编号A01", 0.70), ("_", 0.95), ("---", 0.99)):
        bad = MockWithRec(txt, score)
        assert _isolated_engine(bad).recognize_image(text_crop) == []

    # 3) 双色纯色块不会进入 recognize_txt
    split = QImage(100, 40, QImage.Format_RGB32)
    split.fill(QColor(T.LIGHT["background"]))
    with QPainter(split) as painter:
        painter.fillRect(0, 0, 50, 40, QColor(T.LIGHT["foreground"]))
    split_mock = MockWithRec("123", 0.99)
    assert _isolated_engine(split_mock).recognize_image(split) == []
    assert split_mock.rec_calls == 0

    # 4) 不含 recognize_txt 的函数桩保持兼容，不抛 AttributeError
    plain = _isolated_engine(lambda arr, **kw: SimpleNamespace(boxes=None, txts=[], scores=[]))
    assert plain.recognize_image(text_crop) == []
