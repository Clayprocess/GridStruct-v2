"""同一组合成单元格在独立表格与文档内表格中应走相同的翻译边界。"""

from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QWidget

from ocr import OCRDocument
from table.document_reference import DocumentReference
from table.document_view import DocumentPane
from table.layout import PageLayout, TableBlock
from table.model import GridSpec, Rect, TableCell, TableDocument
from table.reference import TableReference
from table.session import TranslationCache
from tools.check_recognition_workbench import wait
from translation import is_value_block, skip_reason


HEADERS = (
    "ACCOUNT NAME", "ACCOUNT TYPE", "ACCOUNT NUMBER", "CURRENCY", "CLOSING BALANCE",
    "LIEN AMOUNT", "AVAILABLE BALANCE", "CORPORATE CURRENT ACCOUNT", "COMBINED LIMIT",
    "REVOLVING LOAN", "WORLD CORPORATE MC", "W/W EXPORT LINE", "WW IMPORT LINE",
    "Balance", "Currency", "Quantity", "Remark", "Others", "Qty.", "Amount!",
    "Amount/Interest Rate", "Guarantor/Maturity Date", "Collateral/Guarantor",
    "Short-Term Loan", "SHORT-TERM LOAN", "SHORT—TERM LOAN", "Interest_Rate",
    "ＡＭＯＵＮＴ / Rate",
)
IDENTIFIER_HEADERS = ("Reference No.", "Account No.", "Order ID")
PROTECTED = (
    "", "  ", "… / —", "0309", "1,234.50", "(1,234.50)", "－１２３", "−12.50", "12.5%",
    "（＄１２．５０）", "USD 1,234.50", "人民币（大写）壹佰元整", "2026-03-09", "March 9, 2026",
    "2026Q1", "2025年3月至2026年3月", "二〇二六年三月九日", "=SUM(A:B)", "+1-2", "-foo", "@foo",
    " ＝SUM(A:B) ", "＋foo", "－foo", "＠foo", "No. 12345", "ID: ABC-01", "编号：ABC",
    "ID LONG-TOKEN", "No. custom-code",
    "000-123456-000", "００３０９", "USD", "NGN", "HKD", "CNY", "EUR", "GBP", "JPY", "MC",
    "ＡＢ－ＣＤ", " ＵＳＤ ", "A", "a", "A-B", "AB-CD", "FX/MM", "X_Y_Z", "INV-007", "TX2026A",
    "B2B-12", "YES11",
)


@pytest.mark.parametrize("text", HEADERS)
def test_header_goes_to_translation(text):
    assert skip_reason(text) == ""


@pytest.mark.parametrize("text", IDENTIFIER_HEADERS)
def test_marker_without_identifier_is_a_header(text):
    assert skip_reason(text) is None


@pytest.mark.parametrize("text", PROTECTED)
def test_value_stays_local(text):
    assert skip_reason(text)


@pytest.mark.parametrize("text", ["NGN", "=SUM(A:A)", "ID: ABC", "Year 2"])
def test_paragraph_policy_is_distinct(text):
    assert skip_reason(text)
    assert not is_value_block(text)


@pytest.mark.parametrize("reference", [TableReference, DocumentReference])
def test_model_receives_only_headers(qapp, monkeypatch, reference):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    headers = HEADERS + IDENTIFIER_HEADERS
    texts = headers + PROTECTED
    grid = GridSpec(tuple(30 * i for i in range(len(texts) + 1)), (0, 300))
    document = TableDocument(grid, tuple((TableCell(text),) for text in texts))
    with (patch("translation.is_installed", return_value=True),
          patch("translation.TranslationClient.translate", return_value="译文") as model):
        if reference is TableReference:
            owner = QWidget()
            cells = tuple((i, 0, f"A{i + 1}", text) for i, text in enumerate(texts))
            panel = TableReference(owner, document=document, types=("text",), cells=cells,
                                   spans=[(1, 1)] * len(cells), show_address=True)
            output = panel.output
        else:
            height = grid.horizontal_lines[-1]
            block = TableBlock(Rect(0, 0, 300, height), "region", (), document)
            page = PageLayout("page", (), (300, height), (block,), (), ())
            owner = DocumentPane(OCRDocument(()), None, page)
            panel = DocumentReference(owner, TranslationCache())
            output = panel.output.views[0]
        try:
            wait(qapp, lambda: panel.task is None, "表格翻译未完成")
            calls = [call.args[:3] for call in model.call_args_list]
            assert calls == [(text, "en", "zh") for text in headers]
            results = tuple(output.item(i, 0).text() for i in range(len(texts)))
            assert results == ("译文",) * len(headers) + PROTECTED
        finally:
            panel.close()
            owner.close()
