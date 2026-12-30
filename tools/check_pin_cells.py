"""离屏检查选格、汇总与二维码同屏，覆盖拖选中断和贴图关闭。"""

import os
from pathlib import Path
import sys
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from ocr import OCRDocument, OCRResult
from pin import PinWindow
from styles import apply_theme, tokens as T


def sheet():
    image = QImage(400, 220, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = []
    rows = [("项目", "金额", "数量"), ("甲", "USD 1 200", "5"), ("乙", "(20)", "8")]
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                x, y = 20 + 120*c, 30 + 50*r
                painter.drawRect(x, y, 120, 50)
                box = QRect(x+10, y+10, 90, 22)
                painter.drawText(box, Qt.AlignLeft, text)
                records.append(OCRResult(box, text, .99))
    return image, records


def render(app, mode):
    apply_theme(app, mode)
    image, records = sheet()
    pin = PinWindow(QPixmap.fromImage(image), OCRDocument(records, image))
    pin._allow_close = True
    pin.move_content_to(QPoint(57, 57))
    pin.show()
    assert QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    pin._set_qr_text(0, "Demo QR", QRect(150, 180, 100, 40))
    view = pin._content.viewport()
    start, end = (QPoint(182, y + 7) / pin.devicePixelRatioF() for y in (100, 150))
    QTest.mousePress(view, Qt.LeftButton, Qt.ShiftModifier, start)
    QTest.mouseMove(view, end)
    app.processEvents()
    qr, bar = pin._qr_actions, pin._summary
    assert bar.isVisible() and bar.row.average.isVisible()
    assert not bar.geometry().intersects(qr.geometry())
    bounds = pin.geometry().united(qr.geometry()).united(bar.geometry()).adjusted(-8, -8, 8, 8)
    dpr = pin.devicePixelRatioF()
    shot = QPixmap(bounds.size() * dpr)
    shot.setDevicePixelRatio(dpr)
    shot.fill(QColor(T.THEMES[mode]["background"]))
    with QPainter(shot) as painter:
        for widget in (pin, qr, bar):
            painter.drawPixmap(widget.pos() - bounds.topLeft(), widget.grab())
    output = ROOT / ".scratch" / "pin-cells"
    output.mkdir(parents=True, exist_ok=True)
    assert shot.save(str(output / f"{mode}-{dpr:g}.png"))
    windows = (pin, qr, bar)
    handles = [w.winId() for w in windows]
    dialog = QDialog()
    dialog.show()
    pin._watch_workbench(dialog)
    assert all(not w.windowFlags() & Qt.WindowStaysOnTopHint for w in windows)
    for expected in (True, False):
        QTest.keyClick(pin, Qt.Key_T)
        assert all(bool(w.windowFlags() & Qt.WindowStaysOnTopHint) == expected for w in windows)
    dialog.close()
    assert all(not w.windowFlags() & Qt.WindowStaysOnTopHint for w in windows)
    QTest.keyClick(pin, Qt.Key_T)
    dialog.show()
    pin._watch_workbench(dialog)
    dialog.close()
    assert all(w.windowFlags() & Qt.WindowStaysOnTopHint for w in windows)
    assert [w.winId() for w in windows] == handles
    QTest.keyClick(view, Qt.Key_Escape)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, end)
    assert pin.isVisible() and not bar.isVisible()
    QTest.mousePress(view, Qt.LeftButton, pos=start)
    QTest.mouseMove(view, end)
    assert pin._summary.isVisible()
    QTest.keyClick(view, Qt.Key_Escape)
    QTest.mouseRelease(view, Qt.LeftButton, pos=end)
    assert not pin._content.cells and not pin._content.selected_text() and pin._summary is None
    dialog.show()
    pin._watch_workbench(dialog)
    pin.close()
    dialog.close()
    assert not pin.windowFlags() & Qt.WindowStaysOnTopHint
    assert not qr.isVisible()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    print(f"PASS {mode} {dpr:.0%}")


if __name__ == "__main__":
    app = QApplication([])
    with patch("ocr.controller._get_service"), patch("ui.motion.motion_enabled", return_value=False):
        for mode in ("light", "dark"):
            render(app, mode)
