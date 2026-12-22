"""python tools/benchmark_font_tables.py 离线真实字体合成门禁。

按来源逐格与独立答案比较。蓝章的一个存量错误单列，新增错格、结构变化或路由不符即失败。
扫描使用已有的手动去章或纠偏流程。时间只作对照，不用主机速度决定是否通过。
"""

import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPdfWriter, QPen
from PySide6.QtWidgets import QApplication

from ocr import OCRResult
from styles import tokens as T
from table.analysis import _auto_regions, analyze, analyze_region, image_to_bgr
from table.continuation import AmountMeta, PageContext, extract_amount_meta
from table.deskew import detect_skew, straighten
from table.model import CellMerge, Rect
from table.pages import collect_pages
from table.pdf_text import read_pdf_text
from table.review import build_document
from table.slanet import SlanetPlus
from table.stamps import remove_stamps


SOURCES = {
    "print": ("ruled", "plain", "merged", "booktabs"),
    "scan": ("red", "blue", "tilt+8", "tilt-8"),
    "web": ("highlight",),
    "ocr": ("metadata",),
    "pdf": ("native",),
}
ROWS = (("Code", "Count", "Value"), ("1024", "315", "246.50"),
        ("2036", "420", "357.80"), ("3048", "536", "468.90"), ("4062", "658", "579.60"))
INK = QColor(T.LIGHT["foreground"])


