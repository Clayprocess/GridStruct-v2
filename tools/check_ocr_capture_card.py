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
from PySide6.QtWidgets import QAbstractButton, QApplication, QListView
from PySide6.QtTest import QTest
from styles import apply_theme, tokens as T
from ui import AppButton, AppDropdown, TranslationPreview

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "capture_ocr_polish"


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
# 值是旧版就在用的字符串（stateChanged、诊断日志、旧比较都依赖它）；waiting 显示进度条和“取消”，retryable 显示“重试”。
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
        shown = (not toolbar._ocr_progress.isHidden(), not toolbar._ocr_buttons["ocr_cancel"].isHidden(),
                 not toolbar._ocr_buttons["ocr"].isHidden())
        assert shown == (waiting, waiting, retryable), f"{value}：工具条（进度条, 取消, 重试）显示为 {shown}"
        assert (durations[-1] == 0) == waiting, f"{value}：贴图提示应在等待时常驻、结束后淡出"
    window._ocr._set_state(OCRState.IDLE, "")
    window.close()
    pinned._allow_close = True
    pinned.close()
    flush(app)


def check_loading(app):
    from annotate import AnnotationWindow
    from ocr import OCRState
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        window = AnnotationWindow(sample(), QPoint(80, 60), mode)
        window.show()
        panel, controller = window._toolbar, window._ocr
        with patch.object(controller._service, "requested"):
            for animate in (True, False):
                with patch("ui.motion.motion_enabled", return_value=animate):
                    QTest.mouseClick(panel._buttons["ocr"], Qt.LeftButton)
                    controller._enter_stage(OCRState.RECOGNIZING)
                    flush(app)
                    assert not panel._ocr_status.isVisible()
                    progress = panel._ocr_progress
                    cancel = panel._ocr_buttons["ocr_cancel"]
                    assert progress.isVisible() and "正在识别文字" in progress.accessibleName()
                    assert progress.height() <= 4 and progress.width() > cancel.width()
                    assert isinstance(cancel, AppButton) and cancel.kind == "secondary"
                    assert cancel.isVisible() and cancel.height() == 32
                    assert panel._ocr_feedback.width() == panel._button_row.width()
                    before = progress.grab().toImage()
                    QTest.qWait(180)
                    assert (before != progress.grab().toImage()) == animate
                    if animate:
                        assert panel.grab().save(str(OUTPUT / f"{mode}-loading.png"))
                    QTest.mouseClick(cancel, Qt.LeftButton)
                    flush(app)
                    assert controller.state is OCRState.CANCELLED and not progress.isVisible()
                    assert panel._ocr_status.isVisible() and "已取消" in panel._ocr_status.text()
                    assert panel._ocr_buttons["ocr"].isVisible() and window.isVisible()
        window.close()
        flush(app)
    apply_theme(app, "light")


