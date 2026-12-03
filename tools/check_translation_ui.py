"""合成文字与假服务的离屏交互验收；不代表模型翻译质量或 Windows 实机验收。"""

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

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from ocr import OCRDocument, OCRResult, OCRReviewPane
from styles import apply_theme
from translation import TranslationCard, TranslationDialog
from translation.dialog import _card_geometry
from translation.service import MAX_INPUT_CHARS, TranslationCancelled, TranslationError

OUTPUT = ROOT / ".scratch" / "translation-ui"


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def wait(app, condition):
    until = monotonic() + 4
    while not condition() and monotonic() < until:
        QTest.qWait(10)
        flush(app)
    assert condition(), "异步操作未按时返回"


class FakeService:
    enabled = True

    def __init__(self, mode="success"):
        self.mode = mode
        self.calls = []
        self.entered, self.returned, self.release = Event(), Event(), Event()

    def status(self):
        return "未安装离线翻译模型" if self.mode == "missing" else "已安装离线翻译模型（合成验收）"

    def translate(self, text, target, cancel):
        self.calls.append((text, target))
        self.entered.set()
        if self.mode in ("cancel", "late"):
            while not self.release.wait(.01):
                if cancel.is_set() and self.mode == "cancel":
                    self.returned.set()
                    raise TranslationCancelled("已取消翻译")
        self.returned.set()
        if self.mode == "failure":
            raise TranslationError("运行时未能加载模型，请重新导入模型包。")
        if self.mode == "missing":
            raise TranslationError("未安装离线翻译模型，请先导入模型包。")
        return "1. The balance is -1,250.00 yuan; do not reverse the sign."

    def install(self, package, cancel):
        self.calls.append(package)
        self.entered.set()
        if self.mode == "failure":
            raise TranslationError("模型包校验失败")
        while not self.release.wait(.01):
            if cancel.is_set():
                self.returned.set()
                raise TranslationCancelled("已取消安装")
        self.returned.set()
        return "离线模型包已安装"


def check_dialog(app):
    source = "1. 余额为 -1,250.00 元；不得反转正负号。"
    service = FakeService()
    dialog = TranslationDialog(source, selection=True, service=service)
    dialog.show()
    flush(app)
    assert dialog._source.isReadOnly() and dialog._result.isReadOnly()
    assert dialog._source.toPlainText() == source
    assert "选中文字" in dialog._source_label.text()
    assert dialog._direction.currentData() == "en"
    QTest.mouseClick(dialog._translate, Qt.LeftButton)
    wait(app, lambda: dialog._worker is None)
    assert service.calls == [(source, "en")]
    assert dialog._result.toPlainText().startswith("1. The balance")
    QTest.mouseClick(dialog._copy, Qt.LeftButton)
    assert QApplication.clipboard().text() == dialog._result.toPlainText()
    dialog._direction.setCurrentIndex(1)
    assert not dialog._copy.isEnabled() and not dialog._result.toPlainText()
    dialog.close()
    flush(app)

    for mode in ("failure", "missing"):
        dialog = TranslationDialog(source, service=FakeService(mode))
        dialog.show()
        QTest.mouseClick(dialog._translate, Qt.LeftButton)
        wait(app, lambda: dialog._worker is None)
        assert not dialog._result.toPlainText() and not dialog._copy.isEnabled()
        assert ("未安装" if mode == "missing" else "加载模型") in dialog._status.text()
        dialog.close()
        flush(app)

    for source in ("", "字" * (MAX_INPUT_CHARS + 1)):
        service = FakeService()
        dialog = TranslationDialog(source, service=service)
        assert not dialog._translate.isEnabled() and not service.calls
        dialog.close()
        flush(app)

    for mode in ("success", "failure"):
        service = FakeService(mode)
        service.release.set()
        dialog = TranslationDialog("Invoice A-001", service=service)
        dialog.show()
        with patch("translation.dialog.QFileDialog.getOpenFileName", return_value=("/synthetic/model.zip", "")):
            dialog._choose_package()
        wait(app, lambda: dialog._worker is None)
        assert ("已安装" if mode == "success" else "校验失败") in dialog._status.text()
        assert not dialog._result.toPlainText()
        dialog.close()
        flush(app)


