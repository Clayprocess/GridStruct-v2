"""文字识别窗口：一份全文、排版切换、全文与原图双向定位、低置信度标记，及明暗主题离屏截图；不使用用户截图。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from styles import apply_theme, tokens as T
from ocr import OCRDocument, OCRResult, OCRResultDialog
from ocr.editor import find_spans, span_at

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "ocr-review"


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def span_of(dialog, identifier):
    return next(span for span in dialog.text_pane._text.spans if span[2].item_id == identifier)


def check_spans():
    records = [OCRResult(QRect(0, 0, 10, 10), "X", .9), OCRResult(QRect(0, 20, 10, 10), "Excel 文件", .9),
               OCRResult(QRect(0, 40, 10, 10), "𠀀 生僻", .5)]
    original = "X\nExcel 文件\n𠀀 生僻"
    spans = find_spans("Excel 文件\n𠀀 生僻", original, records)
    # “X” 被删了：后面 “Excel” 里的 X 不算它；生僻字按 UTF-16 占两位。
    assert [(start, end, item.text) for start, end, item in spans] == [(0, 8, "Excel 文件"), (9, 14, "𠀀 生僻")], spans
    # 两处相同的字：改了第一处，第二处仍归第二条，不被改过的那条占走。
    same = [OCRResult(QRect(0, 0, 10, 10), "100", .4), OCRResult(QRect(20, 0, 10, 10), "100", .99)]
    spans = find_spans("200 100", "100 100", same)
    assert [(start, end, item.score) for start, end, item in spans] == [(4, 7, .99)], spans
    # 中文合行时前一条终点就是下一条起点：光标在起点归下一条，在末尾归最后一条。
    lines = [OCRResult(QRect(10, 10, 90, 20), "第一行", .99), OCRResult(QRect(10, 35, 90, 20), "第二行", .4)]
    spans = find_spans("第一行第二行", "第一行第二行", lines)
    assert span_at(spans, 3)[2].text == "第二行" and span_at(spans, 0)[2].text == "第一行"
    assert span_at(spans, 6)[2].text == "第二行" and span_at(spans, 7) is None


def main():
    app = QApplication.instance() or QApplication([])
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for filename in ("arial.ttf", "msyh.ttc"):
        QFontDatabase.addApplicationFont(str(fonts / filename))
    app.setFont(QFont("Microsoft YaHei UI", 10))
    check_spans()
    image = QImage(900, 560, QImage.Format_ARGB32)
    image.fill(QColor(T.LIGHT["background"]))
    image.setDevicePixelRatio(1.5)
    painter = QPainter(image)
    painter.setPen(QColor(T.LIGHT["foreground"]))
    painter.drawText(45, 65, "Invoice 2026 / Local OCR review")
    painter.drawText(45, 115, "Amount: 120.00")
    painter.drawText(45, 160, "Tax: 6.00")
    painter.end()
    records = [
        OCRResult(QRect(30, 25, 290, 24), "Invoice 2026", .98),
        OCRResult(QRect(30, 65, 180, 24), "Amount: 12O.OO", .65),
        OCRResult(QRect(30, 92, 180, 24), "Tax: 6.00", .99),
        OCRResult(QRect(330, 180, 120, 80), "Rotated", .9,
                  polygon=((500, 310), (650, 270), (670, 310), (520, 350))),
    ]
    identifier = records[1].item_id
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            document = OCRDocument(records, image)
            first, second = OCRResultDialog(document), OCRResultDialog(document)
            first.show()
            second.show()
            flush(app)
            # 默认“段落”：一段的几行合成一行，英文之间补空格；没写满的一行（Amount 那行）后面分段。
            assert document.layout == "paragraph" and first.text_pane._layouts.currentData() == "paragraph"
            assert first.text_pane._text.toPlainText() == document.text()
            assert document.text().startswith("Invoice 2026 Amount: 12O.OO\nTax: 6.00"), document.text()
            assert len(first.text_pane._text.spans) == 4
            # 低置信度：波浪线标记 + 计数，F8 跳过去并在原图高亮那一行。
            assert first.text_pane._pending.text() == "低置信度 1 处" and first.text_pane._pending.isVisible()
            assert any(selection.format.underlineStyle() == QTextCharFormat.WaveUnderline
                       for selection in first.text_pane._text.extraSelections())
            first.text_pane._text.next_pending()
            start, end, _item = span_of(first, identifier)
            assert first.text_pane._text.textCursor().position() == start
            assert document.focused_ids == (identifier,)
            assert [item._focused for item in first.text_pane._layer.childItems()] == [False, True, False, False]
            # 另一个窗口跟着定位；“点原图上的字”同样让光标跳到全文里对应位置。
            assert second.text_pane._text.textCursor().position() == start
            document.focus((records[2].item_id,))
            assert first.text_pane._text.textCursor().position() == span_of(first, records[2].item_id)[0]
            # 在全文里移动光标，原图跟着高亮。
            cursor = first.text_pane._text.textCursor()
            cursor.setPosition(start + 2)
            first.text_pane._text.setTextCursor(cursor)
            assert document.focused_ids == (identifier,)
            # 改字：只改全文，原图文字层与识别结果不变；改过的那条不再标低置信度。
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.KeepAnchor)
            first.text_pane._text.setTextCursor(cursor)
            first.text_pane._text.setFocus()
            QTest.keyClicks(first.text_pane._text, "Amount: 120.00")
            assert "Amount: 120.00" in document.draft and second.text_pane._text.toPlainText() == document.draft
            assert document.results[1].text == "Amount: 12O.OO"
            assert next(item for item in first.text_pane._layer.childItems() if identifier in item._ids).toPlainText() == "Amount: 12O.OO"
            assert first.text_pane._text.pending_spans() == [] and not first.text_pane._pending.isVisible()
            assert first.text_pane._status.text().startswith("已修改")
            assert len(first.text_pane._text.spans) == 3
            first.text_pane._copy_all()
            assert QApplication.clipboard().text() == document.draft
            first.text_pane._no_spaces.setChecked(True)
            first.text_pane._copy_all()
            assert " " not in QApplication.clipboard().text()
            first.text_pane._no_spaces.setChecked(False)
            # 改过再换排版要确认：取消则什么都不变，确认则按识别结果重排、记住选择。
            with patch("ocr.editor.ask_confirmation", return_value=False) as asked:
                first.text_pane._layouts.setCurrentIndex(first.text_pane._layouts.findData("lines"))
                assert asked.called and first.text_pane._layouts.currentData() == "paragraph"
                assert document.layout == "paragraph" and "Amount: 120.00" in document.text()
            with patch("ocr.editor.ask_confirmation", return_value=True):
                first.text_pane._layouts.setCurrentIndex(first.text_pane._layouts.findData("lines"))
            assert document.layout == "lines" and document.draft is None
            assert second.text_pane._layouts.currentData() == "lines" and second.text_pane._text.toPlainText() == document.text()
            assert "Invoice 2026\nAmount: 12O.OO\nTax: 6.00" in document.text()
            assert settings.value("ocr/layout") == "lines"
            # 没改过时换排版不用确认。
            with patch("ocr.editor.ask_confirmation", side_effect=AssertionError("asked without edits")):
                first.text_pane._layouts.setCurrentIndex(first.text_pane._layouts.findData("single"))
                assert "\n" not in document.text()
                first.text_pane._layouts.setCurrentIndex(first.text_pane._layouts.findData("paragraph"))
            # 同一窗口切表格仍复用逐框识别结果，全文草稿不会反写 OCR 证据。
            with patch("table.controller._submit_next"):
                first.set_mode("table")
                assert first.pages[0].results[1].text == "Amount: 12O.OO"
                first.set_mode("text")
            rotated = next(item for item in first.text_pane._layer.childItems() if records[3].item_id in item._ids)
            mapped = rotated.mapToScene(rotated.boundingRect().topLeft())
            assert abs(mapped.x() - 500 / 1.5) < .01 and abs(mapped.y() - 310 / 1.5) < .01
            assert abs(rotated.transform().m12()) > .01
            # 选字、定位不会污染原始像素或 scene.render 的原图导出。
            rendered = QImage(image.size(), QImage.Format_ARGB32)
            rendered.setDevicePixelRatio(image.devicePixelRatio())
            rendered.fill(Qt.transparent)
            painter = QPainter(rendered)
            first.text_pane._preview.scene().render(painter, first.text_pane._preview.sceneRect(), first.text_pane._preview.sceneRect())
            painter.end()
            assert rendered == image
            for dialog in (first, second):
                dialog.close()
                dialog.deleteLater()
            flush(app)
            # 改过的全文跟着文档走：重新打开仍是改过的，排版保持改的时候那种。
            document.set_layout("lines")
            document.set_draft(document.text().replace("12O.OO", "120.00"))
            settings.setValue("ocr/layout", "single")
            reopened = OCRResultDialog(document)
            assert reopened.text_pane._layouts.currentData() == "lines" and "120.00" in reopened.text_pane._text.toPlainText()
            reopened.deleteLater()
            OUTPUT.mkdir(parents=True, exist_ok=True)
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                app.setProperty("theme_mode", mode)
                shown = OCRDocument(records, image)
                dialog = OCRResultDialog(shown)
                dialog.show()
                flush(app)
                dialog.text_pane._text.next_pending()
                flush(app)
                assert dialog.grab().save(str(OUTPUT / f"review-{mode}.png"))
                dialog.close()
                dialog.deleteLater()
                flush(app)
            adjacent = OCRDocument([OCRResult(QRect(10, 10, 90, 20), "第一行", .99),
                                    OCRResult(QRect(10, 35, 90, 20), "第二行", .4)], image)
            dialog = OCRResultDialog(adjacent)
            assert dialog.text_pane._text.toPlainText() == "第一行第二行"
            dialog.text_pane._text.next_pending()
            assert adjacent.focused_ids == (adjacent.results[1].item_id,)
            dialog.deleteLater()
            # 两处相同的字删掉第一处（Clay 审查 PR #47 复现）：剩下的归第二条，不再标低置信度、点原图第二条能定位。
            for mode in ("lines", "paragraph", "single"):
                twins = OCRDocument([OCRResult(QRect(10, 10, 90, 20), "100", .4),
                                     OCRResult(QRect(10, 35, 90, 20), "100", .99)], image)
                settings.setValue("ocr/layout", mode)
                dialog = OCRResultDialog(twins)
                assert twins.layout == mode
                start, end, _item = dialog.text_pane._text.spans[0]
                if mode == "lines":
                    end += 1
                cursor = dialog.text_pane._text.textCursor()
                cursor.setPosition(start)
                cursor.setPosition(end, QTextCursor.KeepAnchor)
                dialog.text_pane._text.setTextCursor(cursor)
                QTest.keyClick(dialog.text_pane._text, Qt.Key_Backspace)
                assert dialog.text_pane._text.toPlainText() == "100", (mode, dialog.text_pane._text.toPlainText())
                assert [(begin, stop, item.score) for begin, stop, item in dialog.text_pane._text.spans] == [(0, 3, .99)], \
                    (mode, dialog.text_pane._text.spans)
                assert dialog.text_pane._text.pending_spans() == []
                twins.focus((twins.results[1].item_id,))
                assert twins.focused_ids == (twins.results[1].item_id,)
                # 贴图会话保存再读回：定位照旧归第二条，不退回文字比对重猜。
                restored = OCRDocument.from_payload(twins.to_payload(), image)
                reopened = OCRResultDialog(restored)
                assert [(begin, stop, item.score) for begin, stop, item in reopened.text_pane._text.spans] == [(0, 3, .99)], \
                    (mode, reopened.text_pane._text.spans)
                reopened.deleteLater()
                # 定位数据和全文对不上（被改坏）时按损坏处理，交给贴图恢复的备份流程，不猜。
                broken = twins.to_payload()
                broken["spans"] = [[0, 3, twins.results[1].item_id], [0, 3, twins.results[0].item_id]]
                try:
                    OCRDocument.from_payload(broken, image)
                except ValueError:
                    pass
                else:
                    raise AssertionError("overlapping spans accepted")
                # 删掉第二处则第一条留在原处。
                QTest.keyClick(dialog.text_pane._text, Qt.Key_Z, Qt.ControlModifier)
                assert dialog.text_pane._text.toPlainText() == twins.recognized_text() and len(dialog.text_pane._text.spans) == 2
                start, end, _item = dialog.text_pane._text.spans[1]
                cursor.setPosition(start - (1 if mode == "lines" else 0))
                cursor.setPosition(end, QTextCursor.KeepAnchor)
                dialog.text_pane._text.setTextCursor(cursor)
                QTest.keyClick(dialog.text_pane._text, Qt.Key_Delete)
                assert [(begin, stop, item.score) for begin, stop, item in dialog.text_pane._text.spans] == [(0, 3, .4)], \
                    (mode, dialog.text_pane._text.spans)
                dialog.deleteLater()
            # 两条都改过、撤销一处（Clay 审查 PR #47 复现）：撤回原文的那条恢复定位和低置信度标记。
            settings.setValue("ocr/layout", "lines")
            pair = OCRDocument([OCRResult(QRect(10, 10, 90, 20), "Alpha", .4),
                                OCRResult(QRect(10, 35, 90, 20), "Bravo", .4)], image)
            dialog = OCRResultDialog(pair)
            for position, letter in ((1, "x"), (7, "y")):
                cursor = dialog.text_pane._text.textCursor()
                cursor.setPosition(position)
                cursor.setPosition(position + 1, QTextCursor.KeepAnchor)
                dialog.text_pane._text.setTextCursor(cursor)
                QTest.keyClicks(dialog.text_pane._text, letter)
            assert dialog.text_pane._text.toPlainText() == "Axpha\nByavo" and dialog.text_pane._text.spans == []
            QTest.keyClick(dialog.text_pane._text, Qt.Key_Z, Qt.ControlModifier)
            assert dialog.text_pane._text.toPlainText() == "Axpha\nBravo", dialog.text_pane._text.toPlainText()
            assert [(begin, stop, item.text) for begin, stop, item in dialog.text_pane._text.spans] == [(6, 11, "Bravo")]
            assert len(dialog.text_pane._text.pending_spans()) == 1
            QTest.keyClick(dialog.text_pane._text, Qt.Key_Z, Qt.ControlModifier)
            assert pair.draft is None and len(dialog.text_pane._text.spans) == 2
            dialog.deleteLater()
            legacy = OCRResultDialog([OCRResult(QRect(0, 0, 50, 20), "legacy", .9)])
            assert legacy.text_pane._preview.isHidden() and not legacy._mode_bar._buttons["table"].isEnabled()
            legacy.text_pane._copy_all()
            assert QApplication.clipboard().text() == "legacy"
            legacy.deleteLater()
            empty = OCRResultDialog([])
            assert empty.text_pane._text.toPlainText() == "" and empty.text_pane._status.text() == "未检测到文字，可直接输入"
            empty.text_pane._copy_all()
            assert QApplication.clipboard().text() == ""
            empty.deleteLater()
            flush(app)
    print("PASS: one editable full text, layouts (paragraph/lines/single), confirm before re-layout drops edits")
    print("PASS: text <-> image locate both ways, low-confidence wave marks + F8, edits never touch image layer")
    print("PASS: rotated polygon, clean scene render, reopen keeps edits, legacy/empty")
    print(f"Review screenshots: {OUTPUT}")


if __name__ == "__main__":
    main()
