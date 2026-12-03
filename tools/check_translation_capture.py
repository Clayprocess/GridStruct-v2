"""合成截图内 OCR 拖选与模拟翻译验收；不代表模型质量或 Windows 实机。"""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import sys
from threading import Event
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
import shiboken6
from annotate import AnnotationWindow
from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
from capture.flow import Phase
from ocr import OCRDocument, OCRResult
from styles import apply_theme
from styles import tokens as T
from translation import TranslationCancelled, TranslationError, TranslationService

OUTPUT = ROOT / ".scratch" / "translation-capture"
SOURCE = "1. Do not approve invoice A-001 for -1,250.00 yuan."
DRAFT = "人工修改的全文草稿；这里选中的文字就是本次翻译来源。"
COUNT = 0


def check(condition, message):
    global COUNT
    assert condition, message
    COUNT += 1


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def wait(app, condition):
    deadline = monotonic() + 3
    while not condition() and monotonic() < deadline:
        QTest.qWait(10)
        flush(app)
    check(condition(), "异步操作没有按时结束")


class FakeService:
    enabled = True

    def __init__(self):
        self.installed = True
        self.hold = self.late = False
        self.jobs = []
        self.install_calls = []

    def status(self):
        return "已安装合成验收模型" if self.installed else "未安装离线翻译模型"

    def translate(self, text, target, cancel):
        job = {"text": text, "target": target, "cancel": cancel, "release": Event(), "returned": Event()}
        self.jobs.append(job)
        try:
            if not self.installed:
                raise TranslationError("未安装离线翻译模型，请先导入模型包。")
            if self.hold:
                while not job["release"].wait(.01):
                    if cancel.is_set() and not self.late:
                        raise TranslationCancelled("已取消")
            return f"模拟译文 {len(self.jobs)}：不得批准 A-001，金额为 -1,250.00 元。"
        finally:
            job["returned"].set()

    def install(self, path, cancel):
        self.install_calls.append(path)
        if cancel.is_set():
            raise TranslationCancelled("已取消")
        self.installed = True
        return "合成模型安装完成"


def synthetic_desktop(app):
    geometry = app.primaryScreen().geometry()
    pixmap = QPixmap(geometry.size())
    pixmap.fill(QColor(T.LIGHT["background"]))
    painter = QPainter(pixmap)
    painter.setPen(QColor(T.LIGHT["foreground"]))
    font = QFont()
    font.setPixelSize(18)
    painter.setFont(font)
    painter.drawText(QPoint(24, 36), "合成文字/模拟翻译，非Windows实机")
    painter.drawText(QPoint(60, 130), SOURCE)
    painter.drawText(QPoint(60, 172), "2. The balance is not overdue.")
    painter.end()
    return DesktopCapture([ScreenFrame(app.primaryScreen(), geometry, pixmap, geometry.topLeft())])


@contextmanager
def capture(app, service, mode="light"):
    apply_theme(app, mode)
    directory = OUTPUT / mode
    directory.mkdir(parents=True, exist_ok=True)
    settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
    settings.setValue("config_version", 1)
    settings.setValue("capture/confirm_exit", False)
    settings.sync()
    shot = synthetic_desktop(app)
    constructor = lambda *args, **kwargs: AnnotationWindow(*args, **kwargs, translation_service=service)
    with ExitStack() as isolated:
        isolated.enter_context(patch("settings.storage.data_directory", return_value=directory))
        isolated.enter_context(patch("capture.flow.capture_virtual_desktop", return_value=shot))
        isolated.enter_context(patch("capture.flow.AnnotationWindow", side_effect=constructor))
        opened = isolated.enter_context(patch("ocr.controller.OCRController.show_results", side_effect=AssertionError("不应打开复核窗口")))
        table = isolated.enter_context(patch("table.open_table", side_effect=AssertionError("不应打开表格")))
        flow = ScreenshotFlow(app, mode)
        try:
            flow.start()
            flow._win._set_selection(QRect(40, 90, 650, 120))
            check(flow._win.confirm(), "合成选区未进入标注")
            ann = flow._ann
            flush(app)
            # 先落一笔合成标注，让后续“撤销历史不变”覆盖非空历史。
            ann.select_tool("rect")
            QTest.mousePress(ann._canvas.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(20, 100))
            QTest.mouseMove(ann._canvas.viewport(), QPoint(120, 112), 10)
            QTest.mouseRelease(ann._canvas.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(120, 112))
            flush(app)
            check(ann._canvas._undo.count() > 0, "没有建立可验证的标注撤销历史")
            pixels = ann._render()
            font = QFont()
            font.setPixelSize(18)
            metrics = QFontMetrics(font)
            results = [OCRResult(QRect(20, 40 - metrics.ascent(), metrics.horizontalAdvance(SOURCE), metrics.height()), SOURCE, .99),
                       OCRResult(QRect(20, 82 - metrics.ascent(), metrics.horizontalAdvance("2. The balance is not overdue."), metrics.height()),
                                 "2. The balance is not overdue.", .99)]
            document = OCRDocument(results, pixels)
            document.set_draft(DRAFT)
            check(ann._ocr.adopt_document(document, pixels), "合成 OCR 没有绑定到真实图像快照")
            QTest.mouseClick(ann._canvas.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(620, 100))
            flush(app)
            yield flow, ann, document, shot
            check(not opened.called and not table.called, "原地翻译跳转了工作台")
        finally:
            if isinstance(service, FakeService):
                for job in service.jobs:
                    job["release"].set()
            flow.cancel()
            QTest.qWait(30)
            flush(app)
            flow.deleteLater()
            flush(app)