def check_font_picker(app):
    from annotate import AnnotationWindow
    window = AnnotationWindow(sample(), QPoint(80, 60))
    window.show()
    # Windows 离屏插件没有完整字体库，用长名称和足以滚动的列表验收实际可见宽度。
    longest = "Source Han Sans Traditional Chinese ExtraLight"
    families = ["Microsoft YaHei UI", longest, *(f"Family {i}" for i in range(80))]
    with patch.object(QFontDatabase, "families", return_value=families):
        window.select_tool("text")
        flush(app)
        font = window._toolbar._options.findChild(AppDropdown)
        assert font and font.accessibleName() == "字体"
        QTest.mouseClick(font, Qt.LeftButton)
        flush(app)
        popup = app.activePopupWidget()
        view = popup.findChild(QListView)
        assert view.verticalScrollBar().isVisible()
        assert app.primaryScreen().availableGeometry().contains(popup.frameGeometry())
        index = view.model().index(font.values.index(longest), 0)
        view.scrollTo(index)
        flush(app)
        item = view.visualRect(index)
        assert view.viewport().height() % item.height() == 0
        text_width = item.width() - 2 * T.GEMINI_METRICS["medium"]
        assert view.fontMetrics().elidedText(longest, Qt.ElideRight, text_width) == longest
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=item.center())
        flush(app)
        assert window._canvas.style.font_family == font.current_value == longest
        assert longest in font.toolTip() and not popup.isVisible()
        with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at:
            area = QRect(0, 0, 360, 800)
            screen_at.return_value.availableGeometry.return_value = area
            window._toolbar.set_position_near(window.geometry())
            flush(app)
            assert area.contains(window._toolbar.geometry())
            assert font.visibleRegion().boundingRect() == font.rect()
        window.select_tool("arrow")
        for confirm in ("click", "enter", "escape", "change"):
            window.select_tool("text")
            QTest.qWait(T.MOTION_BASE + 50)
            flush(app)
            panel = window._toolbar
            font = panel._options.findChild(AppDropdown)
            assert font.current_value == longest
            changes = []
            font.value_changed.connect(changes.append)
            QTest.mouseClick(panel.windowHandle(), Qt.LeftButton, pos=font.mapTo(panel, font.rect().center()))
            flush(app)
            popup = app.activePopupWidget()
            view = popup.findChild(QListView)
            assert view.hasFocus() and view.currentIndex().data() == longest
            if confirm == "click":
                QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(view.currentIndex()).center())
            else:
                if confirm == "change":
                    QTest.keyClick(view, Qt.Key_Down)
                QTest.keyClick(view, Qt.Key_Escape if confirm == "escape" else Qt.Key_Return)
            flush(app)
            assert not popup.isVisible() and window._canvas.tool_id == "text"
            assert changes == (["Family 0"] if confirm == "change" else [])
            assert window._canvas.style.font_family == (changes[0] if changes else longest)
            # 必须按实际焦点投递，直接给画布送键会掩盖焦点仍留在隐藏弹窗的问题。
            assert app.focusWidget() is window._canvas, confirm
            QTest.keyClick(app.focusWindow(), Qt.Key_1)
            flush(app)
            assert window._canvas.tool_id == "rect", confirm
    window.close()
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
            assert ("已复制全文" in window._toolbar.ocr_editor.status.text()) == (not automatic)
    copied = app.clipboard().text()
    controller.document.set_layout("lines")
    assert "已复制全文" not in window._toolbar.ocr_editor.status.text()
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
    assert editor.toPlainText() == document.text() and panel._ocr_layout.current_value == "paragraph"
    assert not panel._ocr_status.isVisible()
    assert editor.status.text() == "已识别 3 处文字" and editor.status.isVisible()
    assert editor.status.x() == 0 and editor.status.y() > editor.viewport().geometry().bottom()
    assert panel._ocr_pending.text() == "待核对 1 处" and panel._ocr_pending.isVisible()
    assert isinstance(panel._ocr_layout, AppDropdown)
    total = editor._footer.total
    assert isinstance(total, AppButton) and total.isVisible() and total.text() == "求和 2,032.00"
    buttons = [b for b in panel._ocr_feedback.findChildren(QAbstractButton)
               if b.isVisible() and b not in (panel._ocr_layout, total)]
    assert all(isinstance(b, AppButton) and b.height() == 32 for b in buttons)
    assert {b.text() for b in buttons} == {"翻译", "工作台", "复制全文", "收起识别卡片", "下一处 (F8)"}
    assert [b for b in buttons if b.kind == "primary"] == [panel._copy_full]
    assert panel._open_workbench.kind == panel._translate.kind == "secondary"
    assert panel._ocr_feedback.width() == panel._button_row.width()
    assert panel._collapse._symbol == "collapse"
    assert panel._collapse.kind == "icon" and panel._collapse.width() == 32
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

    # 在全文里打字：字母和数字不触发截图命令，Enter 换行不结束截图，Ctrl+Z 撤销的是文字。
    cursor.movePosition(cursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    QTest.keyClicks(editor, "owtplrc1234567!")
    assert editor.toPlainText().endswith("owtplrc1234567!")
    assert panel.selected_tool() is None and window._canvas.tool_id in ("", None), window._canvas.tool_id
    QTest.keyClick(editor, Qt.Key_Return)
    QTest.keyClicks(editor, "ok")
    assert window.isVisible() and document.draft is not None and document.draft.endswith("\nok"), document.draft
    assert "已修改" in editor.status.text()
    QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
    assert not editor.toPlainText().endswith("ok")
    QTest.keyClicks(editor, "ok")

    # 改过再换排版要确认：取消则不变。
    with patch("ocr.editor.ask_confirmation", return_value=False) as asked:
        QTest.keyClick(panel._ocr_layout, Qt.Key_Return)
        view = app.activePopupWidget().findChild(QListView)
        QTest.keyClick(view, Qt.Key_Down)
        QTest.keyClick(view, Qt.Key_Return)
        asked.assert_called_once()
        assert document.layout == "paragraph" and panel._ocr_layout.current_value == "paragraph"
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
    assert panel._ocr_status.isVisible() and panel._ocr_status.text().startswith("已切换到标注")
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
    from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
    from ocr import OCRDocument

    # 选区靠屏幕底边：下方连卡片放不下，整条翻到选区上方，卡片在主条外侧。
    screen = app.primaryScreen().availableGeometry()
    pixmap = QPixmap(500, 140)
    pixmap.fill(QColor("#ffffff"))
    window, _document = open_window(app, pixmap, QPoint(200, screen.bottom() - 220))
    panel = window._toolbar
    assert panel.geometry().bottom() < window.geometry().top(), (panel.geometry(), window.geometry())
    assert panel._ocr_feedback.mapTo(panel, QPoint()).y() < panel._button_row.mapTo(panel, QPoint()).y()
    # 原文和译文同时展开，上下都放不下时利用左右空位。工作区原点可以为负。
    with patch("annotate.toolbar.QGuiApplication.screenAt") as screen_at, \
            patch("translation.is_installed", return_value=False):
        desktop = QRect(-2200, -120, 2200, 1000)
        screen_at.return_value.availableGeometry.return_value = desktop
        panel._translate.click()
        flush(app)
        preview = panel._ocr_feedback.findChild(TranslationPreview)
        preview.output.setPlainText("译文\n" * 80)
        wide = QRect(desktop.left() + 40, desktop.top() + 410, desktop.width() - 80, 420)
        panel.set_position_near(wide)
        assert desktop.contains(panel.geometry()) and panel.geometry().bottom() < wide.top(), panel.geometry()
        panel._ocr_size = panel._ocr_feedback.size()
        panel._ocr_size.setWidth(panel._button_row.width() + 180)
        for x in (desktop.left() + 100, desktop.right() - 650):
            tall = QRect(x, desktop.top() + 150, 550, 700)
            panel.set_position_near(tall)
            assert desktop.contains(panel.geometry()) and not panel.geometry().intersects(tall), panel.geometry()
            assert panel.main_position().x() == panel.x()
        panel.set_manual_position(tall.topLeft())
        panel.set_position_near(tall)
        assert panel.main_position() == tall.topLeft()
    window.close()
    flush(app)

    # 从框选交接的主条仍应自动避让原图；只有用户拖过的位置才固定。
    frame = QPixmap(screen.size())
    frame.fill(T.PAPER_BACKGROUND)
    capture = DesktopCapture([ScreenFrame(app.primaryScreen(), screen, frame, screen.topLeft())])
    region = QRect(screen.left() + 80, screen.bottom() - 230, 500, 140)
    for dragged in (False, True):
        flow = ScreenshotFlow(app)
        with patch("capture.flow.capture_virtual_desktop", return_value=capture):
            flow.start()
        try:
            flow._win._set_selection(region)
            panel = flow._panel
            if dragged:
                panel.move(panel.pos() + QPoint(12, 0))
                panel.keep_position()
            origin = panel.main_position()
            panel._buttons["geo"].click()
            assert panel.main_position() == origin
            image = flow._ann._render()
            assert flow._ann._ocr.adopt_document(OCRDocument(records(), image), image)
            flush(app)
            if dragged:
                assert panel.main_position() == origin
            else:
                assert panel.geometry().bottom() < region.top(), (panel.geometry(), region)
        finally:
            flow.cancel()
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
        panel._ocr_layout.set_current_value("lines")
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
    panel._ocr_layout.set_current_value("paragraph")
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


def check_layout_popup(app, panel, mode, *, screenshot=False):
    QTest.mouseClick(panel._ocr_layout, Qt.LeftButton)
    popup = app.activePopupWidget()
    view = popup.findChild(QListView)
    view.setCurrentIndex(view.model().index(1, 0))
    flush(app)
    assert view.model().stringList() == ["智能分段", "原样换行", "合并为一行"]
    image = view.viewport().grab().toImage()
    y = round(view.visualRect(view.currentIndex()).center().y() * image.devicePixelRatio())
    expected = QColor(T.GEMINI[mode]["optionHighlight"])
    assert sum(image.pixelColor(x, y) == expected for x in range(image.width())) > image.width() // 3
    assert popup.grab().toImage().pixelColor(0, 0).alpha() == 0
    if screenshot:
        area = panel.geometry().united(popup.geometry())
        canvas = QPixmap(area.size())
        canvas.fill(QColor(T.GEMINI[mode]["sidebar"]))
        with QPainter(canvas) as painter:
            for window in (panel, popup):
                painter.drawPixmap(window.pos() - area.topLeft(), window.grab())
        assert canvas.save(str(OUTPUT / f"{mode}-dropdown.png"))
    QTest.keyClick(view, Qt.Key_Escape)
    assert not popup.isVisible() and panel.isVisible()


def check_switches(app, window, mode):
    from ocr import OCRDocument, OCRResult
    panel = window._toolbar
    lines = [OCRResult(QRect(12, i * 10, 500, 9), f"Invoice {i + 1}    Amount 120.00    Tax 6.00", .99)
             for i in range(20)]
    document = OCRDocument(lines, window._render())
    assert window._ocr.adopt_document(document, window._render())
    panel._ocr_layout.set_current_value("lines")
    flush(app)
    bar = panel.ocr_editor.verticalScrollBar()
    assert bar.isVisible() and bar.width() == 6 and bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    shot = panel.grab().toImage()
    assert shot.save(str(OUTPUT / f"{mode}-expanded.png"))
    # 直接在整张卡片取样，排除透明轨道下面露出系统点阵的情况。
    for y in (*range(10), *range(bar.height() - 10, bar.height())):
        for x in range(bar.width()):
            point = bar.mapTo(panel, QPoint(x, y)) * shot.devicePixelRatio()
            assert shot.pixelColor(point) == QColor(T.GEMINI[mode]["sheet"]), (mode, point, shot.pixelColor(point).name())
    center = bar.mapTo(panel, bar.rect().center()) * shot.devicePixelRatio()
    assert shot.pixelColor(center) == QColor(T.GEMINI[mode]["scrollThumb"])
    QTest.mouseClick(panel._collapse, Qt.LeftButton)
    flush(app)
    assert panel._ocr_feedback.isHidden()
    assert panel.grab().save(str(OUTPUT / f"{mode}-collapsed.png"))
    QTest.mouseClick(panel._buttons["ocr"], Qt.LeftButton)
    flush(app)
    assert panel.ocr_document is document and panel.ocr_editor.isVisible()
    check_layout_popup(app, panel, mode, screenshot=True)
    for row, value in ((2, "single"), (0, "paragraph")):
        QTest.mouseClick(panel._ocr_layout, Qt.LeftButton)
        view = app.activePopupWidget().findChild(QListView)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(view.model().index(row, 0)).center())
        assert document.layout == value and panel._ocr_layout.current_value == value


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
                assert panel._ocr_feedback.width() == panel._button_row.width()
                status = panel.ocr_editor.status
                for widget in (panel._ocr_pending, panel._ocr_buttons["ocr_next"], status):
                    assert widget.isVisible() and widget.visibleRegion().boundingRect() == widget.rect()
                    assert area.contains(QRect(widget.mapToGlobal(QPoint()), widget.size()))
                assert status.fontMetrics().horizontalAdvance(status.text()) <= status.contentsRect().width()
            area = QRect(0, 0, 360, 800)
            screen_at.return_value.availableGeometry.return_value = area
            panel.set_position_near(window.geometry())
            flush(app)
            assert status.geometry().right() < panel.ocr_editor._footer.x()
            for button in (panel._copy_full, panel._open_workbench, panel._collapse, panel._translate):
                assert area.contains(QRect(button.mapToGlobal(QPoint()), button.size()))
                assert panel.childAt(button.mapTo(panel, button.rect().center())) is button
        panel.set_position_near(window.geometry())
        check_switches(app, window, mode)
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
            check_loading(app)
            check_font_picker(app)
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
