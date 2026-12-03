"""合成表格与假翻译服务的离屏验收；不代表编号完全识别、翻译质量或 Windows 实机。"""

from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEvent, QItemSelectionModel, QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractItemView, QPlainTextEdit, QStyledItemDelegate
import shiboken6
from ocr import OCRResult
from styles import apply_theme, tokens as T
from table import TableDialog
from table.analysis import TableResult
from table.export import to_html, to_tsv
from table.grid import Candidate, Suggestion
from table.model import CellMerge, GridSpec, Rect, Token
from table.pages import ImagePage
from table.translation import collect_selection, skip_reason
from translation import TranslationDialog, TranslationError, TranslationService

OUTPUT = ROOT / ".scratch" / "translation-table"
DATA = (("应付账款", "Accounts payable", "100", ""),
        ("应付说明", "", "-1,250.00", "2026-12-03"),
        ("不得批准付款", "金额 -800 元", "A-001", "１２３"),
        ("回函尚未收到", "Invoice", "No. ABC", "纯文字备注"),
        ("=SUM(A:A)", "$", "AB-CD", "未选的文字"))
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
    end = monotonic() + 3
    while not condition() and monotonic() < end:
        QTest.qWait(10)
        flush(app)
    check(condition(), "异步事件未按时完成")


class FakeService:
    enabled = True

    def __init__(self, mode="success"):
        self.mode = mode
        self.installed = mode != "missing"
        self.jobs, self.installs = [], []

    def status(self):
        return "已安装合成验收模型" if self.installed else "未安装离线翻译模型"

    def translate(self, text, target, cancel):
        job = {"text": text, "cancel": cancel, "release": Event(), "returned": Event()}
        self.jobs.append(job)
        try:
            if not self.installed:
                raise TranslationError("未安装离线翻译模型")
            if self.mode == "failure":
                raise TranslationError("合成运行时不可用")
            if self.mode == "late":
                job["release"].wait(3)
            return "模拟译文：应付账款说明，不得批准付款。"
        finally:
            job["returned"].set()

    def install(self, path, cancel):
        self.installs.append(path)
        self.installed = True
        return "合成模型安装完成"


