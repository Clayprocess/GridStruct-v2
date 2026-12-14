"""离屏实点分栏、折叠、换位和预览缩放，整窗截图只使用合成票据。"""

from itertools import combinations
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QToolButton

from ocr import OCRResult
from styles import apply_theme, tokens as T
from table import TableDialog
from table.pages import ImagePage
from tools.check_recognition_workbench import close, flush, wait
from tools.check_spatial_cards import sample_invoice, top_click
from tools.check_workbench_links import translate
from ui import AppButton, AppDropdown, FramelessChrome

OUTPUT = ROOT / ".scratch" / "workbench_split"


def invoice():
    image, result = sample_invoice()
    records = [OCRResult(QRect(64, 45, 450, 50), "Office supplies", .99),
               OCRResult(QRect(64, 108, 450, 30), "Purchase summary", .7)]
    pages = [ImagePage(image, records, "采购明细.pdf") for _ in range(2)]
    dialog = TableDialog(pages)
    for page in range(2):
        dialog.apply_analysis(result.tokens, (result,), page=page)
    dialog.resize(1440, 760)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    return dialog


def geometry(dialog):
    space = dialog.space
    assert isinstance(dialog.chrome, FramelessChrome) and dialog.windowFlags() & Qt.FramelessWindowHint
    assert dialog.chrome.geometry() == dialog.rect()
    assert dialog.chrome._close.geometry().bottom() < space.y()
    for key, rect in space.cards.items():
        assert space.rect().contains(rect) and rect.top() == 0
        card = space.panes[key]
        assert card.width() >= card.minimumWidth() and card.height() >= card.minimumHeight()
    for a, b in combinations(space.cards.values(), 2):
        assert not a.intersects(b)
    for kind in (QComboBox, QPushButton, QToolButton):
        assert not any(b.isVisible() for b in dialog.findChildren(kind))
    controls = [b for kind in (AppButton, AppDropdown) for b in dialog.findChildren(kind) if b.isVisible()]
    assert sum(b.kind == "primary" for b in controls if isinstance(b, AppButton)) <= 1
    for button in controls:
        rect = QRect(button.mapTo(dialog, QPoint()), button.size())
        assert dialog.rect().contains(rect) and dialog.childAt(rect.center()) is button, (button.text(), rect)
        assert button.width() >= button.sizeHint().width() and button.height() == 32, (button.text(), rect)
        if isinstance(button, AppButton) and button.kind == "icon":
            assert button.width() == 32
    return [QRect(b.mapTo(dialog, QPoint()), b.size()) for b in controls]


def capture(dialog, state):
    flush(app)
    geometry(dialog)
    image = dialog.grab().toImage()
    assert image.size() == dialog.size() * dialog.devicePixelRatioF()
    assert image.save(str(OUTPUT / f"{dialog._mode}-{state}.png"))


def check_wheel(dialog):
    space = dialog.space
    panel = space.panel
    preview = space._view.viewport()
    result = dialog._table if dialog.mode == "table" else dialog.text_pane._text
    original = geometry(dialog)
    before = space.cards
    metrics = (result.fontMetrics().height(), panel.output.fontMetrics().height())
    size = dialog._table.rowHeight(0), dialog._table.columnWidth(0)
    for target in (preview, result.viewport(), panel.output.viewport()):
        point = target.rect().center()
        scale = space.scale
        event = QWheelEvent(point, target.mapToGlobal(point), QPoint(), QPoint(0, 120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        app.sendEvent(target, event)
        flush(app)
        assert space.scale == (scale * 1.08 if target is preview else scale)
        assert before == space.cards and original == geometry(dialog)
        assert metrics == (result.fontMetrics().height(), panel.output.fontMetrics().height())
        assert size == (dialog._table.rowHeight(0), dialog._table.columnWidth(0))


def check(mode, settings):
    settings.clear()
    apply_theme(app, mode)
    dialog = invoice()
    space = dialog.space
    capture(dialog, "two")
    top_click(dialog._translate)
    panel = space.panel
    wait(app, lambda: panel.task is None, "译表没有完成")
    assert panel.output.item(8, 0).text() == "合计"
    capture(dialog, "three")
    check_wheel(dialog)

    handle = space.splitter.handle(1)
    point = handle.mapTo(dialog, handle.rect().center())
    assert dialog.childAt(point) is handle
    old = space.cards
    end = point + QPoint(78, 0)
    QTest.mousePress(dialog.windowHandle(), Qt.LeftButton, pos=point)
    QTest.mouseMove(dialog.windowHandle(), end)
    QTest.mouseRelease(dialog.windowHandle(), Qt.LeftButton, pos=end)
    flush(app)
    assert space.cards["source"].width() == old["source"].width() + 78
    assert space.cards["result"].width() == old["result"].width() - 78
    geometry(dialog)

    anchors = {}
    for key in ("source", "result", "reference"):
        top_click(space.toggles[key])
        flush(app)
        assert key not in space.cards and len(space.cards) == 2
        anchors[key] = space.restore[key].mapTo(dialog, QPoint())
        capture(dialog, "fold-" + key)
        top_click(space.restore[key])
        flush(app)
        assert space.panel is panel and panel.output.item(8, 0).text() == "合计"
    for key in ("reference", "result", "source"):
        top_click(space.toggles[key])
        flush(app)
        assert anchors[key] == space.restore[key].mapTo(dialog, QPoint())
    assert not space.cards
    for key in anchors:
        top_click(space.restore[key])
        flush(app)
    assert len(space.cards) == 3

    top_click(space.panes["source"].menu_button)
    flush(app)
    menu = app.activePopupWidget()
    action, = menu.actions()
    assert action.text() == "右移原图"
    QTest.mouseClick(menu.windowHandle(), Qt.LeftButton, pos=menu.actionGeometry(action).center())
    flush(app)
    assert space.cards["source"].left() > space.cards["result"].right()
    assert dialog._review.document.cell(1, 0).text == "Hardcover book"
    geometry(dialog)
    space.swap("source", "result")
    space.reset()
    dialog.resize(dialog.minimumSize())
    capture(dialog, "minimum")
    top_click(dialog._mode_bar._buttons["text"])
    flush(app)
    assert space.panel is None
    pane = dialog.text_pane
    pane._layouts.set_current_value("single")
    flush(app)
    geometry(dialog)
    pane._layouts.set_current_value("paragraph")
    flush(app)
    top_click(pane._translate)
    wait(app, lambda: space.panel.task is None, "正文没有翻译完成")
    flush(app)
    check_wheel(dialog)
    space.reset()
    space.panel._state("未完成 · 离线翻译服务已断开，已有内容仍可复制。", error=True)
    assert space.panel.error.palette().windowText().color() == QColor(T.GEMINI[mode]["error"])
    capture(dialog, "text-error")
    top_click(space.toggles["reference"])
    flush(app)
    dialog.show_page(1)
    flush(app)
    assert space.panel is None and not space.restore["reference"].isVisible()
    close(app, dialog)


if __name__ == "__main__":
    OUTPUT.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with (patch("settings.get_settings", return_value=settings),
              patch("translation.is_installed", return_value=True),
              patch("translation.TranslationClient.translate", side_effect=translate)):
            for mode in ("light", "dark"):
                check(mode, settings)
    app.aboutToQuit.emit()
    print("PASS 分栏、调宽、换位、折叠恢复、独立缩放、整窗明暗截图", OUTPUT)
