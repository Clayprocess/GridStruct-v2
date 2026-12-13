"""截图里的识别卡片：全文可改、与截图双向定位、按键归属、改过再标注、复制文字，及工具条圆角与明暗截图。
另有 OCR 状态契约：9 种 OCRState 的取值、stateChanged 收到的文本，以及截图工具条和贴图对每种状态的表现。

不跑 OCR 模型、不用用户截图：合成图 + 手写识别结果，经 adopt_document 交给截图窗口。
"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QPushButton
from PySide6.QtTest import QTest
from styles import apply_theme, tokens as T

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "ocr-capture-card"


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def sample():
    pixmap = QPixmap(560, 220)
    pixmap.fill(QColor("#ffffff"))
    with QPainter(pixmap) as painter:
        painter.setPen(QColor("#18181b"))
        painter.drawText(20, 40, "Invoice 2026")
        painter.drawText(20, 80, "Amount: 120.00")
        painter.drawText(20, 120, "Tax: 6.00")
    return pixmap


def records():
    from ocr import OCRResult
    return [OCRResult(QRect(16, 24, 200, 22), "Invoice 2026", .98),
            OCRResult(QRect(16, 64, 200, 22), "Amount: 12O.OO", .62),
            OCRResult(QRect(16, 104, 120, 22), "Tax: 6.00", .99)]


def open_window(app, pixmap, at=QPoint(200, 120), mode="light"):
    from annotate import AnnotationWindow
    from ocr import OCRDocument
    window = AnnotationWindow(pixmap, at, mode)
    window.show()
    flush(app)
    document = OCRDocument(records(), window._render())
    assert window._ocr.adopt_document(document, window._render())
    flush(app)
    return window, document


# OCR 状态契约：改 OCRState 或界面判断前先改这张表，改完这里仍要通过。
# 值是旧版就在用的字符串（stateChanged、诊断日志、旧比较都依赖它）；waiting 显示转圈和“取消”，retryable 显示“重试”。
STATE_CONTRACT = {
    "idle": (False, False),
    "queued": (True, False),
    "loading": (True, False),
    "recognizing": (True, False),
    "completed": (False, False),
    "empty": (False, False),
    "failed": (False, True),
    "timeout": (False, True),
    "cancelled": (False, True),
}


def check_state_contract(app):
    from ocr import OCRState
    import pin
    assert [state.value for state in OCRState] == list(STATE_CONTRACT), \
        f"OCRState 增删或改名了，先更新 STATE_CONTRACT 和各界面：{[state.value for state in OCRState]}"
    for state in OCRState:
        assert str(state) == f"{state}" == state.value == state, f"{state!r} 的文本不再是原来的值"
        assert (state.waiting, state.retryable) == STATE_CONTRACT[state.value], f"{state.value} 的界面分类变了"

    window, _ = open_window(app, sample())
    toolbar = window._toolbar
    received = []
    window._ocr.stateChanged.connect(received.append)
    with patch("pin._auto_recognize"):
        pinned = pin.show_pin(sample())
    flush(app)
    pinned._ensure_ocr_controller()
    durations = []
    pinned._show_hud = lambda _text, duration=T.PIN_HUD_MS: durations.append(duration)
    for value, (waiting, retryable) in STATE_CONTRACT.items():
        state = OCRState(value)
        # 走控制器的真实出口：stateChanged 给旧接收方，statusChanged 驱动工具条和贴图。
        window._ocr._set_state(state, f"状态 {value}")
        pinned._ocr_controller._set_state(state, f"状态 {value}")
        flush(app)
        signal = received[-1]
        assert type(signal) is str and signal == value, f"stateChanged(str) 收到的不是原来的文本：{signal!r}"
        shown = (not toolbar._ocr_spinner.isHidden(), not toolbar._ocr_buttons["ocr_cancel"].isHidden(),
                 not toolbar._ocr_buttons["ocr"].isHidden())
        assert shown == (waiting, waiting, retryable), f"{value}：工具条（转圈, 取消, 重试）显示为 {shown}"
        assert (durations[-1] == 0) == waiting, f"{value}：贴图提示应在等待时常驻、结束后淡出"
    window._ocr._set_state(OCRState.IDLE, "")
    window.close()
    pinned._allow_close = True
    pinned.close()
    flush(app)


def check_direct_copy(app):
    from settings import get_settings
    settings = get_settings()
    settings.setValue("ocr/direct_copy", True)
    window, _ = open_window(app, sample())
    controller = window._ocr
    with patch.object(controller._service, "requested"):
        for automatic in (True, False):
            app.clipboard().setText("保留")
            controller.start(window._render(), automatic=automatic)
            controller._finished(controller._request, records(), "")
            flush(app)
            assert app.clipboard().text() == ("保留" if automatic else controller.document.text())
            assert ("已复制全文" in window._toolbar._ocr_status.text()) == (not automatic)
    copied = app.clipboard().text()
    controller.document.set_layout("lines")
    assert "已复制全文" not in window._toolbar._ocr_status.text()
    assert app.clipboard().text() == copied
    settings.remove("ocr/direct_copy")
    window._toolbar._open_workbench.click()
    assert not window.isVisible()
    dialog = controller._dialogs[-1]
    flush(app)
    assert dialog.isVisible() and dialog.entry_document is controller.document
    dialog.close()
    flush(app)


def check_card(app):
    window, document = open_window(app, sample())
    panel = window._toolbar
    editor = panel.ocr_editor
    # 识别出文字：卡片展开成全文，排版默认“段落”，待核对 1 处，可点截图定位。
    assert panel.ocr_document is document and editor.isVisible()
    assert editor.toPlainText() == document.text() and panel._ocr_layout.currentData() == "paragraph"
    assert panel._ocr_status.text() == "已识别 3 处文字", panel._ocr_status.text()
    assert panel._ocr_pending.text() == "待核对 1 处" and panel._ocr_pending.isVisible()
    assert "定位" in panel._ocr_hint.text()
    assert panel._ocr_hint.text() == "点原图定位，Ctrl+C 仅复制选区"
    assert [b.text() for b in panel._ocr_feedback.findChildren(QPushButton)] == [
        "复制全文", "工作台"]
    assert "结束截图" in panel._copy_full.toolTip() and "结束截图" in panel._open_workbench.toolTip()
    # 卡片在主条下方，整条不压住选区。
    assert panel._ocr_feedback.mapTo(panel, QPoint()).y() > panel._button_row.mapTo(panel, QPoint()).y()
    assert panel.geometry().top() > window.geometry().bottom()
    assert panel._row_rect(panel._ocr_feedback).top() - panel._row_rect(panel._button_row).bottom() - 1 == 6
    # 点截图上的字（文字层定位）→ 全文光标跳过去；全文里挪光标 → 截图上那行高亮。
    amount = document.results[1].item_id
    document.focus((document.results[2].item_id,))
    start = next(span[0] for span in editor.spans if span[2].item_id == document.results[2].item_id)
    assert editor.textCursor().position() == start
    cursor = editor.textCursor()
    cursor.setPosition(next(span[0] for span in editor.spans if span[2].item_id == amount) + 1)
    editor.setTextCursor(cursor)
    assert document.focused_ids == (amount,)
    assert [item._focused for item in window._text_layer.childItems()] == [False, True, False]
    # F8 跳到低置信度那处。
    cursor.setPosition(0)
    editor.setTextCursor(cursor)
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key_F8)
    assert editor.textCursor().position() == next(span[0] for span in editor.spans if span[2].item_id == amount)

    # 在全文里打字：Shift+1 打出“!”不切工具，Enter 换行不结束截图，Ctrl+Z 撤销的是文字。
    cursor.movePosition(cursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key_Exclam, Qt.ShiftModifier)
    assert panel.selected_tool() is None and window._canvas.tool_id in ("", None), window._canvas.tool_id
    QTest.keyClick(editor, Qt.Key_Return)
    QTest.keyClicks(editor, "ok")
    assert window.isVisible() and document.draft is not None and document.draft.endswith("\nok"), document.draft
    assert "已修改" in panel._ocr_edit_hint.text()
    QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
    assert not editor.toPlainText().endswith("ok")
    QTest.keyClicks(editor, "ok")

    # 改过再换排版要确认：取消则不变。
    with patch("ocr.editor.ask_confirmation", return_value=False) as asked:
        panel._ocr_layout.setCurrentIndex(panel._ocr_layout.findData("lines"))
        panel._choose_ocr_layout(panel._ocr_layout.currentIndex())
        assert asked.called and document.layout == "paragraph" and panel._ocr_layout.currentData() == "paragraph"
        assert asked.call_args.kwargs["destructive"] is True
        assert document.draft.endswith("ok")

    panel._collapse.click()
    flush(app)
    assert not panel._ocr_feedback.isVisible()
    with patch.object(window._ocr, "start") as start_ocr:
        panel._buttons["ocr"].click()
        flush(app)
        assert panel._ocr_feedback.isVisible() and panel.ocr_document is document
        assert editor.toPlainText() == document.draft and not start_ocr.called

    # 改过字时 Esc 要确认，提示里说清楚丢的是文字；取消就留在截图里。
    with patch("annotate.window._confirm_exit", return_value=False) as confirm:
        QTest.keyClick(editor, Qt.Key_Escape)
        assert confirm.called and "已修改的识别文字" in confirm.call_args.args[1] and window.isVisible()

    # 重新识别会丢掉改过的字，先确认。
    with patch("annotate.window.ask_confirmation", return_value=False) as asked, \
            patch.object(window._ocr, "start") as start_ocr:
        window.trigger_action("ocr")
        assert asked.called and not start_ocr.called
        assert asked.call_args.kwargs["destructive"] is True

    # 改过字再标注：文字保留、可复制，不再和截图定位。
    window.select_tool("rect")
    flush(app)
    assert window._text_layer is None and panel.ocr_document is document and editor.isVisible()
    assert "定位" not in panel._ocr_hint.text() and panel._ocr_status.text().startswith("已切换到标注")
    window._image_changed()
    assert window._ocr.document is document and panel.ocr_document is document
    assert "文字与原图不再联动" in panel._ocr_status.text()

    # 复制改过的全文并结束截图，不发图片输出。
    finished = []
    window.finished.connect(finished.append)
    panel._copy_full.click()
    assert QApplication.clipboard().text() == document.draft and not finished
    flush(app)

    # 没改过就标注：照旧作废，卡片收成一行状态。
    window, document = open_window(app, sample())
    window.select_tool("rect")
    window._image_changed()
    assert window._ocr.document is None and window._toolbar.ocr_document is None
    assert not window._toolbar.ocr_editor.isVisible() and "请重新识别文字" in window._toolbar._ocr_status.text()
    window.close()
    flush(app)


def check_short(app):
    # 矮选区仍占满画布；1px 蓝色外框不挤占源图，也不引入上下白边。
    pixmap = QPixmap(420, 30)
    pixmap.fill(QColor("#1e2a4a"))
    window, _document = open_window(app, pixmap)
    for _stage in ("adopted", "status only"):
        assert window._canvas.size() == pixmap.size(), window._canvas.size()
        assert window.width() == pixmap.width() + 2 and window.height() == pixmap.height() + 2
        image = window.grab().toImage()
        for y in (0, image.height() - 1):
            assert image.pixelColor(image.width() // 2, y) == QColor(T.IMAGE_EDGE_COLOR)
        for y in (1, image.height() - 2):
            assert image.pixelColor(image.width() // 2, y) == pixmap.toImage().pixelColor(0, 0)
        window._ocr.invalidate("截图内容已更改，请重新识别文字。")
        flush(app)
    window.close()
    flush(app)


def check_flip(app):
    # 选区靠屏幕底边：下方连卡片放不下，整条翻到选区上方，卡片在主条外侧。
    screen = app.primaryScreen().availableGeometry()
    pixmap = QPixmap(500, 140)
    pixmap.fill(QColor("#ffffff"))
    window, _document = open_window(app, pixmap, QPoint(200, screen.bottom() - 220))
    panel = window._toolbar
    assert panel.geometry().bottom() < window.geometry().top(), (panel.geometry(), window.geometry())
    assert panel._ocr_feedback.mapTo(panel, QPoint()).y() < panel._button_row.mapTo(panel, QPoint()).y()
    window.close()
    flush(app)


def check_tall_card(app):
    from annotate import AnnotationWindow
    from ocr import OCRDocument, OCRResult
    screen = app.primaryScreen().availableGeometry()
    anchor = screen.center() - QPoint(320, 24)
    window = AnnotationWindow(sample(), screen.topLeft(), toolbar_pos=anchor)
    window.show()
    QTest.qWait(T.MOTION_BASE + 50)
    flush(app)
    panel = window._toolbar
    before = panel._button_row.mapToGlobal(QPoint())
    lines = [OCRResult(QRect(10, 10 * i, 480, 9), "Invoice amount " * 5, .9) for i in range(20)]
    document = OCRDocument(lines, window._render())
    assert window._ocr.adopt_document(document, window._render())
    flush(app)
    window.select_tool("arrow")
    flush(app)
    assert panel._button_row.mapToGlobal(QPoint()) == before
    assert screen.contains(panel.geometry()), (screen, panel.geometry())
    assert panel.ocr_editor.verticalScrollBar().maximum() > 0

    # 主条手拖到屏幕中间，再把紧凑段落切换为十行原文。
    panel.set_manual_position(QPoint(anchor.x(), screen.center().y() - 19))
    panel.set_position_near(window.geometry())
    lines = [OCRResult(QRect(10, 18 * i, 480, 16), "Invoice", .9) for i in range(10)]
    document = OCRDocument(lines, window._render())
    assert window._ocr.adopt_document(document, window._render())
    flush(app)
    window.select_tool("arrow")
    flush(app)
    assert panel._options.isVisible()
    assert document.layout == "paragraph"
    before = panel._button_row.mapToGlobal(QPoint())
    short_height = panel.ocr_editor.height()
    assert screen.contains(panel.geometry()), (screen, panel.geometry())
    # 标题与操作合为一行后，默认离屏桌面已能放下十行。固定可用区以稳定触发压缩。
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
        limit = QRect(screen.left(), before.y() - 260, screen.width(), 560)
        screen_at.return_value.availableGeometry.return_value = limit
        panel._choose_ocr_layout(panel._ocr_layout.findData("lines"))
        flush(app)
        assert limit.contains(panel.geometry())
    assert document.layout == "lines" and panel.ocr_editor.height() > short_height
    assert panel._button_row.mapToGlobal(QPoint()) == before
    assert screen.contains(panel.geometry()), (screen, panel.geometry())
    assert panel.ocr_editor.height() < panel._ocr_preferred_height

    # 复位时选区下方只够压缩后的卡片，上方能放下完整卡片和箭头选项。
    selection = QRect(100, 550, 560, 100)
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
        screen_at.return_value.availableGeometry.return_value = limit
        panel.set_position_near(selection)
        compressed = panel.height() - panel._options.height() - panel._root_layout.spacing()
        missing = panel._ocr_preferred_height - panel.ocr_editor.height()
        taller = QRect(0, 0, 800, selection.bottom() + 8 + compressed + missing // 2)
        screen_at.return_value.availableGeometry.return_value = taller
        panel.reset_position()
        flush(app)
        assert taller.contains(panel.geometry())
        assert panel.geometry().bottom() < selection.top(), panel.geometry()
        assert panel.ocr_editor.height() == panel._ocr_preferred_height
    panel.set_manual_position(screen.topLeft() + QPoint(10, 10))
    panel.set_position_near(window.geometry())
    flush(app)
    assert panel.ocr_editor.height() == panel._ocr_preferred_height
    panel._choose_ocr_layout(panel._ocr_layout.findData("paragraph"))
    window.close()
    flush(app)


def check_corners(app):
    # 主条四角之外不能有不透明的方块：行容器以前按全局 QWidget 规则铺了方形底色，直角从圆角里露出来。
    from annotate.toolbar import FloatPanel
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        panel = FloatPanel(mode=mode)
        panel.set_position_near(QRect(100, 100, 600, 300))
        panel.show()
        flush(app)
        image = panel.grab().toImage()
        row = panel._button_row.geometry().translated(panel._button_row.parentWidget().mapTo(panel, QPoint()))
        assert row.height() == 44, row
        assert panel._buttons["confirm"].text() == "复制截图"
        for key, button in panel._buttons.items():
            assert button.iconSize().width() == 18 and not button.icon().isNull(), key
            assert button.toolButtonStyle() == Qt.ToolButtonIconOnly and button.property("class") == "ghost"
            assert button.width() == button.height() == 32, (key, button.size())
        for caret in panel._carets:
            menu = caret.menu()
            menu.popup(QPoint())
            action = menu.actions()[-1]
            menu.setActiveAction(action)
            flush(app)
            assert all(not item.icon().isNull() for item in menu.actions())
            rect = menu.actionGeometry(action)
            assert menu.grab().toImage().pixelColor(rect.left() + 2, rect.center().y()) == QColor(T.GEMINI[mode]["hover"])
            menu.close()
        for corner in (row.topLeft(), row.topRight(), row.bottomLeft(), row.bottomRight()):
            assert image.pixelColor(corner).alpha() < 128, (mode, corner, image.pixelColor(corner).name())
        # 卡片正中是底色，阴影在卡片下方而不是一整块实心带。
        assert image.pixelColor(row.center().x(), row.top() + 3) == QColor(T.GEMINI[mode]["sheet"])
        below = image.pixelColor(row.center().x(), row.bottom() + 4)
        assert 0 < below.alpha() < 40, below.alpha()
        panel.close()
        panel.deleteLater()
        flush(app)


def screenshots(app):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        app.setProperty("theme_mode", mode)
        window, document = open_window(app, sample(), mode=mode)
        document.focus((document.results[1].item_id,))
        flush(app)
        panel = window._toolbar
        top = window.geometry().united(panel.geometry())
        canvas = QPixmap(top.width() + 40, top.height() + 40)
        canvas.fill(QColor("#949495" if mode == "light" else "#19191b"))
        with QPainter(canvas) as painter:
            origin = QPoint(20, 20) - top.topLeft()
            painter.drawPixmap(window.geometry().topLeft() + origin, window.grab())
            painter.drawPixmap(panel.geometry().topLeft() + origin, panel.grab())
        assert canvas.save(str(OUTPUT / f"card-{mode}.png"))
        with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
            for width in (480, 512):
                area = QRect(0, 0, width, 800)
                screen_at.return_value.availableGeometry.return_value = area
                panel.set_position_near(window.geometry())
                flush(app)
                hint = panel._ocr_hint
                for widget in (panel._ocr_pending, panel._ocr_buttons["ocr_next"], hint):
                    assert widget.isVisible() and widget.visibleRegion().boundingRect() == widget.rect()
                    assert area.contains(QRect(widget.mapToGlobal(QPoint()), widget.size()))
                assert hint.fontMetrics().horizontalAdvance(hint.text()) <= hint.contentsRect().width()
        window.close()
        flush(app)


def main():
    app = QApplication.instance() or QApplication([])
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for filename in ("arial.ttf", "msyh.ttc"):
        QFontDatabase.addApplicationFont(str(fonts / filename))
    app.setFont(QFont("Microsoft YaHei UI", 10))
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            check_state_contract(app)
            check_direct_copy(app)
            check_card(app)
            check_short(app)
            check_flip(app)
            check_tall_card(app)
            check_corners(app)
            screenshots(app)
        finally:
            # 没进事件循环不会发 aboutToQuit，手动让 OCR 服务线程收尾，否则进程退出时 Qt 中止（退出码 134）。
            app.aboutToQuit.emit()
    print("PASS: OCR state contract: 9 states keep their text, stateChanged stays str, toolbar/pin show waiting/retry per state")
    print("PASS: manual direct copy, automatic OCR preserves clipboard, detached workbench, tall card at manual anchor")
    print("PASS: card shows editable full text, layout/pending/F8, locate both ways with the screenshot")
    print("PASS: typing keys stay in the text box, Esc/re-OCR/re-layout confirm when edited, copy text ends capture")
    print("PASS: edited text survives annotating (no locate), unedited is invalidated; flips above when no room")
    print("PASS: toolbar corners have no square backgrounds, soft shadow; short selections get no white bars")
    print(f"Screenshots: {OUTPUT}")


if __name__ == "__main__":
    main()
