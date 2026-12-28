from pathlib import Path

import pytest

from translation.glossary import Glossary, normalize_glossary_key


def write(path: Path, text: str, encoding="utf-8"):
    path.write_text(text, encoding=encoding)


def test_utf8_bom_gb18030_and_header_aliases(tmp_path):
    write(tmp_path / "01.tsv", "英文术语\t中文译法\t备注\nClosing Balance\t期末余额\t忽略\n", "utf-8-sig")
    write(tmp_path / "02.csv", "source,target,状态\nAccount No,账号,ok\n", "gb18030")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("Closing\nBalance") == "期末余额"
    assert glossary.lookup("Account No") == "账号"
    assert glossary.total_entries == 2


def test_default_columns_and_comments(tmp_path):
    write(tmp_path / "terms.tsv", "# comment\nA  B\t甲乙\n\nC,D\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("a b") == "甲乙"
    assert glossary.lookup("c") is None


def test_normalization_and_trailing_colon(tmp_path):
    write(tmp_path / "terms.tsv", "Source\tTarget\n（Closing／Balance）\t期末余额\nTotal\t合计\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert normalize_glossary_key(" （Closing／Balance）： ") == "(closing/balance):"
    assert glossary.lookup("（Closing／Balance）") == "期末余额"
    assert glossary.lookup("Total：") == "合计："


def test_nfkc_fullwidth_ascii_and_chinese_punctuation(tmp_path):
    write(tmp_path / "terms.tsv", "source\ttarget\nA,B\t甲乙\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("Ａ，Ｂ") == "甲乙"


def test_exact_cell_only_and_direction_safety(tmp_path):
    write(tmp_path / "terms.tsv", "Source\tTarget\nBalance\t余额\nFX\t外汇\nL/C\t信用证\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("Opening Balance") is None
    assert glossary.lookup("Balance", ("zh", "en")) is None
    assert glossary.lookup("余额", ("en", "zh")) is None
    assert glossary.lookup("FX") == "外汇"
    assert glossary.lookup("L/C") == "信用证"


@pytest.mark.parametrize("value", ["2024", "1 200", "1,200元", "(1,200)", "2024/01/01",
                                    "2024年1月1日", "１２３", "=SUM(A1:A5)"])
def test_values_and_formulas_are_protected(tmp_path, value):
    write(tmp_path / "terms.tsv", f"Source\tTarget\n{value}\t错误\n")
    assert Glossary(tmp_path, enabled=True).lookup(value) is None


def test_builtin_finance_is_opt_in_and_local_terms_override(tmp_path):
    write(tmp_path / "local.tsv", "source\ttarget\nbank confirmation\t本地银行确认\n")
    disabled = Glossary(tmp_path, enabled=True, builtin_finance=False)
    assert disabled.lookup("bank confirmation") == "本地银行确认"
    enabled = Glossary(tmp_path, enabled=True, builtin_finance=True)
    assert enabled.lookup("bank confirmation") == "本地银行确认"
    assert enabled.builtin_entries == 543
    assert enabled.total_entries == 543
    assert enabled.fingerprint


def test_file_order_and_later_rows_override(tmp_path):
    write(tmp_path / "a.tsv", "source\ttarget\nTerm\t早\nTerm\t行后\n")
    write(tmp_path / "b.tsv", "source\ttarget\nTerm\t文件后\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("term") == "文件后"


def test_disabled_files_and_fingerprint(tmp_path):
    write(tmp_path / "a.tsv", "source\ttarget\nTerm\t译文\n")
    glossary = Glossary(tmp_path, enabled=True, disabled_files=["a.tsv"])
    assert glossary.lookup("Term") is None
    assert glossary.fingerprint == ""
    glossary.reload(disabled_files=[])
    fingerprint = glossary.fingerprint
    assert fingerprint
    glossary.reload(enabled=False)
    assert glossary.fingerprint == ""


def test_import_overwrites_and_delete_cleans_disabled(tmp_path):
    source = tmp_path / "new.csv"
    write(source, "source,target\nTerm,初版\n")
    glossary = Glossary(tmp_path / "glossary", enabled=False, disabled_files=["new.csv"])
    target = glossary.import_glossary_file(source)
    assert target.read_text() == source.read_text()
    assert glossary.enabled
    assert "new.csv" not in glossary.disabled_files
    write(source, "source,target\nTerm,新版\n")
    glossary.import_glossary_file(source)
    assert glossary.lookup("Term") == "新版"
    glossary.disabled_files.add("new.csv")
    glossary.delete_glossary_file("new.csv")
    assert not target.exists()
    assert "new.csv" not in glossary.disabled_files


def test_import_same_file_and_file_as_directory_are_safe(tmp_path):
    glossary_dir = tmp_path / "glossary"
    glossary_dir.mkdir()
    source = glossary_dir / "same.tsv"
    write(source, "source\ttarget\nTerm\t译文\n")
    glossary = Glossary(glossary_dir, enabled=True)
    assert glossary.import_glossary_file(source) == source
    occupied = tmp_path / "occupied"
    occupied.write_text("file")
    assert Glossary(occupied, enabled=True).entries == {}


def test_bad_file_is_reported_and_skipped(tmp_path):
    (tmp_path / "broken.tsv").write_bytes(b"\xff\xfe\xff")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.entries == {}
    assert glossary.files[0].error
