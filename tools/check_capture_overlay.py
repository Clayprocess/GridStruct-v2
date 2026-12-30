"""合成多屏 Qt 绘制验收：缺边、跨屏接缝、拖动手柄和局部重绘，不读取桌面。"""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from capture import DesktopCapture, ScreenFrame, ScreenShotWindow
from styles import tokens as T


class Detector(QObject):
    regionDetected = Signal(QRect)
    wheel_transition = False

    def __init__(self, **_kwargs):
        super().__init__()
        self.result = QRect()
        self.pixels = None
        self.requests = []
        self.steps = []
        self.cells = ()

    def press(self, *_sample):
        return None

    def grid_at(self, pos):
        from capture.visual_grid import CellGrid
        return CellGrid(self.cells) if any(cell.contains(pos) for cell in self.cells) else None

    def redetect(self, pos, *sample):
        self.requests.append(QPoint(pos))
        self.regionDetected.emit(self.result)

    def pause(self):
        pass

    def shutdown(self):
        pass

    def step_level(self, delta):
        self.steps.append(delta)


def controller(rects, dprs):
    frames = []
    for rect, dpr in zip(rects, dprs):
        pixmap = QPixmap(round(rect.width() * dpr), round(rect.height() * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(QColor(T.LIGHT["background"]))
        frames.append(ScreenFrame(QApplication.primaryScreen(), rect, pixmap, rect.topLeft()))
    with patch("capture.overlay.RegionDetector", Detector):
        c = ScreenShotWindow(DesktopCapture(frames))
    c._guides = False
    return c


def render(window, dpr):
    image = QImage(round(window.width() * dpr), round(window.height() * dpr), QImage.Format_RGB32)
    image.setDevicePixelRatio(dpr)
    image.fill(QColor(T.LIGHT["background"]))
    with QPainter(image) as painter:
        window.render(painter, QPoint())
    return image


def color_at(c, images, point):
    window, image = next((w, im) for w, im in zip(c._windows, images) if w.frame.geometry.contains(point))
    local = point - window.frame.geometry.topLeft()
    dpr = image.devicePixelRatio()
    return image.pixelColor(int((local.x() + .5) * dpr), int((local.y() + .5) * dpr))


def rotate_rect(rect, turns):
    for _ in range(turns):
        rect = QRect(-rect.y() - rect.height(), rect.x(), rect.height(), rect.width())
    return rect


def rotate_point(point, turns):
    for _ in range(turns):
        point = QPoint(-point.y() - 1, point.x())
    return point


def check_size_editor():
    area = QApplication.primaryScreen().availableGeometry()
    c = controller([area], [1])
    for x in (area.left(), area.right() - 79, area.right() - 219):
        for y in (area.top(), area.bottom() - 39):
            c._sel = QRect(x, y, 80, 40)
            c._edit_size()
            QApplication.processEvents()
            editor = c._size_editor
            assert area.contains(editor.geometry()), editor.geometry()
            for control in (editor._w, editor._h, editor._lock):
                assert control.isVisible() and area.contains(QRect(control.mapToGlobal(QPoint()), control.size()))
            with patch.object(c, "key_press") as command:
                QTest.keyClick(editor._w, Qt.Key_S, Qt.ControlModifier)
                QTest.keyClicks(editor._w, "topl")
                command.assert_not_called()
            assert editor.isVisible() and editor._w.value() == 80
            QTest.mouseClick(editor._lock, Qt.LeftButton)
            editor._w.setValue(160)
            assert editor._h.value() == 80
            editor.close()
    c.close()


def check_edges():
    # 每组显式指定应着色/应保持截图原色的像素；旋转覆盖四条边和负坐标。
    cases = [
        ("staggered", [QRect(0, 0, 240, 180), QRect(240, 80, 240, 180)],
         QRect(0, 0, 240, 180), [(241, 120)], [(238, 30), (236, 30), (238, 120)]),
        ("gap", [QRect(0, 0, 240, 180), QRect(260, 0, 240, 180)],
         QRect(0, 0, 240, 180), [], [(238, 90), (236, 90)]),
        ("cross-screen", [QRect(0, 0, 240, 180), QRect(240, 80, 240, 180)],
         QRect(20, 90, 400, 70), [(239, 88), (240, 88)], [(239, 120), (240, 120)]),
        ("hole", [QRect(0, 0, 300, 80), QRect(0, 80, 80, 160),
                  QRect(220, 80, 80, 160), QRect(0, 240, 300, 80)],
         QRect(0, 80, 80, 160), [], [(78, 150), (76, 150)]),
        ("partial-room", [QRect(0, 0, 240, 180)],
         QRect(20, 20, 219, 140), [(239, 90)], [(237, 90), (238, 90), (236, 90)]),
        ("interior", [QRect(0, 0, 240, 180)],
         QRect(30, 30, 160, 120), [(190, 80), (191, 80), (192, 80)], [(189, 80)]),
    ]
    count = 0
    for name, rects, selection, blue, clear in cases:
        for turns in range(4):
            for scale in (1, 1.25, 1.5, 2):
                dprs = [scale if i % 2 == 0 else 1 for i in range(len(rects))]
                c = controller([rotate_rect(r, turns) for r in rects], dprs)
                c.size_tip = lambda: (QRect(10000, 10000, 10, 10), "")
                try:
                    for mode in ("snap", "create"):
                        target = rotate_rect(selection, turns)
                        c._sel = target if mode == "create" else QRect()
                        c._snap_shown = target if mode == "snap" else QRect()
                        c._drag_mode = "create" if mode == "create" else None
                        images = [render(w, dpr) for w, dpr in zip(c._windows, dprs)]
                        for points, expected in ((blue, QColor(T.IMAGE_EDGE_COLOR)),
                                                 (clear, QColor(T.LIGHT["background"]))):
                            for x, y in points:
                                point = rotate_point(QPoint(x, y), turns)
                                actual = color_at(c, images, point)
                                assert actual == expected, (name, turns, scale, mode, point, actual.name(), expected.name())
                        count += 1
                finally:
                    c.close()
    print(f"PASS: {count} rendered edge cases (four directions, holes, gaps, mixed DPR, no cross-screen seams)")


def event(point, modifiers=Qt.NoModifier):
    return SimpleNamespace(button=lambda: Qt.LeftButton, globalPosition=lambda: QPointF(point),
                           modifiers=lambda: modifiers)


def check_repaint():
    with patch("ui.motion.motion_enabled", return_value=True):
        c = controller([QRect(0, 0, 600, 400)], [1])
    dirty = QRegion()
    original_update = c.update

    def record(region=None):
        nonlocal dirty
        dirty |= QRegion(c._vg) if region is None else region
        original_update(region)

    c.update = record

    def transition(action):
        nonlocal dirty
        before = render(c._windows[0], 1)
        dirty = QRegion()
        action()
        after = render(c._windows[0], 1)
        with QPainter(before) as painter:
            painter.setClipRegion(dirty)
            painter.drawImage(0, 0, after)
        assert before == after, "局部刷新范围没有覆盖全部变化，实际窗口会留下旧遮罩或边框"

    try:
        old, new = QRect(40, 40, 170, 120), QRect(120, 90, 140, 100)
        c._show_snap(old)
        transition(lambda: c.mouse_press(event(QPoint(270, 180))))
        assert c._snap_rect.isNull() and c._snap_shown.isNull()
        c._snap.result = old
        transition(lambda: c.mouse_release(event(QPoint(271, 181))))
        assert c._sel.isNull() and c._snap.requests == [QPoint(271, 181)]
        assert c._snap_shown == old, "小选区取消后应重新发布相同吸附目标"
        c._snap_at -= T.MOTION_SNAP / 1000  # 孤立切换；连扫应直接到位。
        transition(lambda: c._on_snap(new))
        assert c._snap_from == old and c._snap_rect == new
        transition(lambda: c._snap_step(.5))
        assert c._snap_shown != old and c._snap_shown != new
        transition(lambda: c._snap_step(1))
        c._snap_anim.stop()
        transition(lambda: c.mouse_press(event(new.center())))
        transition(lambda: c.mouse_release(event(new.center())))
        assert c._sel == new and c._snap_shown.isNull()
        image = render(c._windows[0], 1)
        assert color_at(c, [image], new.center()) == QColor(T.LIGHT["background"])
    finally:
        c.close()
    print("PASS: outside tiny-selection cancellation redetects; dirty-region repaint matches full repaint; animated snap and click stay lit")


def check_handles(output=None):
    c = controller([QRect(0, 0, 640, 400)], [1])
    window = c._windows[0]
    box = QRect(100, 96, 440, 208)
    with QPainter(window.frame.pixmap) as painter:
        painter.fillRect(box, QColor(T.LIGHT["card"]))
        painter.fillRect(100, 96, 440, 48, QColor(T.LIGHT["table_control"]))
        rows = [("Item", "Units", "Amount"), ("Paper", "120", "360.00"),
                ("Folders", "48", "192.00"), ("Total", "168", "552.00")]
        for row, values in enumerate(rows):
            painter.setPen(QColor(T.LIGHT["foreground"]))
            font = painter.font()
            font.setBold(row in (0, 3))
            font.setPixelSize(T.FONT_LG)
            painter.setFont(font)
            for column, value in enumerate(values):
                pos = QRect(120 + 132 * column, 96 + row * 52, 136, 50)
                painter.drawText(pos, Qt.AlignVCenter | (Qt.AlignRight if column else Qt.AlignLeft), value)
            if row:
                painter.fillRect(100, 92 + row * 52, 440, 1, QColor(T.LIGHT["border"]))
    try:
        empty = render(window, 1)
        c.mouse_press(event(box.topLeft()))
        c.mouse_move(event(box.bottomRight()))
        assert c._drag_mode == "create" and c._sel == box
        creating = render(window, 1)
        c.mouse_release(event(box.bottomRight()))
        idle = render(window, 1)
        assert c._sel == box and c._hover_handle is None
        base_tip = c.size_tip()[0].adjusted(0, 0, -1, -1)
        assert idle.copy(base_tip) != empty.copy(base_tip), "静止时应显示尺寸提示"
        assert creating.copy(base_tip) == idle.copy(base_tip), "新建拖动时尺寸提示应保持显示"
        for point, cursor in ((box.topLeft(), Qt.SizeFDiagCursor), (box.topRight(), Qt.SizeBDiagCursor),
                              (QPoint(200, 96), Qt.SizeVerCursor), (QPoint(100, 170), Qt.SizeHorCursor)):
            c.mouse_move(event(point))
            assert window.cursor().shape() == cursor
            hover = render(window, 1)
            for index, handle in c._handles():
                if index % 2:
                    assert hover.copy(handle) == idle.copy(handle)
                else:
                    assert hover.pixelColor(handle.center()) == QColor(T.CAPTURE_ACCENT)
                    assert idle.pixelColor(handle.center()) != QColor(T.CAPTURE_ACCENT)
                    assert hover.pixelColor(handle.topLeft()) == idle.pixelColor(handle.topLeft())
        c.mouse_move(event(box.center()))
        assert window.cursor().shape() == Qt.SizeAllCursor and render(window, 1) == idle
        for point, mode in ((box.center(), "move"), (box.topLeft(), 0), (box.bottomRight(), 4)):
            c.mouse_press(event(point))
            assert c._drag_mode == mode
            dragging = render(window, 1)
            assert dragging.copy(base_tip) == idle.copy(base_tip), f"{mode} 拖动时尺寸提示应保持显示"
            assert dragging == hover
            c.mouse_release(event(point))
        c.mouse_move(event(box.bottomRight()))
        QTest.qWait(400)
        assert "双击去白边" in c.size_tip()[1]
        if output:
            assert idle.save(str(output / "capture-handles-idle.png"))
            assert render(window, 1).save(str(output / "capture-handles-hover.png"))
        c.mouse_move(event(QPoint(40, 180)))
        assert window.cursor().shape() == Qt.CrossCursor and render(window, 1) == idle
    finally:
        c.close()
    print("PASS: clean release, four round corner handles on hover and resize, directional cursors")


def check_wheel():
    """精密滚轮合满一档才切层，连续整档、反向和合并事件都不丢。"""
    c = controller([QRect(0, 0, 600, 400)], [1])
    clock = [100.0]

    def wheel(dy, after):
        clock[0] += after
        c.wheel(SimpleNamespace(angleDelta=lambda: QPoint(0, dy)))

    try:
        with patch("capture.overlay.time.monotonic", lambda: clock[0]):
            for _ in range(7):
                wheel(15, 0.012)
                assert not c._snap.steps
            for delta in (15, 120, -120, 0, 240, 90, -120):
                wheel(delta, 0.008)
            assert c._snap.steps == [1, 1, -1, 2, -1], c._snap.steps
            c._sel = QRect(10, 10, 100, 100)
            wheel(120, 0.2)
            assert len(c._snap.steps) == 5, "已有选区时滚轮不切层级"
    finally:
        c.close()
    print("PASS: wheel accumulates fine deltas, preserves fast ticks and reversals, ignores horizontal scroll and active selections")


def check_cells(dpr):
    """用 #66 的单元格位置绘制冻结画面，逐像素比较按格选区和实际裁剪结果。"""
    c = controller([QRect(0, 0, 800, 700)], [dpr])
    frame = c.capture.frames[0]
    native_screen = QRect(frame.physical_origin, frame.pixmap.size())

    def cell(col, row, cols=1):
        return QRect(37 + col * 90, 318 + row * 24, cols * 90, 24)

    merged = cell(1, 4, 3)  # B5:D5；普通 C3 和这个合并格的坐标均来自真机 UIA。
    grid = tuple(cell(col, row) for row in range(12) for col in range(8)
                 if not (row == 4 and 1 <= col <= 3)) + (merged,)
    c._snap.cells = grid
    # Excel 默认网格线与“所有框线”的位置相同。逐物理像素画黑框，外侧一行白边也能检出。
    source = QImage(frame.pixmap.size(), QImage.Format_RGB32)
    source.fill(Qt.white)
    with QPainter(source) as painter:
        for rect in grid:
            painter.fillRect(rect.adjusted(-1, -1, 0, 0), Qt.black)
            painter.fillRect(rect.adjusted(0, 0, -1, -1), Qt.white)
    source.setDevicePixelRatio(dpr)
    frame.pixmap = QPixmap.fromImage(source)

    def logical(raw):
        return c._manager.physical_rect_to_logical(raw)

    def gesture(start, end, modifiers=Qt.NoModifier):
        c.mouse_press(event(start, modifiers))
        if start != end:
            c.mouse_move(event(end, modifiers))
        c.mouse_release(event(end, modifiers))

    def begin(raw, end=None, modifiers=Qt.NoModifier, hover=None):
        c._set_selection(QRect())
        c._show_snap(logical(hover if hover is not None else raw))
        start = logical(raw).center()
        gesture(start, start if end is None else end, modifiers)

    def check_crop(raw):
        expected = raw.adjusted(-1, -1, 0, 0)
        assert c.selection_pixels == expected, (dpr, c.selection_pixels, expected)
        assert c._sel == logical(expected), (c._sel, logical(expected))
        assert c.size_tip()[1] == f"{expected.width()} × {expected.height()} px"
        actual = c.capture.crop(c._sel, c.selection_pixels).toImage()
        assert actual == source.copy(expected), (dpr, expected, actual.size())

    a1, b2, c3, d4 = cell(0, 0), cell(1, 1), cell(2, 2), cell(3, 3)
    records = {frame.screen: (frame.geometry, native_screen, dpr)}
    try:
        with patch.object(c._manager, "_records", records):
            begin(c3)
            check_crop(c3)
            begin(merged)
            check_crop(merged)
            begin(cell(0, 2), logical(merged).center())
            check_crop(cell(0, 2).united(merged))
            begin(cell(0, 2), logical(cell(2, 5)).center())
            check_crop(cell(0, 2).united(cell(3, 5)))  # 合并格位于拖选中途，右边须扩到 D 列。
            begin(cell(5, 6), logical(a1).center())
            check_crop(a1.united(cell(5, 6)))
            begin(a1, QPoint(790, 680))
            check_crop(a1.united(cell(7, 11)))

            for offset in (QPoint(), QPoint(5, 3)):
                begin(a1, logical(c3).center() + offset)
                check_crop(a1.united(c3))
            gesture(c._sel.topLeft(), logical(b2).topLeft())
            check_crop(b2.united(c3))
            gesture(c._sel.bottomRight(), logical(d4).bottomRight())
            check_crop(b2.united(d4))
            corner = c._sel.bottomRight()
            anchor = c.selection_pixels.topLeft()
            gesture(corner, corner + QPoint(10, 5), Qt.AltModifier)
            assert c._sel.bottomRight() == corner + QPoint(10, 5), "Alt 拉边角应停在格内"
            free_corner = c._manager.logical_rect_to_physical(c._sel).bottomRight()
            cropped = c.capture.crop(c._sel, c.selection_pixels).toImage()
            assert cropped == source.copy(QRect(anchor, free_corner)), "Alt 拉右下角应保留左上边缘像素"

            end = logical(d4).center()
            begin(b2, end, Qt.AltModifier)
            assert c._sel == QRect(logical(b2).center(), end) and c.selection_pixels is None
            parent = a1.united(cell(7, 11))
            begin(c3, hover=parent)
            assert c._sel == logical(parent) and c.selection_pixels is None, "单击滚轮选中的父层应保持原框"
            begin(c3)
            gesture(QPoint(20, 20), QPoint(140, 110))
            assert c._sel == QRect(QPoint(20, 20), QPoint(140, 110)) and c.selection_pixels is None
    finally:
        c.close()
    print(f"PASS: Excel cell clicks, ranges, merged cells and handles crop exact border pixels at {dpr:g}×; "
          "Alt, parent and free selections retain their bounds")


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    check_size_editor()
    check_edges()
    check_repaint()
    check_handles()
    check_wheel()
    for dpr in (1, 1.25):
        check_cells(dpr)
