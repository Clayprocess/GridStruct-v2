"""贴图布局统一使用 Qt 的全局逻辑坐标，屏幕原点可能为负。"""

from math import ceil

from PySide6.QtCore import QPoint, QRect, QSize, Qt

from styles import tokens as T


def _snap_axis(start, length, low, high, neighbors):
    # 使用半开区间，邻边相接时不会重叠一个像素。
    candidates = [(low - start, False), (high - start - length, True)]
    for left, right in neighbors:
        candidates.extend(((left - start, False), (right - start - length, True),
                           (right - start, False), (left - start - length, True)))
    delta, end = min(candidates, key=lambda item: abs(item[0]))
    if abs(delta) > T.SPACE_2:
        return start, None
    return start + delta, end


def snap(rect: QRect, area: QRect, others: list[QRect]):
    x, right = _snap_axis(rect.x(), rect.width(), area.x(), area.right() + 1,
                          ((r.x(), r.right() + 1) for r in others))
    y, bottom = _snap_axis(rect.y(), rect.height(), area.y(), area.bottom() + 1,
                           ((r.y(), r.bottom() + 1) for r in others))
    edges = Qt.Edges()
    if right is not None:
        edges |= Qt.RightEdge if right else Qt.LeftEdge
    if bottom is not None:
        edges |= Qt.BottomEdge if bottom else Qt.TopEdge
    return QPoint(x, y), edges


def grid(area: QRect, sizes: list[QSize], minimum_side: int = 1) -> list[QRect]:
    """在不放大的前提下，选能最大程度保留原尺寸的行列数。"""
    count = len(sizes)
    width = max(size.width() for size in sizes)
    height = max(size.height() for size in sizes)

    def cell(columns):
        rows = ceil(count / columns)
        return QSize(area.width() // columns, area.height() // rows)

    def score(columns):
        size = cell(columns)
        return min(size.width() / width, size.height() / height)

    # 外框和内边距不随内容缩小，两个方向都至少要留一个内容像素。
    candidates = (n for n in range(1, count + 1)
                  if min(cell(n).toTuple()) >= minimum_side)
    columns = max(candidates, key=score, default=None)
    if columns is None:
        return []
    size = cell(columns).boundedTo(QSize(width, height))
    return [QRect(area.topLeft() + QPoint(i % columns * size.width(), i // columns * size.height()), size)
            for i in range(count)]