def item_point(ann, item, index):
    block = item.document().begin()
    line = block.layout().lineAt(0)
    local = QPointF(line.cursorToX(index)[0], line.y() + line.height() / 2)
    return ann._canvas.mapFromScene(item.mapToScene(local))


def select_text(app, ann, start=3, end=17, item_index=0, *, enabled=True):
    item = ann._text_layer._items[item_index]
    first, last = item_point(ann, item, start), item_point(ann, item, end)
    ann.activateWindow()
    ann._canvas.setFocus()
    flush(app)
    viewport = ann._canvas.viewport()
    # 通过真实单击结束上一段选区，避免 Qt 把在旧选区边缘按下解释成拖动文字。
    QTest.mouseClick(viewport, Qt.LeftButton, Qt.NoModifier, item_point(ann, item, len(item.toPlainText()) - 1))
    QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, first)
    QTest.mouseMove(viewport, (first + last) / 2, 10)
    QTest.mouseMove(viewport, last, 10)
    flush(app)
    check(ann._toolbar.ocr_editor.isVisible(), "滑选期间全文卡被收起")
    QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, last)
    flush(app)
    selected = item.textCursor().selectedText()
    check(selected == item.toPlainText()[start:end], f"真实拖选文字不符：{selected!r}")
    check(ann._ocr_selected_text == selected and selected not in DRAFT, "选区使用了草稿而不是原始 OCR")
    check(ann._toolbar.ocr_translate.isVisible() == enabled, "翻译入口门槛不符")
    check(ann._toolbar.ocr_translate.isEnabled(), "有选区时入口未启用")
    return item, selected


def select_editor(app, ann, start=2, end=9):
    editor = ann._toolbar.ocr_editor
    editor.window().activateWindow()
    editor.setFocus()
    cursor = editor.textCursor()
    cursor.clearSelection()
    cursor.setPosition(start)
    first = editor.cursorRect(cursor).center()
    cursor.setPosition(end)
    last = editor.cursorRect(cursor).center()
    QTest.mousePress(editor.viewport(), Qt.LeftButton, Qt.NoModifier, first)
    QTest.mouseMove(editor.viewport(), (first + last) / 2, 10)
    QTest.mouseMove(editor.viewport(), last, 10)
    QTest.mouseRelease(editor.viewport(), Qt.LeftButton, Qt.NoModifier, last)
    flush(app)
    selected = editor.textCursor().selectedText().replace("\u2029", "\n")
    check(selected == editor.toPlainText()[start:end], f"卡内滑选文字不符：{selected!r}")
    check(ann._translation_selection[0] == "editor", "卡内新选区未成为最近活动来源")
    check(ann._toolbar.ocr_translate.isEnabled(), "卡内选中后翻译未启用")
    return selected


