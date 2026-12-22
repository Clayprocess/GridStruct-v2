import pytest

from translation.integrity import skip_reason


@pytest.mark.parametrize("text", [
    "银行账号", "银行分账号", "合同号", "序号", "产品编号", "客户代码",
    "客户编码", "单号", "代码", "Account No.", "Order ID",
])
def test_identifier_header_is_translatable(text):
    assert skip_reason(text) is None


@pytest.mark.parametrize("text", [
    "账号：622848001234", "单号 PO-2026-01", "ID: A-009", "IBAN GB29NWBK...",
    "No. 1024", "6228480012345678", "17,431,480.4", "12.5%", "=SUM(A1:A5)",
    "PO-2026-001", "编号：ABC", "No. ABC", "Order ID: ABC",
])
def test_identifier_and_financial_values_are_skipped(text):
    assert skip_reason(text)
