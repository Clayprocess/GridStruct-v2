"""仅处理当前截图的本地 OCR 证据，不读取或改写用户的复核草稿。"""

import re
import unicodedata

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QGraphicsRectItem

from styles import tokens as T
from .commands import AddMarkCommand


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
    # 字框可能把标签和值合为一行。局部选字时匹配整图，仍覆盖整个证据框，避免按字宽猜测而漏字。
    # 完整英文单词和数字不能在更长的单词、账号中误命中。
    pattern = re.compile(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])")
    return [row.box for row in rows if row is seed or pattern.search(normalized(row.text))]


class RedactionItem(QGraphicsRectItem):
    style_keys = ()

    def __init__(self, rect):
        super().__init__(rect)
        self.setPen(Qt.NoPen)
        self.setBrush(QColor(T.REDACTION_COLOR))
        # 放大镜和手动马赛克都会采样原图，实色遮罩始终压在最上面。
        self.setZValue(1)

    def paint(self, painter, option, widget):
        painter.fillRect(self.rect(), self.brush())
        painter.setPen(QPen(QColor(T.LIGHT["muted_foreground"]), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(self.rect().adjusted(0.5, 0.5, -0.5, -0.5))


def apply_redactions(canvas, boxes):
    scene = canvas.scene()
    existing = {item.rect().getRect() for item in scene.items() if isinstance(item, RedactionItem)}
    rects = (QRectF(box).adjusted(-2, -2, 2, 2).intersected(scene.sceneRect()) for box in boxes)
    additions = {rect.getRect() for rect in rects if not rect.isEmpty()} - existing
    if additions:
        canvas._undo.beginMacro("批量打码")
        for rect in sorted(additions):
            item = RedactionItem(QRectF(*rect))
            scene.addItem(item)
            canvas._undo.push(AddMarkCommand(scene, item, select=False))
        canvas._undo.endMacro()
    return len(additions)
