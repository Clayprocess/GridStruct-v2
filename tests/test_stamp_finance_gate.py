"""自动去章：固定合成样本，分开验证真实读档的金额和压缩前标注的保护层。

金额图在扁椭圆内绘制近色负数，gap 表示压缩前的空白像素数；双环表来自
benchmark_font_tables 的合成图。保留原始编码，不随字体和编码器变化重绘。
"""

from hashlib import sha256
import json
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtGui import QImage

from ocr import OCREngine, controller
from table.analysis import image_to_bgr
from table.pages import FilePage, ImagePage


FIXTURES = Path(__file__).parent / "fixtures" / "stamp_finance"
HASHES = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
TABLE = ["Code", "Count", "Value", "1024", "315", "246.50", "2036", "420", "357.80",
         "3048", "536", "468.90", "4062", "658", "579.60"]
CASES = {
    "ocr-gap2-95-60-1.jpg": ["-8000.00"],
    "ocr-gap1-85-60-2.jpg": ["-8000.00"],
    "ocr-gap6-75-60-2.jpg": ["-8000.00"],
    "red-ocr-gap2-95-60-1.jpg": ["-8000.00"],
    "ruled-0.png": ["-800.00"],
    "center-0.png": ["-8000.00"],
    "sign-70-60-95.jpg": None,
    "rule-70-60-0.png": None,
    "table-blue-75.jpg": TABLE,
    "table-blue-0.png": TABLE,
    "table-red-0.png": TABLE,
}


def fixture_path(name):
    path = FIXTURES / name
    assert sha256(path.read_bytes()).hexdigest() == HASHES[name]
    return str(path)


@pytest.mark.parametrize("name", CASES)
def test_real_document_and_quick_ocr(qapp, name):
    path = fixture_path(name)
    image = QImage(path)
    original = image.copy()
    page = FilePage(source=path, index=0, label=name, path=path)
    rendered = page.render()
    engine = OCREngine()
    document = [r.text for r in engine.recognize_image(rendered)]
    worker = controller._Worker()
    delivered = []
    worker.finished.connect(lambda req, results, error: delivered.append(([r.text for r in results], error)))
    request = controller._Request(image, Event(), prepare=lambda im, *_: im)
    # 签字和短线不一定有识别结果，仍要核对真正送给引擎的像素。
    with patch.object(engine, "recognize_image", wraps=engine.recognize_image) as recognize:
        worker.recognize(request)
    assert recognize.call_args.args[0] == rendered
    assert delivered == [(document, "")]
    if CASES[name] is not None:
        assert document == CASES[name]
        assert request.capture == rendered
    assert request.image == image == original
    enabled = page.stamp_removal
    page.stamp_removal = False
    assert page.render() == original
    if enabled:
        page.stamp_removal = True
        assert page.render() == rendered
    assert sha256(Path(path).read_bytes()).hexdigest() == HASHES[name]


@pytest.mark.parametrize("name", CASES)
def test_stamp_layers(qapp, name):
    # JPEG 的 RGB 快照只解码一次，避免不同平台的色度插值掩盖连通域变化。
    image = QImage(fixture_path(name.replace(".jpg", ".rgb.png")))
    before = image_to_bgr(image)
    rendered = ImagePage(image).render()
    after = image_to_bgr(rendered)
    mask = image_to_bgr(QImage(fixture_path(Path(name).stem + ".mask.png")))[:, :, 0]
    if name.startswith("table-"):
        if name.endswith(".jpg"):
            assert [r.text for r in OCREngine().recognize_image(rendered)] == TABLE
        else:
            paper, ink = mask & 32 != 0, mask & 64 != 0
            assert paper.any() and after[paper].min() >= 240
            assert ink.any() and after[ink].max() < 120
        return
    # 掩码按压缩前各层独立绘制，负号单列，不以去章后剩下的深色像素推断。
    for bit, layer in ((4, "负号"), (2, "金额"), (8, "签字"), (16, "表线")):
        selected = mask & bit != 0
        assert np.array_equal(before[selected], after[selected]), layer
