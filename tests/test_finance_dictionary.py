"""财务词典、截图停留取词和桌面划词共用同一份结果。"""

from pathlib import Path
import subprocess
import sys

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTextEdit

from annotate.word_popup import WordPopup
from dictionary import lookup
from dictionary.terms import TERMS
from selection.card import SelectionCard
from selection.uia import Selection


@pytest.mark.parametrize("word", TERMS)
def test_term(word):
    title, note = TERMS[word]
    assert lookup(f"【（{word.swapcase()}）】，")["result"] == f"{title}\n{note}"


@pytest.mark.parametrize("text,display,plain", [
    ("$1.25M", "1,250,000 美元", "1250000"),
    ("USD 3.5B", "3,500,000,000 美元", "3500000000"),
    ("250K", "250,000", "250000"),
    ("250 bps", "2.50%", "2.50%"),
    ("-0.5 BPS", "-0.005%", "-0.005%"),
    ("1,500 千元", "1,500,000 元", "1500000"),
    ("3.2 万", "32,000", "32000"),
    ("1.5 亿", "150,000,000", "150000000"),
    ("50 万美元", "500,000 美元", "500000"),
    ("0.0001234K", "0.1234", "0.1234"),
    ("-￥3.25万", "-32,500 元", "-32500"),
])
def test_amount(text, display, plain):
    entry = lookup(f"（{text}）")
    assert entry["result"] == "= " + display
    assert entry["copyValue"] == plain


@pytest.mark.parametrize("text", [
    "2026", "100", "12345", "1,500", "2026/12/16", "2026-12-16", "2026年12月16日",
    ".5M", "v1.2.3", "1.2.3M", "v2.5M", "123MB", "4.5m", "12,34K", "USD 250 bps", "50%",
])
def test_no_conversion(text):
    assert lookup(text) is None


def test_both_cards():
    # 离屏浮卡销毁时可能释放共享 QScreen，隔离后不影响后续录屏用例。
    subprocess.run(
        [sys.executable, "-c", "from tests.test_finance_dictionary import _check_cards; _check_cards()"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


def _check_cards():
    app = QApplication([])
    _check_hover(app)
    _check_selection(app)


def _check_hover(qapp):
    editor = QTextEdit()
    editor.resize(500, 150)
    popup = WordPopup(editor)
    editor.show()
    try:
        for text, expected in [("SG&A", "销售、一般及管理费用"), ("USD 3.5B", "= 3,500,000,000 美元"),
                               ("50 万美元", "= 500,000 美元"), ("250 bps", "= 2.50%")]:
            editor.setPlainText(f"📊（{text}）")
            cursor = editor.textCursor()
            cursor.setPosition(4)
            point = editor.cursorRect(cursor).center() + QPoint(1, 0)
            QTest.mouseMove(editor.viewport(), QPoint(1, 1))
            QTest.mouseMove(editor.viewport(), point)
            QTest.qWait(410)
            assert popup.isVisible() and popup.meaning.text().startswith(expected)
        QTest.mouseClick(popup.meaning, Qt.LeftButton)
        assert qapp.clipboard().text() == "2.50%"
        assert popup.phonetic.text() == "已复制"
        for text in ("2026", "2026-12-16", "1.2.3M", "v1.2M", "12,34K"):
            editor.setPlainText(text)
            cursor = editor.textCursor()
            cursor.setPosition(len(text) - 2)
            popup._point = editor.cursorRect(cursor).center()
            popup._lookup()
            assert not popup.isVisible()
    finally:
        editor.close()
        editor.deleteLater()


def _check_selection(qapp):
    card = SelectionCard()
    try:
        card.present(Selection("（M&A）"))
        assert "兼并与收购" in card.root.property("result")
        card.present(Selection("$1.25M"))
        QTest.qWait(250)
        assert card.root.property("result") == "= 1,250,000 美元"
        items = [card.root]
        while items:
            item = items.pop()
            if item.objectName() == "conversion" and item.isEnabled():
                break
            items.extend(item.childItems())
        else:
            pytest.fail("未找到换算值")
        point = item.mapToScene(QPointF(20, item.height() / 2)).toPoint()
        QTest.mouseClick(card, Qt.LeftButton, pos=point)
        assert qapp.clipboard().text() == "1250000"
    finally:
        card.close()
        card.deleteLater()
