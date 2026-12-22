"""表格识别的页面来源：截图/贴图是一张现成图，识别文档是图片文件或 PDF 的每一页。

文件页不常驻图像：分析和翻页时再从文件渲染，几十页的扫描件也不会占满内存。
"""

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
from uuid import uuid4

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QTransform
from PySide6.QtPdf import QPdfDocument

from ocr import remove_stamps, stamp_regions
from styles import tokens as T
from .deskew import detect_skew, straighten
from .pdf_text import is_scan

# 扫描件 OCR 的常用分辨率；再高检测会先缩小，只是更慢。
PDF_DPI = 200
IMAGE_PATTERNS = "*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp"
FILE_SUFFIXES = {".pdf", *(pattern[1:] for pattern in IMAGE_PATTERNS.split())}
OPEN_FILTER = f"文档 (*.pdf {IMAGE_PATTERNS});;PDF (*.pdf);;图片 ({IMAGE_PATTERNS})"
_PDF_ERRORS = {
    QPdfDocument.Error.IncorrectPassword: "该 PDF 已加密，暂不支持打开",
    QPdfDocument.Error.UnsupportedSecurityScheme: "该 PDF 的加密方式暂不支持",
    QPdfDocument.Error.InvalidFileFormat: "文件损坏或不是有效的 PDF",
    QPdfDocument.Error.FileNotFound: "文件不存在",
}


@dataclass(kw_only=True)
class _Page:
    page_id: str = field(default_factory=lambda: uuid4().hex, init=False, compare=False)
    rotation: int = 0
    correction: float = 0.
    stamp_removal: bool = False

    # None 表示还未检查。保留空元组以区分未命中与用户之后主动关闭。
    stamp_areas: tuple[QRect, ...] | None = field(default=None, init=False)
    source_to_render: QTransform = field(default_factory=QTransform, init=False, compare=False)

    def prepare(self, image):
        if self.stamp_areas is not None:
            return
        self.stamp_areas = ()
        if self.rotation or self.correction or self.stamp_removal or not self._is_scan():
            return
        self.stamp_areas = stamp_regions(image)
        self.stamp_removal = bool(self.stamp_areas)
        self.correction = detect_skew(image, automatic=True)
        if self.correction or self.stamp_removal:
            self.results = None

    def render(self):
        # 始终从原始像素计算，避免翻页、连续旋转或还原纠偏时累积插值损失。
        image = self._original()
        self.prepare(image)
        source = image.size()
        if self.stamp_removal:
            image = remove_stamps(image, self.stamp_areas or None)
        if self.rotation:
            image = image.transformed(QTransform().rotate(self.rotation))
        if self.correction:
            image = straighten(image, self.correction)
        # 以物理像素边界为坐标。两步旋转都保持画布中心，OpenCV 正角与 Qt 方向相反。
        # OCR 框和表格框已在渲染坐标系内，只有映回未处理底图时才需要逆变换。
        self.source_to_render = (QTransform().translate(image.width() / 2, image.height() / 2)
                                 .rotate(self.rotation - self.correction)
                                 .translate(-source.width() / 2, -source.height() / 2))
        return image


@dataclass
class ImagePage(_Page):
    """截图或贴图：results 为同图已有的 OCR 结果，可省一次识别。"""
    image: QImage
    results: object = None
    label: str = ""

    def _is_scan(self):
        return True

    def _original(self):
        return self.image


@dataclass
class FilePage(_Page):
    source: object  # QPdfDocument 或图片路径
    index: int
    label: str
    path: str  # PDF 句柄不保留可查询的文件名，最近记录只收已通过校验的文件。
    results: object = None  # 仅缓存文字证据，不常驻 PDF 页面的像素

    def _is_scan(self):
        return not isinstance(self.source, QPdfDocument) or (
            self.pdf_source() is None and is_scan(self.path, self.index))

    def pdf_source(self):
        # 变换后字形已经不在 PDF 原坐标上，不能沿用旧框。
        if isinstance(self.source, QPdfDocument) and not self.rotation and not self.correction and not self.stamp_removal:
            text = self.source.getAllText(self.index).text()
            if text.strip():
                return self.path, self.index, text
        return None

    def _original(self):
        if isinstance(self.source, QPdfDocument):
            size = self.source.pagePointSize(self.index) * PDF_DPI / 72
            rendered = self.source.render(self.index, size.toSize())
            # PDFium 只画页面内容，空白处是透明的；按白纸合成，识别和显示都不受影响。
            image = QImage(rendered.size(), QImage.Format_RGB32)
            image.fill(QColor(T.PAPER_BACKGROUND))
            painter = QPainter(image)
            painter.drawImage(0, 0, rendered)
            painter.end()
            return image
        reader = QImageReader(self.source)
        # 手机拍的扫描件常带 EXIF 方向，不转正会整页横着识别。
        reader.setAutoTransform(True)
        if self.index:
            reader.jumpToImage(self.index)
        image = reader.read()
        if image.isNull():
            raise ValueError("无法读取图片，请检查文件是否完整。") from ValueError(reader.errorString())
        image.setDevicePixelRatio(1)
        return image


def _natural_key(path):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", Path(path).name)]


def collect_pages(paths, owner):
    """返回 (页面, 跳过的文件说明)。PDF 句柄挂在 owner 上，随窗口释放。"""
    pages, problems = [], []
    # 按文件名自然排序：扫描仪导出的 2.jpg 排在 10.jpg 前面。
    paths = sorted(paths, key=_natural_key)
    for path in paths:
        name = Path(path).name
        suffix = Path(path).suffix.lower()
        if suffix not in FILE_SUFFIXES:
            problems.append(f"{name}：仅支持图片或 PDF 文件。")
            continue
        if suffix == ".pdf":
            pdf = QPdfDocument(owner)
            error = pdf.load(path)
            if error != QPdfDocument.Error.None_ or not pdf.pageCount():
                pdf.close()
                pdf.deleteLater()
                problems.append(f"{name}：{_PDF_ERRORS.get(error, '没有可识别的页面')}")
                continue
            pages += [FilePage(pdf, index, f"{name} 第 {index + 1} 页", path) for index in range(pdf.pageCount())]
            continue
        reader = QImageReader(path)
        # canRead 只看文件头，截断图片的解码失败必须在切换窗口内容前发现。
        count = max(1, reader.imageCount()) if reader.canRead() else 0
        if not count or reader.read().isNull():
            logging.warning("无法读取图片 %s：%s", name, reader.errorString())
            problems.append(f"{name}：无法读取图片，请检查文件是否完整。")
            continue
        # 多页 TIFF 是扫描仪常见输出，每一帧当一页。
        pages += [FilePage(path, index, name if count == 1 else f"{name} 第 {index + 1} 页", path)
                  for index in range(count)]
    return pages, problems