def render(kind):
    """固定答案与实绘字框供跨平台路由测试。独立跑分时扫描及截图只交像素给 OCR。"""
    rows = ROWS
    if kind == "merged":
        rows = (("Batch", "", "Value"), *ROWS[1:])
    if kind == "native":
        rows = (("项⽬", "编号", "⾦额"), ("样例", "００７", "－１，２３４．５６"),
                ("测试", "009", "3,751.50"))
    image = QImage(660, 370, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    results = []
    with QPainter(image) as painter:
        _paint(painter, kind, rows, results)
        if kind in ("red", "blue"):
            color = QColor(T.LIGHT["destructive" if kind == "red" else "table_focus"])
            painter.setOpacity(.65)
            painter.setPen(QPen(color, 6))
            painter.drawEllipse(420, 133, 138, 138)
            painter.drawEllipse(432, 145, 114, 114)
    if kind.startswith("tilt"):
        image = straighten(image, float(kind[4:]))
    return image, results, rows


def _paint(painter, kind, rows, results):
    font = QFont("Microsoft YaHei" if sys.platform == "win32" else "PingFang SC")
    font.setPixelSize(24)
    painter.setFont(font)
    painter.setPen(INK)
    if kind == "metadata":
        painter.drawText(30, 39, "币种：人民币单位：万元")
    painter.translate(30, 65)
    width, height = 200, 54
    if kind == "highlight":
        painter.fillRect(0, height, 600, height, QColor(T.LIGHT["pending"]))
        painter.setPen(QPen(QColor(T.LIGHT["table_grid"]), 1))
    if kind != "plain":
        for r in range(len(rows) + 1):
            if kind != "booktabs" or r in (0, 1, len(rows)):
                painter.drawLine(0, r * height, 600, r * height)
        if kind != "booktabs":
            for c in range(4):
                top = height if c == 1 and kind == "merged" else 0
                painter.drawLine(c * width, top, c * width, len(rows) * height)
    painter.setPen(INK)
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text:
                span = 2 if kind == "merged" and r == c == 0 else 1
                cell = QRect(c * width, r * height, span * width, height)
                box = painter.boundingRect(cell, Qt.AlignCenter, text)
                painter.drawText(cell, Qt.AlignCenter, text)
                results.append(OCRResult(box.translated(30, 65), text, .99))
    painter.resetTransform()


class CountModel:
    def __init__(self):
        self.calls = 0

    def suggest_grid(self, image, **kwargs):
        self.calls += 1
        return SlanetPlus().suggest_grid(image, **kwargs)


def structure_times(image, tokens):
    # 只计同一裁区的分格，不把 OCR、找表和冷加载混入结构提速比。
    pixels = image_to_bgr(image)
    ((rect, projected),), source, masks = _auto_regions(pixels, tokens)
    timings = []
    for quick in (False, True):
        times = []
        for _ in range(12):
            start = perf_counter()
            table = analyze_region(pixels, tokens, rect, masks=masks, region_source=source,
                                   projected=projected, quick=quick)
            times.append((perf_counter() - start) * 1000)
        timings.append(median(times[1:]))
        doc = build_document(table.tokens, table.suggestion.selected.grid)
        if not quick:
            reference = doc
        else:
            assert doc.rows == reference.rows and doc.grid.merges == reference.grid.merges
    full, fast = timings
    print(f"  同框结构中位耗时 {full:.2f} → {fast:.2f} ms，{full / fast:.2f}×")


def evaluate(kind, directory):
    image, _, expected = render(kind)
    start = perf_counter()
    results = None
    if kind == "native":
        path = str(directory / "generated.pdf")
        writer = QPdfWriter(path)
        writer.setResolution(200)
        with QPainter(writer) as painter:
            _paint(painter, kind, expected, [])
        del writer
        (page,), _ = collect_pages([path], None)
        image = page.render()
        results = read_pdf_text(*page.pdf_source(), image)
        page.source.close()
        expected = (("项目", "编号", "金额"), ("样例", "007", "-1,234.56"),
                    ("测试", "009", "3,751.50"))
    elif kind in ("red", "blue"):
        image = remove_stamps(image)
    elif kind.startswith("tilt"):
        angle = detect_skew(image)
        assert abs(angle + float(kind[4:])) < .5
        image = straighten(image, angle)
    model = CountModel()
    tokens, (table,) = analyze(image, results, structure_recognizer=model)
    spec = table.suggestion.selected.grid
    doc = build_document(table.tokens, spec)
    elapsed = (perf_counter() - start) * 1000
    if kind == "metadata":
        rect = table.rect
        context = PageContext(doc, tokens, Rect(rect.left(), rect.top(), rect.right(), rect.bottom()),
                              image.height())
        assert extract_amount_meta(context) == AmountMeta("CNY", "万元")
    if kind == "native":
        assert all(t.pdf_text for t in tokens)
    assert spec.merges == ((CellMerge(0, 0, 1, 2),) if kind == "merged" else ())
    if kind in ("merged", "booktabs"):
        assert model.calls == 1
    if kind in ("ruled", "plain"):
        assert model.calls == 0
    assert (spec.row_count, spec.column_count) == (len(expected), len(expected[0]))
    errors = {(r, c) for r, row in enumerate(expected) for c, value in enumerate(row)
              if doc.rows[r][c] != value}
    total = sum(map(len, expected))
    print(f"{kind:12} {spec.row_count}×{spec.column_count} 逐格 {total-len(errors)}/{total}"
          f" SLANet {model.calls} 分析 {elapsed:.1f} ms 错格 {sorted(errors)}")
    if kind in ("ruled", "plain", "merged"):
        structure_times(image, tokens)
    # 原版同图实测蓝章在第三行末列多识别一个字符，仍按错格统计。
    return not errors or (kind == "blue" and errors == {(2, 2)}
                          and doc.rows[2][2] == "T" + expected[2][2])


def main():
    app = QApplication.instance() or QApplication([])
    if sys.platform == "win32":
        for name in ("arial.ttf", "msyh.ttc"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / name))
    failures = []
    with TemporaryDirectory() as directory:
        for source, cases in SOURCES.items():
            print(f"[{source}]")
            for kind in cases:
                if not evaluate(kind, Path(directory)):
                    failures.append(kind)
    if failures:
        raise SystemExit(f"逐格不一致 {failures}")
    app.quit()


if __name__ == "__main__":
    main()