def check_header_width(app, mode):
    service = FakeService()
    with capture(app, service, mode) as (flow, ann, document, shot):
        toolbar = ann._toolbar
        for narrow in (False, True):
            if narrow:
                for key in ("longshot", "pin", "save", "eraser", "mosaic", "number", "text"):
                    if key in toolbar._buttons:
                        toolbar.hide_action(key)
            toolbar.set_ocr_translation_enabled(False)
            toolbar.set_position_near(ann.geometry())
            flush(app)
            toolbar.set_position_near(ann.geometry())
            flush(app)
            baseline = (toolbar.width(), toolbar._button_row.width(), toolbar._ocr_feedback.width())
            toolbar.set_ocr_translation_enabled(True)
            toolbar.set_position_near(ann.geometry())
            flush(app)
            toolbar.set_position_near(ann.geometry())
            flush(app)
            check((toolbar.width(), toolbar._button_row.width(), toolbar._ocr_feedback.width()) == baseline,
                  f"{'窄' if narrow else '普通'}卡新入口改变原布局：{baseline} → {(toolbar.width(), toolbar._button_row.width(), toolbar._ocr_feedback.width())}")
            button, caption, combo = toolbar.ocr_translate, toolbar._ocr_layout_caption, toolbar._ocr_layout
            check(button.isVisible() and button.width() > 0, "新入口在卡内不可见")
            check(button.geometry().right() < caption.geometry().left(), "入口覆盖了排版标签")
            check(caption.isVisible() and combo.isVisible() and combo.width() >= combo.minimumSizeHint().width(),
                  "原排版下拉被挤小或隐藏")
            check(toolbar.ocr_editor.isVisible(), "全文编辑框被收起")
            if narrow:
                composite(app, flow, ann, shot, f"{mode}-narrow.png")
        for requested in (320, toolbar.minimumSizeHint().width()):
            toolbar.set_ocr_translation_enabled(False)
            toolbar.resize(requested, toolbar.height())
            flush(app)
            baseline = (toolbar.width(), toolbar._button_row.width(), toolbar._ocr_feedback.width())
            toolbar.set_ocr_translation_enabled(True)
            toolbar.resize(requested, toolbar.height())
            flush(app)
            check((toolbar.width(), toolbar._button_row.width(), toolbar._ocr_feedback.width()) == baseline,
                  f"请求宽度 {requested} 时新增入口改变了原卡宽度")
            check(button.isVisible() and button.geometry().right() < caption.x(), "可达最窄宽度入口不可用或挡住排版")
            check(combo.isVisible() and combo.width() >= combo.minimumSizeHint().width(), "请求窄宽时下拉不可用")
            print("WIDTH", mode, "requested", requested, "actual panel/bar/card", baseline, flush=True)
            if requested == 320:
                composite(app, flow, ann, shot, f"{mode}-requested-320.png")
        # 在已有 stretch 极窄的几何下，仅收窄新按钮，既有标签/下拉尺寸不动。
        caption_before, combo_before = QRect(caption.geometry()), QRect(combo.geometry())
        status = toolbar._ocr_status
        status_before = QRect(status.geometry())
        status.resize(caption.x() - 2 * T.SPACE_2 - 32 - status.x(), status.height())
        toolbar._place_ocr_translation()
        check(button.toolButtonStyle() == Qt.ToolButtonIconOnly and button.width() <= 32, "窄留白未退为图标")
        check(caption.geometry() == caption_before and combo.geometry() == combo_before, "收窄新入口时修改了旧控件")
        status.setGeometry(status_before)
        toolbar._place_ocr_translation()


