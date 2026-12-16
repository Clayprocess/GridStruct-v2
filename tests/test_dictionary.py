"""真实便携词库，覆盖词形、原词优先和未命中路径。"""

import json
import struct
from time import perf_counter
from zipfile import ZipFile
import zlib

import pytest

import dictionary


@pytest.mark.parametrize("word, lemma, meaning", [
    ("  Invoices ", "invoice", "发票"),
    ("hello!", "hello", "喂"),
    ("audited", "audit", "审计"),
    ("running", "run", "跑"),
    ("studies", "study", "学习"),
    ("children", "child", "孩子"),
    ("went", "go", "去"),
    ("paid", "pay", "支付"),
    ("written", "write", "写"),
    ("happier", "happy", "快乐"),
    ("bigger", "big", "大"),
    ("better", "good", "好"),
    ("fastest", "fast", "快"),
    ("liabilities", "liability", "负债"),
    ("receivables", "receivable", "应收"),
    ("accounting", "accounting", "会计"),
    ("business", "business", "业务"),
    ("emails", "email", "电子邮件"),
    ("writing", "write", "写"),
    ("balance", "balance", "余额"),
    ("IFRS", "ifrs", "国际财务报告准则"),
    ("statements", "statement", "报表"),
    ("WELL-KNOWN", "well-known", "众所周知"),
    ("long-term", "long-term", "长期"),
    ("E-mail", "e-mail", "电子邮件"),
])
def test_lookup(word, lemma, meaning):
    entry = dictionary.lookup(word)
    assert entry["headword"] == lemma
    assert meaning in entry["result"]
    assert entry["result"] == "\n".join(
        f"{tag} {text}".strip() for tag, text in entry["senses"])


@pytest.mark.parametrize("text", ["", "two words", "I am.", "20", "税", "word2", "-tax",
                                  "one--two", "未知word", "hel!lo", "zzqxxxyyy", "runningsss"])
def test_fallback(text):
    assert dictionary.lookup(text) is None


def test_unreadable_dictionary(tmp_path, monkeypatch):
    path = tmp_path / "core.zdict"
    monkeypatch.setattr(dictionary, "_PATH", path)
    assert dictionary.lookup("balance") is None
    path.write_bytes(b"broken")
    assert dictionary.lookup("balance") is None


def test_index_and_aliases():
    raw = dictionary._PATH.read_bytes()
    assert len(raw) <= 6_000_000
    count = dictionary._BLOCKS
    offsets = struct.unpack_from(f"<{count + 1}I", raw)
    assert offsets[0] == (count + 1) * 4 and offsets[-1] == len(raw)
    heads, aliases = set(), set()
    for index, (start, end) in enumerate(zip(offsets, offsets[1:])):
        for word, entry in json.loads(zlib.decompress(raw[start:end])).items():
            assert dictionary._bucket(word) == index
            if isinstance(entry, str):
                aliases.add(entry)
            else:
                sound, senses, forms = entry
                assert senses and all(text for tag, text in senses)
                heads.add(word)
    assert 20_000 <= len(heads) <= 50_000
    assert aliases <= heads


def test_lookup_time():
    # 在相同循环中覆盖直接命中、二次读取原形以及未命中，按每次查询计时。
    durations = []
    for word in ["balance", "invoice", "receivables", "studied", "zzqxxxyyy"] * 100:
        start = perf_counter()
        dictionary.lookup(word)
        durations.append(perf_counter() - start)
    assert sorted(durations)[474] < .005


def test_portable_dictionary(tmp_path, monkeypatch):
    from tools import build_portable as build
    from update import layer_for

    monkeypatch.setattr(build, "MODELS", ())
    bundle = tmp_path / "GridStruct-V2"
    bundle.mkdir()
    files = {name: b"test" for name in (*build.EXECUTABLES, "LICENSE", "THIRD_PARTY_NOTICES.md")}
    for name, data in files.items():
        (bundle / name).write_bytes(data)
    resource = "_internal/" + build.DICTIONARY
    assert dictionary._PATH == build.ROOT / build.DICTIONARY
    assert layer_for(resource) == "app"
    license_name = build.DICTIONARY_LICENSE
    files[resource] = dictionary._PATH.read_bytes()
    files[license_name] = (build.ROOT / license_name).read_bytes()
    archive = tmp_path / "test.zip"
    hashes = {build.DICTIONARY: build.sha256(dictionary._PATH)}

    def verify(contents):
        with ZipFile(archive, "w") as zipped:
            for name, data in contents.items():
                zipped.writestr(f"{bundle.name}/{name}", data)
        build.verify_archive(archive, bundle, hashes)

    verify(files)
    for name in (resource, license_name):
        with pytest.raises(RuntimeError, match="缺失或内容不一致"):
            verify({key: data for key, data in files.items() if key != name})
        with pytest.raises(RuntimeError, match="缺失或内容不一致"):
            verify({**files, name: b"corrupt"})
    with pytest.raises(RuntimeError, match="超出清单"):
        verify({**files, "_internal/assets/app/dictionary/ecdict.csv": b"extra"})