def check_interrupts(app):
    for operation in ("translate", "install"):
        service = FakeService("cancel")
        dialog = TranslationDialog("Invoice A-001 is not overdue.", service=service)
        dialog.show()
        assert dialog._direction.currentData() == "zh"
        if operation == "translate":
            dialog._start_translation()
        else:
            with patch("translation.dialog.QFileDialog.getOpenFileName", return_value=("/synthetic/model.zip", "")):
                dialog._choose_package()
        wait(app, service.entered.is_set)
        assert dialog._cancel.isEnabled() and not dialog._translate.isEnabled()
        assert not dialog._import.isEnabled()
        QTest.mouseClick(dialog._cancel, Qt.LeftButton)
        wait(app, lambda: dialog._worker is None)
        assert service.returned.is_set() and "取消" in dialog._status.text()
        assert not dialog._result.toPlainText()
        dialog.close()
        flush(app)

    # 取消后即使服务违反约定返回成功，也不能把迟到结果写进窗口。
    service = FakeService("late")
    dialog = TranslationDialog("Do not approve A-001.", service=service)
    dialog.show()
    dialog._start_translation()
    wait(app, service.entered.is_set)
    dialog._cancel_operation()
    service.release.set()
    wait(app, lambda: dialog._worker is None)
    assert not dialog._result.toPlainText() and "取消" in dialog._status.text()
    dialog.close()
    flush(app)

    # Esc 会销毁非模态窗口；后台仍可安全收尾，信号不访问已销毁控件。
    service = FakeService("late")
    dialog = TranslationDialog("Do not approve A-001.", service=service)
    dialog.show()
    destroyed = []
    dialog.destroyed.connect(lambda: destroyed.append(True))
    dialog._start_translation()
    wait(app, service.entered.is_set)
    QTest.keyClick(dialog, Qt.Key_Escape)
    flush(app)
    assert destroyed
    service.release.set()
    wait(app, service.returned.is_set)
    QTest.qWait(30)
    flush(app)

    # 父窗口直接销毁时没有用户 closeEvent，任务也必须停止。
    service = FakeService("cancel")
    parent = QWidget()
    dialog = TranslationDialog("Do not approve A-001.", parent, service=service)
    dialog.show()
    dialog._start_translation()
    wait(app, service.entered.is_set)
    parent.deleteLater()
    flush(app)
    wait(app, service.returned.is_set)


def check_source(app):
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            document = OCRDocument([OCRResult(QRect(0, 0, 200, 20), "原始 OCR 证据", .99)])
            draft = "1. 金额 -1250.00 元\n2. 不得重复计提"
            document.set_draft(draft)
            service = FakeService()
            pane = OCRReviewPane(document, None, translation_service=service)
            pane.resize(1000, 600)
            pane.show()
            flush(app)
            opened = []

            def create(source, parent=None, **kwargs):
                assert kwargs["service"] is service
                dialog = TranslationDialog(source, parent, **kwargs)
                opened.append(dialog)
                return dialog

            with patch("translation.TranslationDialog", side_effect=create):
                assert pane._translate.parentWidget() is pane._translation_group
                assert pane._translation_group.parentWidget() is pane._tools
                assert pane._translate.isVisible()
                cursor = pane._text.textCursor()
                cursor.setPosition(0)
                cursor.setPosition(18, QTextCursor.KeepAnchor)
                pane._text.setTextCursor(cursor)
                expected = cursor.selectedText().replace("\u2029", "\n")
                QTest.mouseClick(pane._translate, Qt.LeftButton)
                flush(app)
                assert opened[-1]._source.toPlainText() == expected
                assert "选中文字" in opened[-1]._source_label.text()
                document.set_draft(draft + "\n3. 后续编辑")
                assert opened[-1]._source.toPlainText() == expected
                opened[-1].close()
                flush(app)
                cursor = pane._text.textCursor()
                cursor.clearSelection()
                pane._text.setTextCursor(cursor)
                QTest.mouseClick(pane._translate, Qt.LeftButton)
                flush(app)
                assert opened[-1]._source.toPlainText() == document.draft
                assert "全文" in opened[-1]._source_label.text()
                opened[-1]._start_translation()
                wait(app, lambda: opened[-1]._worker is None)
                assert document.draft == draft + "\n3. 后续编辑"
                assert document.results[0].text == "原始 OCR 证据"
                opened[-1].close()
            pane.close()
            pane.deleteLater()
            flush(app)