def check_editor_sources(app, mode):
    service = FakeService()
    service.hold = service.late = True
    with capture(app, service, mode) as (flow, ann, document, shot):
        button = ann._toolbar.ocr_translate
        check(button.isVisible() and not button.isEnabled(), "无选区的入口未禁用")
        with patch("annotate.window.show_toast") as toast:
            ann._translate_selection()
            check(toast.called and not service.jobs and ann._translation_card is None, "无选区回退成全文翻译")
        original_item, original = select_text(app, ann)
        selected = select_editor(app, ann)
        cursor_before = ann._toolbar.ocr_editor.textCursor()
        card = click_offer(app, ann)
        wait(app, lambda: len(service.jobs) == 1)
        job = service.jobs[-1]
        cursor_after = ann._toolbar.ocr_editor.textCursor()
        check(job["text"] == selected and job["text"] != original, "过期原图选区覆盖了新卡内选区")
        check((cursor_after.anchor(), cursor_after.position()) == (cursor_before.anchor(), cursor_before.position()),
              "点击翻译丢失了卡内选区")
        check(document.draft == DRAFT and document.raw_results[0].text == SOURCE, "卡内翻译覆盖了 OCR 或草稿")
        composite(app, flow, ann, shot, f"{mode}-editor-selection.png")
        selected = select_editor(app, ann, 10, 16)
        check(job["cancel"].is_set() and ann._translation_card is None, "卡内重选没有取消旧任务")
        job["release"].set()
        wait(app, job["returned"].is_set)
        flush(app)
        check(not shiboken6.isValid(card), "卡内重选后迟到旧卡仍存在")
        service.hold = service.late = False
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(service.jobs[-1]["text"] == selected, "卡内新选区未准确送达")
        card.close()
        flush(app)
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(service.jobs[-1]["text"] == selected, "关译文后无法再次翻译当前卡内选区")
        select_text(app, ann, 18, 25)
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(service.jobs[-1]["text"] == SOURCE[18:25], "回到原图后仍翻译旧卡内选区")
        card.close()
        flush(app)
        service.hold = service.late = True
        count = len(service.jobs)
        card = click_offer(app, ann)
        wait(app, lambda: len(service.jobs) == count + 1)
        changed_job = service.jobs[-1]
        document.set_draft(DRAFT + "新增核对文字")
        flush(app)
        check(ann._translation_card is None and not button.isEnabled(), "源文本变化没有作废旧选择")
        check(ann._translation_selection is None, "源文本变化残留旧翻译快照")
        check(document.raw_results[0].text == SOURCE, "源文本变化污染原 OCR")
        check(changed_job["cancel"].is_set(), "源文本变化没有取消后台任务")
        changed_job["release"].set()
        wait(app, changed_job["returned"].is_set)
        flush(app)
        check(ann._translation_card is None, "源文本变化后迟到结果重开卡片")


def check_layout_choice(app):
    service = FakeService()
    service.hold = service.late = True
    with capture(app, service) as (flow, ann, document, shot):
        select_text(app, ann)
        selected = select_editor(app, ann)
        card = click_offer(app, ann)
        wait(app, lambda: len(service.jobs) == 1)
        job = service.jobs[-1]
        toolbar, previous = ann._toolbar, document.layout
        index = next(i for i in range(toolbar._ocr_layout.count()) if toolbar._ocr_layout.itemData(i) != previous)
        with patch("ocr.editor.ask_confirmation", return_value=False) as confirm:
            toolbar._choose_ocr_layout(index)
        flush(app)
        check(confirm.called and document.layout == previous and document.draft == DRAFT, "拒绝排版丢失草稿")
        check(toolbar.ocr_editor.textCursor().selectedText() == selected, "拒绝排版丢失卡内选择")
        check(ann._translation_card is card and not job["cancel"].is_set(), "拒绝排版取消了有效任务")
        with patch("ocr.editor.ask_confirmation", return_value=True) as confirm:
            toolbar._choose_ocr_layout(index)
        flush(app)
        check(confirm.called and document.layout == toolbar._ocr_layout.itemData(index), "接受排版没有沿用原选择")
        check(document.draft is None and document.raw_results[0].text == SOURCE, "重排没有保留原 OCR / 原确认语义")
        check(toolbar.ocr_editor.toPlainText() == document.text(), "重排后的可见全文不符")
        check(job["cancel"].is_set() and ann._translation_card is None, "切排版未取消旧翻译")
        check(not toolbar.ocr_translate.isEnabled() and not toolbar.ocr_editor.textCursor().hasSelection(),
              "切排版未作废旧卡内选择")
        check(ann._translation_selection is None, "切排版未作废旧翻译快照")
        job["release"].set()
        wait(app, job["returned"].is_set)
        flush(app)
        check(not shiboken6.isValid(card) and ann._translation_card is None, "重排后迟到结果重新打开卡片")


def preserved(flow, ann, document, before, item, selection):
    check(flow._phase is Phase.ANNOTATING and flow._ann is ann, "翻译改变了截图阶段")
    check(flow._win is not None and any(window.isVisible() for window in flow._win._windows), "翻译关闭了截图遮罩")
    check(document.draft == DRAFT and document.raw_results[0].text == SOURCE, "翻译改变了 OCR 原文或草稿")
    check(ann._canvas._undo.index() == before[0] and ann._canvas._undo.count() == before[1], "翻译修改了撤销历史")
    check(ann._render().toImage() == before[2], "翻译污染了导出像素")
    check(item.textCursor().selectedText() == selection, "翻译丢失了原图选区")


