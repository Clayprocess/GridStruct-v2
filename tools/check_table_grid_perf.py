"""100 × 15 合成表，比较旧版逐点扫描与两轴建表加全部查询。"""

from pathlib import Path
from statistics import median
import sys
from timeit import repeat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from table.grid import _axis_clearance, _nearest_clear
from table.model import Rect
from tests.test_table_grid import reference


def main():
    boxes = [Rect(x + 8, y + 5, x + 112, y + 27)
             for y in range(0, 3200, 32) for x in range(0, 1800, 120)]
    axes = [(True, 3200, 32), (False, 1800, 120)]

    def run(indexed):
        positions = []
        for horizontal, extent, step in axes:
            if indexed:
                axis = _axis_clearance(boxes, extent, horizontal)
            for target in range(step, extent, step):
                lower, upper = max(5, target - 56), min(extent - 5, target + 56)
                positions.append(_nearest_clear(target, lower, upper, axis) if indexed else
                                 reference(target, lower, upper, boxes, horizontal))
        return positions

    assert run(True) == run(False)
    old = median(repeat(lambda: run(False), number=1, repeat=3)) * 1000
    new = median(repeat(lambda: run(True), number=20, repeat=5)) * 50
    print(f"100×15 表，113 条内线逐位一致，含建表 {old:.2f} ms → {new:.2f} ms（{old / new:.1f}×）")
    assert new * 100 < old


if __name__ == "__main__":
    main()