def check_compact(app):
    size = QSize(360, 340)
    available = QRect(-1600, 0, 1600, 900)
    for anchor in (QRect(-1500, 100, 180, 100), QRect(-200, 100, 180, 100),
                   QRect(-1400, 10, 1200, 80), QRect(-1400, 800, 1200, 80),
                   QRect(-1500, 20, 350, 700), QRect(-800, 500, 200, 60)):
        placed = _card_geometry(anchor, size, available)
        assert available.contains(placed), (anchor, placed)
        assert not anchor.intersects(placed), (anchor, placed)
    assert available.contains(_card_geometry(available, size, available))
    # 恰好容得下卡但放不下8px间距时，也不能遮住原文。
    anchor = QRect(-1600, 0, 1240, 900)
    assert not _card_geometry(anchor, size, available).intersects(anchor)

    parent = QWidget()
    parent.show()
    service = FakeService("late")
    card = TranslationCard("Invoice A-001 is not overdue.", parent, service=service)
    area = app.primaryScreen().availableGeometry()
    anchor = QRect(area.left() + 20, area.top() + 20, 140, 40)
    card.show_near(anchor)
    flush(app)
    assert area.contains(card.geometry()) and not card.geometry().intersects(anchor)
    assert card.windowFlags() & Qt.FramelessWindowHint
    assert not card.isModal() and card._source.height() <= 50
    assert not service.calls, "显示卡片不能自动推理"
    card._start_translation()
    wait(app, service.entered.is_set)
    destroyed = []
    card.destroyed.connect(lambda: destroyed.append(True))
    QTest.mouseClick(card._close, Qt.LeftButton)
    flush(app)
    assert destroyed and parent.isVisible()
    service.release.set()
    wait(app, service.returned.is_set)
    QTest.qWait(30)
    flush(app)

    service = FakeService("cancel")
    card = TranslationCard("Do not approve A-001.", parent, service=service)
    card.show_near(anchor)
    card._start_translation()
    wait(app, service.entered.is_set)
    QTest.keyClick(card, Qt.Key_Escape)
    flush(app)
    wait(app, service.returned.is_set)
    assert parent.isVisible()
    parent.close()
    parent.deleteLater()
    flush(app)

    for mode in ("success", "failure", "missing", "cancel"):
        service = FakeService(mode)
        card = TranslationCard("Do not approve A-001.", service=service)
        card.show_near(anchor)
        card._start_translation()
        wait(app, service.entered.is_set)
        if mode == "cancel":
            assert card._cancel.isVisible() and not card._import.isVisible()
            QTest.mouseClick(card._cancel, Qt.LeftButton)
        wait(app, lambda: card._worker is None)
        assert not card._cancel.isVisible()
        if mode == "success":
            assert card._copy.isVisible() and not card._translate.isVisible()
            assert not card._import.isVisible()
            QTest.mouseClick(card._copy, Qt.LeftButton)
            assert QApplication.clipboard().text() == card._result.toPlainText()
            card._direction.setCurrentIndex(0)
            assert card._translate.isVisible() and not card._copy.isVisible()
        else:
            assert card._translate.isVisible() and not card._copy.isVisible()
            assert card._import.isVisible() == (mode in ("failure", "missing"))
        card.close()
        flush(app)

    service = FakeService()
    service.enabled = False
    for dialog_type in (TranslationDialog, TranslationCard):
        dialog = dialog_type("等待质量验收", service=service)
        assert not dialog._translate.isEnabled() and not dialog._import.isEnabled()
        assert "尚未通过" in dialog._status.text()
        dialog._start_translation()
        assert not service.calls and dialog._worker is None
        dialog.close()
        flush(app)

    # 发布默认服务关闭时，详情入口隐藏，不能通过直接调用打开。
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings), patch("translation.service.TRIAL_TRANSLATION_ENABLED", False):
            pane = OCRReviewPane(OCRDocument([]), None)
            pane.show()
            flush(app)
            assert not pane._translate.isVisible()
            with patch("translation.TranslationDialog") as opened:
                pane._open_translation()
                opened.assert_not_called()
            pane.close()
            pane.deleteLater()
            flush(app)


def render(app):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        app.setProperty("theme_mode", mode)
        dialog = TranslationDialog("1. 余额为 -1,250.00 元；不得反转正负号。\n2. 请核对函证编号 A-001。", selection=True, service=FakeService())
        dialog.show()
        dialog._start_translation()
        wait(app, lambda: dialog._worker is None)
        dialog._status.setText("模拟界面验收 · 固定测试译文，非真实翻译结果")
        QTest.qWait(150)
        assert dialog.grab().save(str(OUTPUT / f"translation-{mode}.png"))
        dialog.close()
        flush(app)
        card = TranslationCard("1. 余额为 -1,250.00 元；不得反转正负号。", service=FakeService())
        card.show_near(QRect(20, 20, 180, 60))
        card._start_translation()
        wait(app, lambda: card._worker is None)
        card._status.setText("模拟界面验收 · 非真实翻译结果")
        QTest.qWait(150)
        assert card.grab().save(str(OUTPUT / f"translation-card-{mode}.png"))
        card.close()
        flush(app)
        missing = TranslationCard("Invoice A-001", service=FakeService("missing"))
        missing.show_near(QRect(20, 20, 180, 60))
        missing._start_translation()
        wait(app, lambda: missing._worker is None)
        missing._status.setText("模拟缺模型状态 · 未安装离线模型，请先导入模型包。")
        QTest.qWait(150)
        assert missing.grab().save(str(OUTPUT / f"translation-card-missing-{mode}.png"))
        missing.close()
        flush(app)


def main():
    app = QApplication.instance() or QApplication([])
    apply_theme(app, "light")
    check_dialog(app)
    check_interrupts(app)
    check_source(app)
    check_compact(app)
    render(app)
    print("PASS: 翻译 UI 成功/失败/未安装/输入限制/异步取消/关窗迟到回调/选区全文/原文草稿/复制/详情工具组/发布门闸/小卡避让/明暗渲染（假服务，非模型质量）")


if __name__ == "__main__":
    main()