def click_offer(app, ann):
    QTest.mouseClick(ann._toolbar.ocr_translate, Qt.LeftButton)
    flush(app)
    check(ann._translation_card is not None, "点击翻译没有打开原地卡片")
    return ann._translation_card


def composite(app, flow, ann, shot, name):
    QTest.qWait(T.MOTION_FAST + 40)
    flush(app)
    print("LAYOUT", name, {key: (widget.height(), widget.sizeHint().height(), widget.minimumSizeHint().height())
          for key, widget in (("toolbar", ann._toolbar), ("row", ann._toolbar._button_container),
                              ("status", ann._toolbar._ocr_feedback))}, flush=True)
    image = shot.frames[0].pixmap.copy()
    painter = QPainter(image)
    windows = [*flow._win._windows, ann, ann._toolbar]
    if ann._translation_card is not None:
        windows.append(ann._translation_card)
    for window in windows:
        if window.isVisible():
            painter.drawPixmap(window.geometry().topLeft(), window.grab())
    painter.setPen(QColor(T.LIGHT["foreground"]))
    painter.fillRect(QRect(0, 0, image.width(), 50), QColor(T.LIGHT["background"]))
    font = QFont()
    font.setPixelSize(18)
    painter.setFont(font)
    painter.drawText(QPoint(24, 34), "合成文字/模拟翻译，非Windows实机")
    painter.end()
    check(image.save(str(OUTPUT / name)), "离屏组合图保存失败")


def check_success(app, mode):
    service = FakeService()
    with capture(app, service, mode) as (flow, ann, document, shot):
        before = (ann._canvas._undo.index(), ann._canvas._undo.count(), ann._render().toImage())
        item, selected = select_text(app, ann)
        button = ann._toolbar.ocr_translate
        check(button.parentWidget() is ann._toolbar._ocr_feedback and not button.isWindow(), "入口不是 OCR 结果卡内控件")
        check(button.focusPolicy() == Qt.NoFocus, "翻译按钮会抢文字选区焦点")
        check(not any(isinstance(w, QToolButton) and w.isVisible() for w in QApplication.topLevelWidgets()), "仍有第二个顶层翻译按钮")
        check(ann._toolbar._ocr_layout_caption.isVisible() and ann._toolbar._ocr_layout.isVisible(), "原排版控件被隐藏")
        check(ann._toolbar.ocr_editor.toPlainText() == DRAFT and ann._toolbar.ocr_editor.isVisible(), "原全文卡被收起或覆盖")
        check(button.geometry().right() < ann._toolbar._ocr_layout_caption.geometry().left(), "新入口不在排版控件左侧")
        composite(app, flow, ann, shot, f"{mode}-selection.png")
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(service.jobs[-1]["text"] == selected and card._service is service, "卡片没有使用原始选区和共享服务")
        count = len(service.jobs)
        QTest.mouseClick(ann._toolbar.ocr_translate, Qt.LeftButton)
        flush(app)
        check(ann._translation_card is card and len(service.jobs) == count, "重复点击同一选区重复启动推理")
        check(not card.geometry().intersects(ann.geometry()), "有空间时译文卡仍遮挡原图")
        check(not card.geometry().intersects(ann._toolbar.geometry()), "有空间时译文卡仍遮挡 OCR 卡")
        QTest.mouseClick(card._copy, Qt.LeftButton)
        check(QApplication.clipboard().text() == card._result.toPlainText(), "译文复制不符")
        preserved(flow, ann, document, before, item, selected)
        composite(app, flow, ann, shot, f"{mode}-translated.png")
        QTest.keyClick(card, Qt.Key_Escape)
        flush(app)
        check(ann._translation_card is None and flow._phase is Phase.ANNOTATING, "卡片 Esc 关闭了截图")
        preserved(flow, ann, document, before, item, selected)
        check(ann._toolbar.ocr_translate.isVisible(), "关闭卡片后丢失同一选区入口")
        reopened = click_offer(app, ann)
        wait(app, lambda: reopened._worker is None)
        check(len(service.jobs) == count + 1 and service.jobs[-1]["text"] == selected, "关闭后不能直接重试原选区")


