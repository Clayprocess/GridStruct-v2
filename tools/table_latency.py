"""固定合成大表，测量工作台提交改字至同步刷新完成的耗时。"""

from math import ceil
from time import perf_counter

from PySide6.QtGui import QImage

from table import TableDialog
from table.analysis import TableResult
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import GridSpec, Rect, Token


def large_workbench(rows=500):
    grid = GridSpec(tuple(range(0, rows * 12 + 1, 12)), tuple(range(0, 801, 80)))
    image = QImage(800, rows * 12, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog(image, initial_mode="table")
    values = [("项目", "金额", "数量", "单价", "余额", "本期", "上期", "期初", "期末", "发生额")]
    values.extend([("明细", *(["1.00"] * 9))] * (rows - 2))
    values.append(("合计", *([str(rows - 2)] * 9)))
    tokens = tuple(Token(value, 1, Rect(c * 80 + 4, r * 12 + 1, c * 80 + 60, r * 12 + 10))
                   for r, row in enumerate(values) for c, value in enumerate(row))
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(tokens, [TableResult(None, tokens, suggestion)])
    dialog._table.setCurrentCell(rows // 2, 1)
    return dialog


def edit_p95(dialog):
    item = dialog._table.currentItem()
    times = []
    for i in range(43):
        start = perf_counter()
        item.setText(f"{i + 2}.00")
        if i >= 3:
            times.append((perf_counter() - start) * 1000)
    return round(sorted(times)[ceil(.95 * len(times)) - 1], 2)
