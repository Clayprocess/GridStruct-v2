"""合成截图离屏验收：取色范围、实际光标、马赛克长笔画与导出。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QWidget

from annotate.canvas import AnnotationCanvas
from annotate.pipette import PipettePopup
from capture.size_editor import SizeEditor
from styles import apply_theme, tokens as T
from ui import MessageDialog, show_toast

OUTPUT = ROOT / ".scratch" / "ui21"


class ScreenPixmap(QPixmap):
    def toImage(self):
        raise AssertionError("不应把整屏转换成 QImage")

    def copy(self, x, y, width, height):
        assert (width, height) == (15, 7)
        return super().copy(x, y, width, height)


def check_popups(mode):
    screen = ScreenPixmap(3840, 2160)
    screen.fill(T.GEMINI["light"]["canvas"])
    ink = QColor(T.ANNOTATION_COLORS[3])
    with QPainter(screen) as painter:
        painter.setPen(ink)
        for pos in (QPoint(), QPoint(150, 150), QPoint(3839, 2159)):
            painter.drawPoint(pos)
    screen.setDevicePixelRatio(1.5)
    popup = PipettePopup(screen, "C 复制颜色 · Shift 切换格式")
    for pos in (QPoint(), QPoint(2560, 1440), QPoint(100, 100)):
        assert popup.pick(pos, pos) == ink
        assert popup._crop.size() == QSize(15, 7)
    with patch.object(QGuiApplication, "screenAt", return_value=None):
        for cursor in (QPoint(900, 1100), QPoint(-900, -1100)):
            assert popup.pick(QPoint(100, 100), cursor) == ink
            assert QGuiApplication.primaryScreen().availableGeometry().contains(popup.geometry())
    sizes = []
    editor = SizeEditor(QSize(800, 600), sizes.append)
    editor.show()
    editor._lock.click()
    editor._w.setValue(1600)
    assert editor._h.value() == 1200
    assert editor._w.height() == editor._h.height() == editor._lock.height() == editor._lock.width() == 32
    toast = show_toast("截图已保存", ("打开文件夹", lambda: sizes.append("打开")))
    assert not toast.findChild(QLabel).wordWrap() and not toast.findChild(QScrollArea)
    notice = show_toast("已复制截图")
    assert notice.windowFlags() & Qt.WindowTransparentForInput and not notice.findChild(QScrollArea)
    notice.close()
    message = MessageDialog(None, "保存截图", "文件已存在，是否覆盖？", cancel_text="取消")
    message.show()
    QTest.qWait(30)
    for name, widget in (("loupe", popup), ("size", editor), ("toast", toast), ("message", message)):
        assert widget.grab().save(str(OUTPUT / f"{mode}-{name}.png"))
    assert all(b.height() == 32 for w in (toast, message) for b in w.findChildren(QPushButton))
    assert message.windowFlags() & Qt.FramelessWindowHint
    start = message.pos()
    QTest.mousePress(message, Qt.LeftButton, pos=QPoint(24, 16))
    QTest.mouseMove(message, QPoint(60, 36))
    QTest.mouseRelease(message, Qt.LeftButton, pos=QPoint(24, 16))
    assert message.pos() == start + QPoint(36, 20)
    QTest.keyClick(message, Qt.Key_Escape)
    assert not message.isVisible() and message.result() == QDialog.Rejected
    toast.findChild(QPushButton).click()
    QTest.keyClick(editor._w, Qt.Key_Return)
    assert sizes == ["打开", QSize(1600, 1200)]
    popup.close()


def check_narrow_popups(mode):
    parent = QWidget()
    text = "项目归档/" * 100
    report = ("已导出 3 张表（尚有 2 处待核对）；1 页还在分析，未包含；2 张表还在分析，未包含；"
              "1 页识别失败，未包含；第 3 页未找到可衔接的上一页表格，已单独导出")
    for width in (533, 400):
        area = QRect(0, 0, width, 400)
        screen = SimpleNamespace(availableGeometry=lambda: area)
        path = "D:\\" + "年度审计\\" * (18 if width == 533 else 16) + "银行函证截图.png"
        failure = "无法写入图片：" + path
        # 中等长度路径仍应完整显示为普通消息。逐行追加直到首次切换到能复制全文的详情。
        for lines in range(8):
            content = failure + "\n写入失败" * lines
            with patch.object(QGuiApplication, "screenAt", return_value=screen):
                dialog = MessageDialog(parent, "保存失败", content)
            dialog.show()
            QApplication.processEvents()
            label = dialog.findChild(QLabel)
            details = dialog.findChild(QPlainTextEdit)
            button = dialog.findChild(QPushButton)
            assert dialog.rect().contains(button.geometry()) and dialog.width() <= width
            if details:
                assert lines > 0 and details.isReadOnly() and details.toPlainText() == content
                assert dialog.rect().contains(details.geometry()) and details.geometry().bottom() < button.y()
            else:
                assert label.text() == content and label.height() >= label.heightForWidth(label.width()) > 0
                assert dialog.rect().contains(label.geometry()) and label.geometry().bottom() < button.y()
                if not lines:
                    assert dialog.grab().save(str(OUTPUT / f"{mode}-save-failure-{width}.png"))
            QTest.mouseClick(button, Qt.LeftButton)
            assert dialog.result() == QDialog.Accepted
            if details:
                break
        assert details
        with patch.object(QGuiApplication, "screenAt", return_value=screen):
            dialog = MessageDialog(parent, "警告", text, cancel_text="取消", confirm_text="卸载翻译包", destructive=True)
        dialog.show()
        QTest.qWait(30)
        details = dialog.findChild(QPlainTextEdit)
        assert dialog.width() <= width and dialog.height() <= area.height()
        assert dialog.rect().contains(details.geometry()) and details.verticalScrollBar().isVisible()
        assert details.verticalScrollBar().maximum() > 0 and details.horizontalScrollBar().maximum() == 0
        details.selectAll()
        details.copy()
        assert QApplication.clipboard().text() == text
        buttons = dialog.findChildren(QPushButton)
        assert len(buttons) == 2
        for button in buttons:
            assert dialog.rect().contains(button.geometry()) and button.y() > details.geometry().bottom()
        assert dialog.grab().save(str(OUTPUT / f"{mode}-details-{width}.png"))
        dialog.reject()
        clicked = []
        with patch.object(QGuiApplication, "screenAt", return_value=screen):
            toast = show_toast(report, ("复制路径", lambda: clicked.append(True)))
        QTest.qWait(30)
        label = toast.findChild(QLabel)
        button = toast.findChild(QPushButton)
        assert area.contains(toast.geometry()), toast.geometry()
        assert label.wordWrap() and label.height() >= label.heightForWidth(label.width()) > label.fontMetrics().height()
        assert not label.geometry().intersects(button.geometry())
        assert area.contains(QRect(button.mapToGlobal(QPoint()), button.size()))
        assert toast.grab().save(str(OUTPUT / f"{mode}-export-{width}.png"))
        QTest.mouseClick(button, Qt.LeftButton)
        assert clicked == [True] and not toast.isVisible()

        pages = "、".join(str(n) for n in range(5, 605, 2))
        long_report = report.replace("第 3 页", f"第 {pages} 页")
        with patch.object(QGuiApplication, "screenAt", return_value=screen):
            toast = show_toast(long_report, ("复制路径", lambda: clicked.append(True)))
        QTest.qWait(30)
        scroll = toast.findChild(QScrollArea)
        button = toast.findChild(QPushButton)
        fixed = QRect(button.mapToGlobal(QPoint()), button.size())
        assert area.contains(toast.geometry()) and area.contains(fixed)
        assert scroll.widget().text() == long_report and scroll.horizontalScrollBar().maximum() == 0
        bar = scroll.verticalScrollBar()
        assert bar.isVisible() and bar.maximum() > 0
        bar.setValue(bar.maximum())
        QApplication.processEvents()
        assert scroll.widget().geometry().bottom() == scroll.viewport().rect().bottom()
        assert QRect(button.mapToGlobal(QPoint()), button.size()) == fixed
        assert toast.grab().save(str(OUTPUT / f"{mode}-export-long-{width}.png"))
        QTest.mouseClick(button, Qt.LeftButton)
        assert clicked == [True, True] and not toast.isVisible()


def check_cursors(canvas, mode):
    view = canvas.viewport()
    for name, shape in (("rect", Qt.CrossCursor), ("ellipse", Qt.CrossCursor), ("arrow", Qt.CrossCursor),
                        ("text", Qt.IBeamCursor), ("pencil", Qt.BitmapCursor), ("highlight", Qt.BlankCursor),
                        ("eraser", Qt.BlankCursor), ("mosaic", Qt.BlankCursor)):
        assert canvas.set_tool_by_id(name)
        QTest.mouseMove(view, QPoint(90, 90))
        assert view.cursor().shape() == shape, (name, view.cursor().shape())
        if name == "pencil":
            assert view.cursor().hotSpot() == QPoint(3, 21)
            assert view.cursor().pixmap().save(str(OUTPUT / "pencil.png"))
    canvas.update_style("mosaic_shape", "rect")
    assert view.cursor().shape() == Qt.CrossCursor
    canvas.update_style("mosaic_shape", "brush")
    assert view.cursor().shape() == Qt.BlankCursor
    canvas.update_style("mosaic_size", 40)
    QTest.mouseMove(view, QPoint(120, 90))
    image = view.grab().toImage()
    assert image.save(str(OUTPUT / f"{mode}-brush.png"))
    scale = image.devicePixelRatio()
    center = QPoint(120, 90) * scale
    paper = image.pixelColor(center)
    assert all(image.pixelColor(center + QPoint(x, 0) * scale) == paper for x in range(-16, 17))
    for offset in (-20, 20):
        assert image.pixelColor(center + QPoint(offset, 0) * scale) != paper
    canvas.clear_tool()
    assert view.cursor().shape() == Qt.ArrowCursor


def check_stroke(canvas):
    canvas.set_tool_by_id("mosaic")
    source = canvas.render_to_pixmap().toImage()
    tool = canvas._tool
    tool.on_press(canvas.scene(), QPointF(50, 50), canvas._undo)
    item = tool._item
    points = [QPointF(50 + i * 2, 50 + i % 3 * 3) for i in range(300)]
    start = perf_counter()
    for point in points:
        tool.on_move(point)
    elapsed = perf_counter() - start
    assert elapsed < .1, elapsed
    # 反向重描，每点实际绘制，检查重叠区不镂空，且描边计算没有挪到每帧卡住界面。
    frame = QPixmap(canvas.size())
    start = perf_counter()
    with QPainter(frame) as painter:
        for point in reversed(points):
            tool.on_move(point)
            item.paint(painter, None, None)
    painted = perf_counter() - start
    assert painted < 1.5, painted
    tool.on_release(points[0], canvas._undo)
    assert all(item.shape().contains(p) for p in points)
    assert not item.shape().contains(QPointF(120, 90))
    result = canvas.render_to_pixmap().toImage()
    assert result.pixelColor(300, 50) != source.pixelColor(300, 50)
    assert result.pixelColor(300, 110) == source.pixelColor(300, 110)
    canvas.undo()
    assert canvas.render_to_pixmap().toImage() == source
    canvas.redo()
    assert canvas.render_to_pixmap().toImage() == result
    print(f"PASS 300 点追加 {elapsed * 1000:.2f} ms，折返含逐点绘制 {painted * 1000:.2f} ms")


def main():
    app = QApplication([])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        source = QPixmap(700, 150)
        source.fill(T.GEMINI["light"]["off"])
        with QPainter(source) as painter:
            painter.fillRect(300, 0, 1, 150, QColor(T.GEMINI["light"]["text"]))
        canvas = AnnotationCanvas(source)
        canvas.resize(source.size())
        canvas.show()
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            check_popups(mode)
            check_narrow_popups(mode)
            check_cursors(canvas, mode)
        check_stroke(canvas)
        canvas.close()


if __name__ == "__main__":
    main()
