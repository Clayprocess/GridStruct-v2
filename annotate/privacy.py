"""仅处理当前截图的本地 OCR 证据，不读取或改写用户的复核草稿。"""

from collections import defaultdict
from dataclasses import replace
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


def _scene_rect(rect, origin, dpr):
    return QRectF((origin.left + rect.left) / dpr, (origin.top + rect.top) / dpr,
                  rect.width / dpr, rect.height / dpr)


def _cell_part(row, token, origin, dpr):
    # SourceSpan 和子框是一对。原框可能横跨多列，即使内容相同也不能按 item_id 合并。
    span = token.source
    if not span.indices and span.start == 0 and span.end == len(row.text):
        return row
    text = "".join(row.text[i] for i in span.indices) if span.indices else row.text[span.start:span.end]
    chars = tuple((ch, left + origin.left, right + origin.left) for ch, left, right in token.chars)
    return replace(row, text=text, box=_scene_rect(token.box, origin, dpr), chars=chars)


def _outside_parts(row, spans, dpr):
    # 表格外框只切有逐字位置的原框。保留表外正文，防止同一行的另一处账号漏遮。
    start = 0
    for end, following in sorted((s.start, s.end) for s in spans) + [(len(row.text), len(row.text))]:
        if start < end and row.text[start:end].strip():
            indices = (i for i, ch in enumerate(row.text) if not ch.isspace())
            chars = tuple(c for i, c in zip(indices, row.chars) if start <= i < end)
            box = QRectF(row.box)
            box.setLeft(chars[0][1] / dpr)
            box.setRight(chars[-1][2] / dpr)
            yield replace(row, text=row.text[start:end], box=box, chars=chars)
        start = following


def _cross_column_matches(row, pieces, dpr):
    # 保留原文空白，避免把「12 8603…」拼成同一账号。兼容字符展开后仍按原文下标取框。
    folded = [unicodedata.normalize("NFKC", ch).casefold() for ch in row.text]
    positions = [i for i, letters in enumerate(folded) for _ in letters]
    cuts = {edge for span, _, _ in pieces for edge in (span.start, span.end)}
    # 原框可能只有部分逐字位置，表内优先沿用分格时已对齐的字框。
    visible = (i for i, ch in enumerate(row.text) if not ch.isspace())
    glyphs = dict(zip(visible, row.chars))
    for span, part, _ in pieces:
        indices = span.indices or range(span.start, span.end)
        glyphs.update(zip((i for i in indices if not row.text[i].isspace()), part.chars))
    for match in _SENSITIVE.finditer("".join(folded)):
        start, last = positions[match.start()], positions[match.end() - 1]
        if not any(start < cut <= last for cut in cuts):
            continue
        box = QRectF(row.box)
        if row.text[:start].strip():
            box.setLeft(glyphs[start][1] / dpr)
        if row.text[last + 1:].strip():
            box.setRight(glyphs[last][2] / dpr)
        # 扩边只能跨过串内的列线，不能越过整串两侧的相邻列。
        bounds = QRectF()
        for span, _, cell in pieces:
            if span.start <= last and start < span.end:
                bounds = bounds.united(cell)
        yield replace(row, box=box, text=match.group(), chars=()), bounds.united(box)


def _units(rows, tables, dpr):
    if not tables:
        for row in rows:
            yield None, (row,), None
        return
    items = {row.item_id: row for row in rows}
    claimed = defaultdict(list)
    split = defaultdict(list)
    for block in tables:
        for span in block.sources:
            claimed[span.item_id].append(span)
        for r, cells in enumerate(block.document.cells):
            for c, cell in enumerate(cells):
                if not cell.tokens:
                    continue
                bounds = _scene_rect(block.document.grid.cell_rect(r, c), block.rect, dpr)
                parts = tuple(_cell_part(items[t.source.item_id], t, block.rect, dpr) for t in cell.tokens)
                for token, part in zip(cell.tokens, parts):
                    if token.split:
                        split[token.source.item_id].append((token.source, part, bounds))
                first = cell.tokens[0].box
                if any(t.box.center_y - first.center_y > .3 * first.height for t in cell.tokens[1:]):
                    # original_text 已按视觉行拼接分格后的切片，不使用复核草稿。
                    yield cell.original_text, parts, bounds
                else:
                    for part in parts:
                        yield None, (part,), bounds
    for row in rows:
        if row.item_id in split:
            for part, bounds in _cross_column_matches(row, split[row.item_id], dpr):
                yield part.text, (part,), bounds
        if row.item_id not in claimed:
            yield None, (row,), None
        elif any(span.start or span.end < len(row.text) for span in claimed[row.item_id]):
            for part in _outside_parts(row, claimed[row.item_id], dpr):
                yield None, (part,), None


def _pattern(seed, unit, selection, dpr):
    key = normalized(unit or seed.text)
    if not unit and seed.chars:
        selected = "".join(ch for ch, left, right in seed.chars
                           if selection.left() * dpr <= (left + right) / 2 <= selection.right() * dpr)
        if selected.strip():
            key = normalized(selected)
    # 只容许目标内部出现分组空白，保留标签后的词界，同时排除更长的连续账号。
    value = r"\s*".join(re.escape(ch) for ch in key)
    return re.compile(rf"(?<![a-z0-9]){value}(?![a-z0-9])")


def matching_boxes(results, selection, dpr, tables=(), *, margin=0):
    rows = [row for row in results if not row.box.isEmpty() and row.text.strip()]
    units = list(_units(rows, tables, dpr))
    if selection is not None:
        def overlap(candidate):
            part = selection.intersected(QRectF(candidate[0].box))
            return part.width() * part.height()

        candidates = ((part, text) for text, parts, _ in units for part in parts)
        target = max(candidates, key=overlap, default=None)
        if target is None or not overlap(target):
            return []
        seed, unit = target
        pattern = _pattern(seed, unit, selection, dpr)

    boxes = defaultdict(list)
    for text, parts, bounds in units:
        if selection is None:
            if not (text and sensitive(text) or any(sensitive(part.text) for part in parts)):
                continue
            matches = [(part.item_id, part.box) for part in parts]
        elif text:
            if seed not in parts and not pattern.search(unicodedata.normalize("NFKC", text).casefold()):
                continue
            matches = [(part.item_id, part.box) for part in parts]
        else:
            row = parts[0]
            matches = [(row.item_id, box) for box in _matching_ranges(row, pattern, dpr)]
            if not matches and row is seed:
                # 框选落在单词内部时，仍要保护用户显式选中的原文。
                matches = [(row.item_id, row.box)]
        for item_id, box in matches:
            # 先扩边再裁到本格，避免首字或尾数贴线时遮住邻列。
            rect = box.adjusted(-margin, -margin, margin, margin)
            if bounds:
                rect = QRectF(rect).intersected(bounds)
            if text and len(parts) == 1:
                # 同一原框内已被整串覆盖的短片只保留一个遮罩，点击可一次取消。
                boxes[item_id] = [prior for prior in boxes[item_id] if not rect.contains(QRectF(prior))]
            boxes[item_id].append(rect)
    return [box for group in boxes.values() for box in group]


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
    rects = (QRectF(box).intersected(scene.sceneRect()) for box in boxes)
    additions = {rect.getRect() for rect in rects if not rect.isEmpty()} - existing
    if additions:
        canvas._undo.beginMacro("批量打码")
        for rect in sorted(additions):
            item = RedactionItem(QRectF(*rect), canvas)
            scene.addItem(item)
            canvas._undo.push(AddMarkCommand(scene, item, select=False))
        canvas._undo.endMacro()
    return len(additions)