def check_interrupts(app):
    service = FakeService()
    service.hold = service.late = True
    with capture(app, service) as (flow, ann, document, shot):
        item, selected = select_text(app, ann)
        card = click_offer(app, ann)
        wait(app, lambda: len(service.jobs) == 1)
        old = service.jobs[-1]
        select_text(app, ann, 18, 25)
        check(old["cancel"].is_set() and ann._translation_card is None, "重选没有取消旧翻译")
        old["release"].set()
        wait(app, old["returned"].is_set)
        flush(app)
        check(not shiboken6.isValid(card) and ann._translation_card is None, "迟到结果重新显示旧卡片")
        check(flow._phase is Phase.ANNOTATING, "重选关闭了截图")

        for action in ("escape", "tool", "reocr", "close"):
            if ann._text_layer is None:
                check(ann._ocr.adopt_document(document, ann._render()), "切换工具后未恢复合成 OCR")
                flush(app)
            select_text(app, ann)
            count = len(service.jobs)
            card = click_offer(app, ann)
            wait(app, lambda: len(service.jobs) == count + 1)
            job = service.jobs[-1]
            if action == "escape":
                QTest.keyClick(ann._canvas.viewport(), Qt.Key_Escape)
            elif action == "tool":
                ann.select_tool("rect")
            elif action == "reocr":
                with patch("annotate.window.ask_confirmation", return_value=False), patch.object(ann._ocr, "start") as start:
                    ann.trigger_action("ocr")
                    check(not start.called and ann._translation_card is card and not job["cancel"].is_set(),
                          "拒绝重新识别没有保留当前草稿与翻译")
                with patch("annotate.window.ask_confirmation", return_value=True), patch.object(ann._ocr, "start") as start:
                    ann.trigger_action("ocr")
                    check(start.call_count == 1, "重新识别没有沿用原 OCR 入口")
            else:
                ann.close()
            flush(app)
            check(job["cancel"].is_set(), f"{action} 没有取消翻译")
            job["release"].set()
            wait(app, job["returned"].is_set)
            check(not shiboken6.isValid(card), f"{action} 留下旧卡片")
            check(flow._phase is (Phase.IDLE if action == "close" else Phase.ANNOTATING), f"{action} 改变了原有截图退出行为")


def check_install_and_gate(app):
    service = FakeService()
    service.installed = False
    with capture(app, service) as (flow, ann, document, shot):
        select_text(app, ann)
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check("未安装" in card._status.text() and not card._copy.isEnabled(), "未安装状态不明确")
        with patch("translation.dialog.QFileDialog.getOpenFileName", return_value=(str(OUTPUT / "synthetic.zip"), "")):
            QTest.mouseClick(card._import, Qt.LeftButton)
        wait(app, lambda: card._worker is None)
        check(service.installed and len(service.install_calls) == 1, "导入没有复用同一模型服务")
        card.close()
        flush(app)
        select_text(app, ann, 18, 25)
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(card._service is service and card._copy.isEnabled(), "再次选择未复用已安装状态")
        check(flow._phase is Phase.ANNOTATING, "导入或重试退出了截图")
    # 验证正式关闭门，试用分支的开启门另由 check_translation_trial 覆盖。
    with patch("translation.service.TRIAL_TRANSLATION_ENABLED", False):
        default = TranslationService()
    with patch.object(default, "translate", side_effect=AssertionError("默认门槛不应推理")) as run:
        with capture(app, default) as (flow, ann, document, shot):
            item, selected = select_text(app, ann, enabled=False)
            check(ann._translation_card is None and not run.called, "默认关闭仍打开或运行翻译")
            document.set_draft(DRAFT + "默认 gate 下编辑全文")
            flush(app)
            check(ann._ocr_selected_text == selected and item.textCursor().selectedText() == selected,
                  "默认关闭仍改变原 OCR 复制选区")
            QTest.keyClick(ann._canvas.viewport(), Qt.Key_C, Qt.ControlModifier)
            check(QApplication.clipboard().text() == SOURCE[3:17], "默认关闭破坏原图 Ctrl+C")
            check(flow._phase is Phase.ANNOTATING, "原图 Ctrl+C 不应退出截图")


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    try:
        for mode in ("light", "dark"):
            check_success(app, mode)
            check_header_width(app, mode)
            check_editor_sources(app, mode)
        check_layout_choice(app)
        check_interrupts(app)
        check_install_and_gate(app)
    finally:
        app.aboutToQuit.emit()
        flush(app)
    print(f"PASS: {COUNT} 项原地截图交互断言；合成桌面/模拟翻译，非模型质量或 Windows 实机。")
    print(f"Screenshots: {OUTPUT}")


if __name__ == "__main__":
    main()
