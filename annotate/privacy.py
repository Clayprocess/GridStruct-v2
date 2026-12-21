"""仅处理当前截图的本地 OCR 证据，不读取或改写用户的复核草稿。"""

import re
import unicodedata

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPen

from styles import tokens as T
from .commands import AddMarkCommand
from .items import MosaicMarkItem


_SENSITIVE = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\d(?:[-‐‑–—()]?\d){7,}"
    r"|(?:[¥$€£]|人民币|rmb|cny|usd|hkd|金额[:：]?)[:+-]?\d"
    r"|\d[\d,]*(?:\.\d+)?(?:元|块|圆|美元|港币)"
    r"|(?<![\d.])\d[\d,]*\.\d{2}(?![\d.])"
)


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def sensitive(text):
    return bool(_SENSITIVE.search(normalized(text)))


def _matching_ranges(row, pattern, dpr):
    text = unicodedata.normalize("NFKC", row.text).casefold()
    matches = list(pattern.finditer(text))
    if not matches:
        return []
    # OCR 空格没有坐标，全角字符、连字大小写折叠后也可能对应多个字符。
    # 无法对齐时保留整个证据框，不能按平均字宽推算遮罩边界。
    glyphs = [(letter, left, right) for ch, left, right in row.chars for letter in normalized(ch)]
    if "".join(letter for letter, _, _ in glyphs) != normalized(text):
        return [row.box]
    boxes = []
    for match in matches:
        start = len(normalized(text[:match.start()]))
        end = start + len(normalized(match.group()))
        # CTC 首尾字的位置可能向内偏。行端取外沿，行内保留相邻字一侧的三分之一空隙。
        box = QRectF(row.box)
        if start:
            left = glyphs[start][1]
            box.setLeft(min(left, (2 * glyphs[start - 1][2] + left) / 3) / dpr)
        if end < len(glyphs):
            right = glyphs[end - 1][2]
            box.setRight(max(right, (right + 2 * glyphs[end][1]) / 3) / dpr)
        boxes.append(box.toAlignedRect())
    return boxes


def matching_boxes(results, selection, dpr):
    rows = [row for row in results if not row.box.isEmpty() and row.text.strip()]
    if selection is None:
        return [row.box for row in rows if sensitive(row.text)]
    # 取与框选交叠面积最大的文字框，避免蹭到邻行就连带打码。
    def overlap(row):
        part = selection.intersected(QRectF(row.box))
        return part.width() * part.height()

    seed = max(rows, key=overlap, default=None)
    if seed is None or not overlap(seed):
        return []
    key = normalized(seed.text)
    if seed.chars:
        selected = "".join(ch for ch, left, right in seed.chars
                           if selection.left() * dpr <= (left + right) / 2 <= selection.right() * dpr)
        if selected.strip():
            key = normalized(selected)
    # 只容许目标内部出现分组空白，保留标签后的词界，同时排除更长的连续账号。
    value = r"\s*".join(re.escape(ch) for ch in key)
    pattern = re.compile(rf"(?<![a-z0-9]){value}(?![a-z0-9])")
    boxes = []
    for row in rows:
        matches = _matching_ranges(row, pattern, dpr)
        if not matches and row is seed:
            # 框选落在单词内部时，仍要保护用户显式选中的原文。
            boxes.append(row.box)
        boxes.extend(matches)
    return boxes


class RedactionItem(MosaicMarkItem):
    style_keys = ()

    def __init__(self, rect, canvas):
        super().__init__(canvas.styles["mosaic"], canvas.scene_background())
        self.style.mosaic_shape = "rect"
        self.set_rect(rect)
        # 识别框固定在原文上，只允许点击取消。
        self.setFlags(self.GraphicsItemFlag(0))
        self.setZValue(1)

    def paint(self, painter, option, widget):
        painter.save()
        super().paint(painter, option, widget)
        painter.restore()
        if self.style.mosaic_mode == "solid":
            return
        painter.setPen(QPen(QColor(T.LIGHT["muted_foreground"]), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(self.boundingRect().adjusted(0.5, 0.5, -0.5, -0.5))


def apply_redactions(canvas, boxes):
    scene = canvas.scene()
    existing = {item.boundingRect().getRect() for item in scene.items() if isinstance(item, RedactionItem)}
    rects = (QRectF(box).adjusted(-2, -2, 2, 2).intersected(scene.sceneRect()) for box in boxes)
    additions = {rect.getRect() for rect in rects if not rect.isEmpty()} - existing
    if additions:
        canvas._undo.beginMacro("批量打码")
        for rect in sorted(additions):
            item = RedactionItem(QRectF(*rect), canvas)
            scene.addItem(item)
            canvas._undo.push(AddMarkCommand(scene, item, select=False))
        canvas._undo.endMacro()
    return len(additions)
