"""离屏复现打码等待时切工具、拖框被打断及 OCR 失败。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from annotate import AnnotationWindow
from ocr import OCRDocument, OCRResult
from styles import apply_theme, tokens as T
from settings import get_settings


def check(app):
    image = QPixmap(600, 300)
    image.fill(T.LIGHT["background"])
    win = AnnotationWindow(image, QPoint())
    win.show()
    app.processEvents()
    canvas = win._canvas
    view = canvas.viewport()
    results = [OCRResult(QRect(30, 30, 120, 24), "13800138000", 1)]
    controller = win._privacy
    with patch.object(controller._service, "requested"):
        win._toolbar._carets[3].menu().actions()[1].trigger()
        request = controller._request
        assert controller.running
        win.trigger_action("copy")
        assert win.isVisible()
        win.select_tool("rect")
        controller._finished(request, results, "")
        assert not canvas._undo.count()
        win.select_tool("same")
        QTest.mousePress(view, Qt.LeftButton, pos=QPoint(20, 20))
        QTest.mouseMove(view, QPoint(160, 70))
        win.select_tool("arrow")
        QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(160, 70))
        assert not controller.running and not canvas._undo.count()
        win.select_tool("smart")
        controller._finished(controller._request, [], "模型不可用")
        assert not canvas._undo.count() and "失败" in win._options.notice.text()
        win.select_tool("smart")
        controller._finished(controller._request, results, "")
        assert canvas._undo.count() == 1 and controller._automatic
        canvas.undo()
        win.select_tool("same")
        QTest.mousePress(view, Qt.LeftButton, pos=QPoint(20, 20))
        QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(160, 70))
        assert canvas._undo.index() == 1 and not controller.running
        win._toolbar._carets[3].menu().actions()[0].trigger()
        assert canvas.tool_id == "mosaic"
    win.close()
    app.processEvents()
    check_consecutive_selections(app, image)


def check_consecutive_selections(app, image):
    with QPainter(image) as painter:
        for y in (30, 80, 130, 180):
            painter.fillRect(30, y + 10, 200, 4, QColor(T.LIGHT["foreground"]))
    win = AnnotationWindow(image, QPoint())
    win.show()
    app.processEvents()
    controller = win._privacy
    canvas = win._canvas
    phone, email = "13800138000", "demo@example.org"
    results = [OCRResult(QRect(30, y, 200, 24), text, 1) for y, text in
               [(30, phone), (80, email), (130, "Phone " + phone), (180, "Contact " + email)]]
    copied = []
    win.finished.connect(copied.append)

    def select(y):
        view = canvas.viewport()
        QTest.mousePress(view, Qt.LeftButton, pos=canvas.mapFromScene(QPointF(20, y)))
        QTest.mouseRelease(view, Qt.LeftButton, pos=canvas.mapFromScene(QPointF(240, y + 30)))

    with patch.object(controller._service, "requested") as requested:
        win.select_tool("same")
        select(25)
        pending = controller._request
        select(75)
        assert controller._request is pending and not pending.cancelled.is_set()
        requested.emit.assert_called_once()
        win.trigger_action("copy")
        assert not copied
        win.select_tool("rect")
        controller._finished(pending, results, "")
        assert not canvas._undo.count() and not win._pending_redactions

        win.select_tool("same")
        select(75)
        controller._finished(controller._request, [], "模型不可用")
        assert not win._pending_redactions
        select(25)
        select(75)
        select(240)
        controller._finished(controller._request, results, "")
        assert canvas._undo.count() == 2
        assert "1 处未找到" in win._options.notice.text()
        win.trigger_action("undo")
        undone = win._render().toImage()
        blurred = undone.pixelColor(60, 40)
        assert blurred not in (QColor(T.LIGHT["foreground"]), QColor(T.LIGHT["background"]))
        assert undone.pixelColor(60, 90) == QColor(T.LIGHT["foreground"])
        win.trigger_action("redo")
        win.trigger_action("copy")
        output = copied[0].toImage()
        assert all(output.pixelColor(row.box.center()) == blurred for row in results)
    app.processEvents()


def render(app, mode):
    apply_theme(app, mode)
    output = Path(__file__).resolve().parents[1] / ".scratch" / "annotation-privacy"
    output.mkdir(parents=True, exist_ok=True)
    scale = app.primaryScreen().devicePixelRatio()
    image = QPixmap(round(640 * scale), round(190 * scale))
    image.setDevicePixelRatio(scale)
    g = T.GEMINI[mode]
    image.fill(g["sheet"])
    rows = []
    with QPainter(image) as painter:
        font = QFont("Arial")
        font.setPixelSize(17)
        painter.setFont(font)
        for row, values in enumerate((("Client", "Contact", "Balance"),
                                      ("Aster", "demo@example.org", "¥ 1,234.56"),
                                      ("Cedar", "138 0013 8000", "¥ 670.00"),
                                      ("Aster", "Order 342", "Pending"))):
            y = 18 + row * 40
            painter.setPen(QColor(g["note" if not row else "text"]))
            for x, text in zip((30, 170, 470), values):
                box = QRect(x, y, painter.fontMetrics().horizontalAdvance(text) + 2, 24)
                painter.drawText(box, Qt.AlignVCenter, text)
                rows.append(OCRResult(box, text, 1))
    get_settings().setValue("annotation/geo_tool", "rect")
    window = AnnotationWindow(image, QPoint(100, 80), mode)
    window.show()
    app.processEvents()
    panel, canvas = window._toolbar, window._canvas
    assert panel._button_row.width() <= 622
    print(mode, scale, panel._button_row.size())
    shots = [panel.grab()]
    for caret in panel._carets:
        menu = caret.menu()
        menu.popup(QPoint(100, 300))
        app.processEvents()
        shots.append(menu.grab())
        menu.close()
    window.select_tool("mosaic")
    QTest.qWait(T.MOTION_BASE + 100)
    shots.append(panel.grab())
    for tool, start, end in (("spotlight", (154, 52), (360, 87)),
                             ("magnifier", (24, 94), (94, 126))):
        window.select_tool(tool)
        canvas._tool.on_press(canvas.scene(), QPointF(*start), canvas._undo)
        canvas._tool.on_release(QPointF(*end), canvas._undo)
        shots.append(window._render())
        canvas.undo()
    window._ocr.adopt_document(OCRDocument(rows, image), image)
    window.select_tool("smart")
    shots.append(window._render())
    canvas.undo()
    window.select_tool("same")
    canvas._tool.on_press(canvas.scene(), QPointF(20, 50), canvas._undo)
    canvas._tool.on_release(QPointF(106, 86), canvas._undo)
    shots.append(window._render())
    sheet = QPixmap(round(1340 * scale), round(760 * scale))
    sheet.setDevicePixelRatio(scale)
    sheet.fill(g["canvas"])
    with QPainter(sheet) as painter:
        painter.drawPixmap(15, 15, shots[0])
        painter.drawPixmap(680, 15, shots[5])
        x = 20
        for menu in shots[1:5]:
            painter.drawPixmap(x, 165, menu)
            x += round(menu.deviceIndependentSize().width()) + 26
        for index, shot in enumerate(shots[6:]):
            painter.drawPixmap(20 + index % 2 * 660, 335 + index // 2 * 210, shot)
    assert sheet.save(str(output / f"{mode}-{round(100 * scale)}.png"))
    window.close()
    app.processEvents()


if __name__ == "__main__":
    app = QApplication([])
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            check(app)
            for mode in T.THEMES:
                render(app, mode)
        finally:
            app.aboutToQuit.emit()
    print("PASS annotation privacy")