def sample():
    grid = GridSpec(tuple(range(0, 201, 40)), tuple(range(0, 721, 180)), (CellMerge(1, 0, 2, 2),))
    tokens = tuple(Token(value, .6 if (r, c) == (2, 0) else .99,
                         Rect(c * 180 + 7, r * 40 + 7, c * 180 + 170, r * 40 + 32))
                   for r, row in enumerate(DATA) for c, value in enumerate(row) if value)
    result = TableResult(QRect(40, 70, 720, 200), tokens,
                         Suggestion(Candidate(grid, "structure", 1), (), 1, "合成验收"))
    image = QImage(840, 610, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    painter = QPainter(image)
    painter.setPen(QColor(T.LIGHT["foreground"]))
    painter.setFont(QFont("Arial", 11))
    painter.drawText(QPoint(25, 28), "合成表格 / 模拟翻译，非 Windows 实机")
    records = []
    for top in (70, 360):
        for token in tokens:
            box = token.box
            rect = QRect(box.left + 40, box.top + top, box.width, box.height)
            painter.drawText(rect, Qt.AlignVCenter, token.text)
            records.append(OCRResult(rect, token.text, token.score))
    painter.end()
    return image, records, result


@contextmanager
def ready(app, service, mode="light"):
    apply_theme(app, mode)
    with TemporaryDirectory(prefix="settings-", dir=OUTPUT) as temporary:
        directory = Path(temporary)
        settings = QSettings(str(directory / "settings.ini"), QSettings.IniFormat)
        settings.setValue("config_version", 1)
        settings.sync()
        with patch("settings.storage.data_directory", return_value=directory):
            image, records, result = sample()
            dialog = TableDialog([ImagePage(image, records), ImagePage(image, records)], translation_service=service)
            for page in (0, 1):
                dialog.apply_analysis(result.tokens, (result, replace(result, rect=QRect(40, 360, 720, 200))), page=page)
            dialog.resize(1450, 880)
            dialog.show()
            dialog.activateWindow()
            flush(app)
            # 一次人工校正建立真实非空撤销记录，翻译不可再写入。
            dialog._review.edit(0, 0, "应付账款说明")
            dialog._refresh()
            try:
                yield dialog
            finally:
                if isinstance(service, FakeService):
                    for job in service.jobs:
                        job["release"].set()
                if shiboken6.isValid(dialog):
                    dialog.close()
                QTest.qWait(30)
                flush(app)


def select(app, dialog, coordinates):
    table = dialog._table
    table.clearSelection()
    first = coordinates[0]
    table.setCurrentCell(*first, QItemSelectionModel.NoUpdate)
    for row, column in coordinates:
        table.selectionModel().select(table.model().index(row, column), QItemSelectionModel.Select)
    dialog._result_view.focus_table()
    flush(app)


def snapshot(dialog):
    table, review = dialog._table, dialog._review
    return ((table.currentRow(), table.currentColumn()),
            tuple(sorted((i.row(), i.column()) for i in table.selectedIndexes())),
            tuple(review._undo), tuple(review._redo), review.document,
            to_tsv(review.document), to_html(review.document))


def open_translation(app, dialog):
    check(dialog._translate_button.isEnabled(), "可译文字的按钮没有启用")
    QTest.mouseClick(dialog._translate_button, Qt.LeftButton)
    flush(app)
    check(dialog._table_translation is not None, "没有打开选区翻译")
    return dialog._table_translation


def start(app, window):
    QTest.mouseClick(window._translate, Qt.LeftButton)
    flush(app)


def save_shot(app, dialog, name):
    QTest.qWait(T.MOTION_FAST + 30)
    flush(app)
    frame = dialog.grab()
    image = QPixmap(frame.width(), frame.height() + 28)
    image.fill(QColor(T.LIGHT["background"]))
    painter = QPainter(image)
    painter.drawPixmap(QPoint(0, 28), frame)
    painter.setPen(QColor(T.LIGHT["foreground"]))
    painter.drawText(QPoint(18, 17), "合成表格 / 模拟翻译，非 Windows 实机")
    painter.end()
    check(image.save(str(OUTPUT / name)), "截图保存失败")


def check_filter():
    skipped = ("", " \t\n\u3000", "100", "-1,250.00", "−800.00", "（１，２５０）", "١٢٣", "Ⅳ", "四", "壹", "²",
               "2026-12-03", "二〇二六年十二月", "金额 -800 元", "Invoice A-001 is overdue", "￥余额", "$", "50%",
               "=SUM(A:A)", "A-001", "AB-CD", "No. ABC", "编号甲", "ABC", "abc", "Invoice", "May", "---")
    for text in skipped:
        check(bool(skip_reason(text)), f"受保护文本没有整格跳过：{text!r}")
    for text in ("应付账款", "Accounts payable", "Do not approve payment.", "回函尚未收到"):
        check(not skip_reason(text), f"普通文本被意外跳过：{text!r}")
    check(bool(skip_reason("一致性")), "含中文数词的保守误伤边界发生变化")
    check(not skip_reason("third of May"), "自然语言日期是已披露盲点，不能冒充已识别")


def check_selection(app, mode):
    service = FakeService()
    with ready(app, service, mode) as dialog:
        coordinates = [(3, 3), (1, 1), (0, 1), (1, 0), (2, 1), (0, 0), (0, 2), (1, 2), (1, 3), (2, 2), (2, 3), (0, 3), (3, 1)]
        pure = collect_selection(dialog._review.document, coordinates)
        expected = "应付账款说明\n\nAccounts payable\n\n应付说明\n\n纯文字备注"
        check(pure.text == expected and pure.included == 4 and pure.skipped == 8, "合并锚点去重、非连续行列排序或筛选不符")
        select(app, dialog, coordinates)
        before = snapshot(dialog)
        check(bool(dialog._review._undo) and 'colspan="2"' in before[-1], "未建立非空历史与真实合并导出")
        focused = dialog._table.hasFocus()
        window = open_translation(app, dialog)
        check(window._text == expected and "跳过 8 格" in window._source_label.text(), "选区快照或跳过说明不符")
        check("未选的文字" not in window._text, "偷偷翻译了未选内容")
        start(app, window)
        wait(app, lambda: window._worker is None)
        check(service.jobs[-1]["text"] == expected, "数字/混合格/空白进入后台")
        QTest.mouseClick(window._copy, Qt.LeftButton)
        check(QApplication.clipboard().text() == window._result.toPlainText(), "复制译文不符")
        check(snapshot(dialog) == before, "翻译改变当前格、选区、文档、历史或 TSV/HTML")
        save_shot(app, window, f"{mode}-translation.png")
        window.close()
        flush(app)
        check(snapshot(dialog) == before, "关闭译文改变了原选区或文档")
        check(dialog._table.hasFocus() == focused, f"关闭译文未恢复原焦点：before={focused}, after={dialog._table.hasFocus()}, active={app.activeWindow()}, focus={app.focusWidget()}")
        save_shot(app, dialog, f"{mode}-table.png")
        dialog._splitter.setSizes([10000, 0])
        flush(app)
        check(dialog._result_view.width() == dialog._result_view.minimumWidth(), "没有压到实际最窄面板")
        print("NARROW", mode, {"panel": dialog._result_view.width(), "minimum": dialog._result_view.minimumWidth(),
              "viewport": dialog._result_view.viewport().width(), "tools": dialog._review_tools.width()}, flush=True)
        check(dialog._review_tools.width() <= dialog._result_view.viewport().width() - 24, "新增翻译入口挤出窄面板")
        for button in (dialog._next, dialog._confirm_button, dialog._amount_button, dialog._join, dialog._translate_button):
            rect = QRect(button.mapTo(dialog._review_tools, QPoint()), button.size())
            check(button.isVisible() and dialog._review_tools.rect().contains(rect), "新入口挤掉或裁切旧工具")
        check(dialog._translate_button.toolButtonStyle() == Qt.ToolButtonIconOnly, "窄面板没有把新增入口收为图标")
        save_shot(app, dialog, f"{mode}-narrow.png")
        select(app, dialog, [(0, 2), (1, 2), (1, 3), (2, 1), (0, 3)])
        check(not dialog._translate_button.isEnabled(), "全受保护选区仍可翻译")
        count = len(service.jobs)
        dialog._open_table_translation()
        check(dialog._table_translation is None and len(service.jobs) == count, "全数值选区打开或运行翻译")
        dialog._preview_amounts()
        check(not dialog._translate_button.isEnabled(), "金额预览期间仍允许翻译")
        dialog._open_table_translation()
        check(dialog._table_translation is None, "金额预览被误当成正文翻译")
        dialog._cancel_amounts()


def check_editing(app):
    service = FakeService()
    with ready(app, service) as dialog:
        select(app, dialog, [(0, 0)])
        before = snapshot(dialog)
        point = dialog._table.visualItemRect(dialog._table.item(0, 0)).center()
        point = dialog._table.viewport().mapTo(dialog._table, point)
        point = dialog._result_view.mapFromScene(dialog._result_view._proxy.mapToScene(point))
        QTest.mouseClick(dialog._result_view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        QTest.mouseDClick(dialog._result_view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        flush(app)
        editor = dialog._table.focusWidget()
        check(isinstance(editor, QPlainTextEdit) and dialog._table.state() == QAbstractItemView.EditingState, "真实委托编辑未开始")
        QTest.keyClicks(editor, "Uncommitted words")
        check(editor.toPlainText() == "Uncommitted words", "真实键盘输入没有进入委托")
        QTest.mouseClick(dialog._translate_button, Qt.LeftButton)
        flush(app)
        check(dialog._table_translation is None and not service.jobs, "编辑中点击翻译仍启动了任务")
        check(dialog._table.state() == QAbstractItemView.EditingState and editor.toPlainText() == "Uncommitted words", "翻译隐式关闭或提交了编辑器")
        check(snapshot(dialog) == before, "翻译隐式提交改字或修改撤销历史")
        QTest.keyClick(editor, Qt.Key_Escape)
        flush(app)
        check(dialog._translate_button.isEnabled(), "取消格内编辑后翻译入口未恢复")
        QTest.mouseClick(dialog._result_view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        QTest.mouseDClick(dialog._result_view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        flush(app)
        editor = dialog._table.focusWidget()
        QTest.keyClicks(editor, "Committed words")
        delegate = dialog._table.itemDelegate()
        # 正常委托提交/关闭后当前格不变，检查 closeEditor 后续同步而非切格碰巧恢复。
        delegate.commitData.emit(editor)
        delegate.closeEditor.emit(editor, QStyledItemDelegate.NoHint)
        flush(app)
        check(dialog._review.document.cell(0, 0).text == "Committed words", "正常委托提交没有生效")
        check(dialog._translate_button.isEnabled(), "同格提交并关闭编辑器后翻译入口未恢复")


def check_invalidation(app):
    for action in ("mode", "page", "table", "refresh", "selection", "close"):
        service = FakeService("late")
        with ready(app, service) as dialog:
            select(app, dialog, [(0, 0), (0, 1)])
            old = open_translation(app, dialog)
            start(app, old)
            wait(app, lambda: bool(service.jobs))
            job = service.jobs[-1]
            if action == "mode":
                dialog.set_mode("text")
                check(dialog.text_pane._translation_service is service, "文字/表格未复用同一服务")
                dialog.set_mode("table")
            elif action == "page":
                dialog.show_page(1)
            elif action == "table":
                dialog._select_table(1)
            elif action == "refresh":
                dialog._review.edit(3, 3, "数据已更新")
                dialog._refresh()
            elif action == "selection":
                select(app, dialog, [(3, 3)])
            else:
                dialog.close()
            flush(app)
            check(job["cancel"].is_set() and not shiboken6.isValid(old), f"{action} 没有关闭旧任务")
            if action != "close":
                select(app, dialog, [(3, 3)])
                fresh = open_translation(app, dialog)
                job["release"].set()
                wait(app, job["returned"].is_set)
                QTest.qWait(30)
                flush(app)
                check(dialog._table_translation is fresh and not fresh._result.toPlainText(), f"{action} 迟到结果污染新窗口")
            else:
                job["release"].set()
                wait(app, job["returned"].is_set)


def check_availability(app):
    for mode in ("missing", "failure"):
        service = FakeService(mode)
        with ready(app, service) as dialog:
            select(app, dialog, [(0, 0)])
            window = open_translation(app, dialog)
            start(app, window)
            wait(app, lambda: window._worker is None)
            check(not window._copy.isEnabled() and not window._result.toPlainText(), "失败仍提供可复制译文")
            check(("未安装" if mode == "missing" else "不可用") in window._status.text(), "失败状态不明确")
            if mode == "missing":
                with patch("translation.dialog.QFileDialog.getOpenFileName", return_value=(str(OUTPUT / "synthetic.zip"), "")):
                    QTest.mouseClick(window._import, Qt.LeftButton)
                wait(app, lambda: window._worker is None)
                dialog.set_mode("text")
                check(dialog.text_pane._translation_service is service and service.installed, "模型安装状态未被文字面板复用")
                dialog.text_pane._open_translation()
                text_window = [child for child in dialog.findChildren(TranslationDialog) if child.isVisible()][0]
                check(text_window._service is service and "已安装" in text_window._status.text(), "文字翻译未发现同一模型安装")
                text_window.close()
    with patch("translation.service.TRIAL_TRANSLATION_ENABLED", False):
        disabled = TranslationService()
    with patch.object(disabled, "translate", side_effect=AssertionError("默认关闭不能推理")) as backend:
        with ready(app, disabled) as dialog:
            select(app, dialog, [(0, 0)])
            check(not dialog._translation_group.isVisible(), "默认关闭仍显示表格翻译")
            check(dialog._result_view.minimumWidth() == 400, "默认关闭改动了原表格最小宽度")
            dialog._open_table_translation()
            check(dialog._table_translation is None and not backend.called, "默认关闭仍打开或运行翻译")
            dialog.set_mode("text")
            check(not dialog.text_pane._translation_group.isVisible(), "默认关闭仍显示文字翻译")


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    try:
        check_filter()
        for mode in ("light", "dark"):
            check_selection(app, mode)
        check_editing(app)
        check_invalidation(app)
        check_availability(app)
    finally:
        app.aboutToQuit.emit()
        flush(app)
    print(f"PASS: {COUNT} 项表格选区模拟断言；非模型质量、完整编号识别或 Windows 实机验收。")
    print(f"Screenshots: {OUTPUT}")


if __name__ == "__main__":
    main()
