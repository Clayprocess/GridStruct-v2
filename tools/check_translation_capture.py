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
from PySide6.QtWidgets import QApplication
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
DRAFT = "人工修改的全文草稿；翻译必须继续取原图 OCR 证据。"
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
    check(ann._translation_button is None or not ann._translation_button.isVisible(), "鼠标未松开就出现翻译入口")
    QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, last)
    flush(app)
    selected = item.textCursor().selectedText()
    check(selected == item.toPlainText()[start:end], f"真实拖选文字不符：{selected!r}")
    check(ann._ocr_selected_text == selected and selected not in DRAFT, "选区使用了草稿而不是原始 OCR")
    check(bool(ann._translation_button and ann._translation_button.isVisible()) == enabled, "翻译入口门槛/松开行为不符")
    return item, selected


def preserved(flow, ann, document, before, item, selection):
    check(flow._phase is Phase.ANNOTATING and flow._ann is ann, "翻译改变了截图阶段")
    check(flow._win is not None and any(window.isVisible() for window in flow._win._windows), "翻译关闭了截图遮罩")
    check(document.draft == DRAFT and document.raw_results[0].text == SOURCE, "翻译改变了 OCR 原文或草稿")
    check(ann._canvas._undo.index() == before[0] and ann._canvas._undo.count() == before[1], "翻译修改了撤销历史")
    check(ann._render().toImage() == before[2], "翻译污染了导出像素")
    check(item.textCursor().selectedText() == selection, "翻译丢失了原图选区")


def click_offer(app, ann):
    QTest.mouseClick(ann._translation_button, Qt.LeftButton)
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
    if ann._translation_button is not None:
        windows.append(ann._translation_button)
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
        check(not ann._translation_button.geometry().intersects(ann.geometry()), "有空间时入口仍遮挡原图")
        composite(app, flow, ann, shot, f"{mode}-selection.png")
        card = click_offer(app, ann)
        wait(app, lambda: card._worker is None)
        check(service.jobs[-1]["text"] == selected and card._service is service, "卡片没有使用原始选区和共享服务")
        count = len(service.jobs)
        QTest.mouseClick(ann._translation_button, Qt.LeftButton)
        flush(app)
        check(ann._translation_card is card and len(service.jobs) == count, "重复点击同一选区重复启动推理")
        check(not card.geometry().intersects(ann.geometry()), "有空间时译文卡仍遮挡原图")
        QTest.mouseClick(card._copy, Qt.LeftButton)
        check(QApplication.clipboard().text() == card._result.toPlainText(), "译文复制不符")
        preserved(flow, ann, document, before, item, selected)
        composite(app, flow, ann, shot, f"{mode}-translated.png")
        QTest.keyClick(card, Qt.Key_Escape)
        flush(app)
        check(ann._translation_card is None and flow._phase is Phase.ANNOTATING, "卡片 Esc 关闭了截图")
        preserved(flow, ann, document, before, item, selected)
        check(ann._translation_button.isVisible(), "关闭卡片后丢失同一选区入口")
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
    default = TranslationService()
    with patch.object(default, "translate", side_effect=AssertionError("默认门槛不应推理")) as run:
        with capture(app, default) as (flow, ann, document, shot):
            select_text(app, ann, enabled=False)
            check(ann._translation_card is None and not run.called, "默认关闭仍打开或运行翻译")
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
        check_interrupts(app)
        check_install_and_gate(app)
    finally:
        app.aboutToQuit.emit()
        flush(app)
    print(f"PASS: {COUNT} 项原地截图交互断言；合成桌面/模拟翻译，非模型质量或 Windows 实机。")
    print(f"Screenshots: {OUTPUT}")


if __name__ == "__main__":
    main()
