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

class MemorySettings(dict):
    def value(self, key, default=None, **kwargs):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value

    def sync(self):
        return None


def test_default_finance_first_release_records_source_hash(tmp_path, monkeypatch):
    import hashlib
    import translation.glossary as module

    source = tmp_path / "builtin.tsv"
    write(source, "source\ttarget\nTerm\t版本一\n")
    monkeypatch.setattr(module, "_builtin_path", lambda: source)
    settings = MemorySettings()
    target = module.ensure_default_finance(settings, tmp_path / "user-data" / "translation" / "glossary")
    assert target.read_text() == source.read_text()
    assert settings["translation_glossary_default_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_read_only_glossary_load_does_not_create_directory(tmp_path, monkeypatch):
    import settings
    from translation.glossary import Glossary

    root = tmp_path / "user-data"
    monkeypatch.setattr(settings, "data_directory", lambda **kwargs: root)
    glossary = Glossary.from_settings(MemorySettings())
    assert glossary.directory == root / "translation" / "glossary"
    assert not glossary.directory.exists()


def test_default_finance_upgrade_respects_user_edits_and_restore_keeps_other_files(tmp_path, monkeypatch):
    import translation.glossary as module

    source = tmp_path / "builtin.tsv"
    directory = tmp_path / "glossary"
    write(source, "source\ttarget\nTerm\t版本一\n")
    monkeypatch.setattr(module, "_builtin_path", lambda: source)
    settings = MemorySettings()
    target = module.ensure_default_finance(settings, directory)
    write(source, "source\ttarget\nTerm\t版本二\n")
    module.ensure_default_finance(settings, directory)
    assert "版本二" in target.read_text()

    write(target, "source\ttarget\nTerm\t用户版本\n")
    write(source, "source\ttarget\nTerm\t版本三\n")
    module.ensure_default_finance(settings, directory)
    assert "用户版本" in target.read_text()
    target.unlink()
    module.ensure_default_finance(settings, directory)
    assert not target.exists()

    custom = directory / "custom.csv"
    write(custom, "source,target\nCustom,自定义\n")
    module.ensure_default_finance(settings, directory, force=True)
    assert target.exists() and custom.exists()
    assert "版本三" in target.read_text()


def test_open_directory_releases_default_finance(tmp_path, monkeypatch):
    import translation.glossary as module

    source = tmp_path / "builtin.tsv"
    write(source, "source\ttarget\nTerm\t译文\n")
    monkeypatch.setattr(module, "_builtin_path", lambda: source)
    settings = MemorySettings()
    directory = module.open_glossary_dir(settings, tmp_path / "glossary")
    assert directory.joinpath("default-finance.tsv").read_text() == source.read_text()


def test_ensure_current_reloads_external_file_changes_and_new_files(tmp_path):
    import os
    import time

    terms = tmp_path / "terms.tsv"
    write(terms, "source\ttarget\nTerm\t初版\n")
    glossary = Glossary(tmp_path, enabled=True)
    fingerprint = glossary.fingerprint
    time.sleep(0.002)
    write(terms, "source\ttarget\nTerm\t新版\n")
    os.utime(terms, None)
    glossary.ensure_current()
    assert glossary.lookup("Term") == "新版"
    assert glossary.fingerprint != fingerprint
    extra = tmp_path / "extra.csv"
    write(extra, "source,target\nOther,新增\n")
    glossary.ensure_current()
    assert glossary.lookup("Other") == "新增"


def test_disabled_reload_short_circuits_without_reading_disk(tmp_path, monkeypatch):
    import translation.glossary as module

    write(tmp_path / "terms.tsv", "source\ttarget\nTerm\t译文\n")
    calls = 0
    original_read = module._read_file

    def counting_read(path):
        nonlocal calls
        calls += 1
        return original_read(path)

    monkeypatch.setattr(module, "_read_file", counting_read)
    glossary = Glossary(tmp_path, enabled=False)
    assert calls == 0
    assert glossary.entries == {}
    assert glossary.files == ()
    assert glossary.fingerprint == ""
    glossary.ensure_current()
    assert calls == 0
    glossary.reload(enabled=True)
    assert calls == 1
    assert glossary.lookup("Term") == "译文"


def test_load_glossary_caches_by_signature_and_reloads_on_change(tmp_path, monkeypatch):
    import os
    import time
    import translation.glossary as module

    terms = tmp_path / "terms.tsv"
    write(terms, "source\ttarget\nTerm\t初版\n")
    calls = 0
    original_read = module._read_file

    def counting_read(path):
        nonlocal calls
        calls += 1
        return original_read(path)

    monkeypatch.setattr(module, "_read_file", counting_read)
    settings = MemorySettings({"translation/glossary_enabled": True})
    first = module.load_glossary(settings=settings, directory=tmp_path)
    second = module.load_glossary(settings=settings, directory=tmp_path)
    assert first is not second
    assert first.entries is second.entries
    assert calls == 1
    assert second.lookup("Term") == "初版"

    time.sleep(0.002)
    write(terms, "source\ttarget\nTerm\t新版\n")
    os.utime(terms, None)
    third = module.load_glossary(settings=settings, directory=tmp_path)
    assert third is not first
    assert calls == 2
    assert third.lookup("Term") == "新版"

    # 独立配置组合互不串台，且模块级导入不会污染已缓存的关闭实例。
    disabled = module.load_glossary(settings=MemorySettings({"translation/glossary_enabled": False}), directory=tmp_path)
    assert disabled is not first
    assert not disabled.enabled
    src = tmp_path / "incoming.csv"
    write(src, "source,target\nAdded,导入\n", "utf-8-sig")
    module.import_glossary_file(src, settings=MemorySettings({"translation/glossary_enabled": False}),
                                directory=tmp_path / "sub")
    assert not disabled.enabled


def test_streaming_utf8_bom_csv_and_ascii_fast_path(tmp_path):
    write(tmp_path / "bom.csv", "# 注释\n\nsource,target\n  Net   Income ,净利润\n", "utf-8-sig")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("net income") == "净利润"
    assert glossary.lookup("NET   INCOME:") == "净利润："
    assert glossary.lookup("净利润") is None


def test_detect_tab_delimiter_when_first_line_target_is_empty(tmp_path):
    write(tmp_path / "terms.txt", "discard\t\nNet\t净值\n")
    glossary = Glossary(tmp_path, enabled=True)
    assert glossary.lookup("Net") == "净值"


def test_load_glossary_toctou_write_during_read_does_not_cache_stale(tmp_path, monkeypatch):
    import os
    import time
    import translation.glossary as module

    terms = tmp_path / "terms.tsv"
    write(terms, "source\ttarget\nTerm\t旧词\n")
    original_read = module._read_file
    mutated = False

    def racing_read(path):
        nonlocal mutated
        result = original_read(path)
        if not mutated and path == terms:
            mutated = True
            time.sleep(0.002)
            write(terms, "source\ttarget\nTerm\t更长的新词条译文\n")
            os.utime(terms, None)
        return result

    monkeypatch.setattr(module, "_read_file", racing_read)
    settings = MemorySettings({"translation/glossary_enabled": True})
    loaded = [module.load_glossary(settings=settings, directory=tmp_path) for _ in range(3)]
    assert [g.lookup("Term") for g in loaded] == ["更长的新词条译文"] * 3

    # 连续两次读间隙均被改写时，绝不能将不稳定结果写入缓存。
    burst = tmp_path / "burst"
    burst.mkdir()
    burst_terms = burst / "terms.tsv"
    write(burst_terms, "source\ttarget\nTerm\t初始\n")
    remaining_mutations = 2

    def burst_read(path):
        nonlocal remaining_mutations
        result = original_read(path)
        if remaining_mutations > 0 and path == burst_terms:
            remaining_mutations -= 1
            time.sleep(0.002)
            write(burst_terms, f"source\ttarget\nTerm\t变更版本_{2 - remaining_mutations}_更长内容\n")
            os.utime(burst_terms, None)
        return result

    monkeypatch.setattr(module, "_read_file", burst_read)
    unstable = module.load_glossary(settings=settings, directory=burst)
    assert unstable._source_signature is None
    assert (burst.resolve(), False, frozenset()) not in module._GLOSSARY_CACHE
    stable = module.load_glossary(settings=settings, directory=burst)
    assert stable.lookup("Term") == "变更版本_2_更长内容"
    assert (burst.resolve(), False, frozenset()) in module._GLOSSARY_CACHE


def test_load_glossary_detects_builtin_file_changes(tmp_path, monkeypatch):
    import os
    import time
    import translation.glossary as module

    builtin = tmp_path / "builtin.tsv"
    gdir = tmp_path / "glossary"
    gdir.mkdir()
    write(builtin, "source\ttarget\nAudit Fee\t审计费旧\n")
    monkeypatch.setattr(module, "_builtin_path", lambda: builtin)
    settings = MemorySettings({
        "translation/glossary_enabled": True,
        "translation/glossary_builtin_finance": True,
    })

    first = module.load_glossary(settings=settings, directory=gdir)
    assert first.lookup("Audit Fee") == "审计费旧"

    time.sleep(0.002)
    write(builtin, "source\ttarget\nAudit Fee\t审计费新版本\n")
    os.utime(builtin, None)

    second = module.load_glossary(settings=settings, directory=gdir)
    assert second.lookup("Audit Fee") == "审计费新版本"
    first.ensure_current()
    assert first.lookup("Audit Fee") == "审计费新版本"


def test_load_glossary_caller_mutation_does_not_poison_cache(tmp_path):
    import translation.glossary as module

    write(tmp_path / "terms.tsv", "source\ttarget\nTerm\t译文\n")
    settings = MemorySettings({"translation/glossary_enabled": True})
    first = module.load_glossary(settings=settings, directory=tmp_path)
    assert first.enabled and first.lookup("Term") == "译文"

    first.reload(enabled=False)
    first.disabled_files.add("terms.tsv")
    assert not first.enabled

    second = module.load_glossary(settings=settings, directory=tmp_path)
    assert second is not first
    assert second.enabled
    assert "terms.tsv" not in second.disabled_files
    assert second.lookup("Term") == "译文"
