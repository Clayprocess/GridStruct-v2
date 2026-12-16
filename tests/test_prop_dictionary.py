"""按便携词库的磁盘格式独立验收，不借用构建器的分桶函数。"""

from contextlib import nullcontext
import hashlib
from itertools import pairwise
import json
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
import zlib

from hypothesis import example, given, strategies as st
import pytest

import dictionary
from dictionary import build, lookup


@pytest.fixture(scope="module")
def corpus():
    raw = dictionary._PATH.read_bytes()
    offsets = struct.unpack_from("<1025I", raw)
    assert offsets[0] == 4100 and offsets[-1] == len(raw)
    entries = {}
    for index, (start, end) in enumerate(pairwise(offsets)):
        assert start < end
        block = json.loads(zlib.decompress(raw[start:end]))
        for word in block:
            assert zlib.crc32(word.encode()) % 1024 == index
        entries.update(block)
    return entries, tuple(entries)


def test_all_buckets_and_one_hop_aliases(corpus):
    entries, _ = corpus
    chinese = re.compile(r"[\u4e00-\u9fff]")
    for word, entry in entries.items():
        if isinstance(entry, str):
            assert isinstance(entries.get(entry), list), (word, entry)
        else:
            sound, senses, forms = entry
            assert isinstance(sound, str) and isinstance(forms, list)
            assert senses and all(chinese.search(text) for tag, text in senses), word
            assert all(label and form for label, form in (s.rsplit(" ", 1) for s in forms))


def test_all_results_are_readable(corpus):
    entries, _ = corpus
    # 桶已逐个解压校验，复用解压结果走真实门控、跳转和释义排版。
    with (
        patch.object(Path, "open", lambda *_: nullcontext()),
        patch.object(dictionary, "_read", lambda stream, key: entries.get(key)),
    ):
        for word in entries:
            result = lookup(word)["result"]
            assert result and result == result.rstrip(), word


def test_displayed_form_survives_missing_source_lemma():
    source = [
        "word,exchange,bnc,frq,collins,tag,translation,phonetic",
        "factor,p:factored,1,0,,,n. 因素,",
        "factored,0:factore,0,0,,,,",
    ]
    assert build._entries(source)["factored"] == "factor"
    assert lookup("factored")["headword"] == "factor"


def test_all_displayed_forms_resolve(corpus):
    entries, _ = corpus
    missing = [
        (word, form)
        for word, entry in entries.items()
        if isinstance(entry, list)
        for form in entry[2]
        if form.rsplit(" ", 1)[1] not in entries
    ]
    assert not missing, (len(missing), missing[:5])


@given(
    st.text("abcDEFGxyz", min_size=1, max_size=12),
    st.sampled_from(["中", "1", " ", ".", "--", "Ａ", "_", "’"]),
)
@example("cash", "--")
def test_non_words_do_not_open_dictionary(stem, separator):
    with patch.object(Path, "open", side_effect=AssertionError("门控前不应读取词库")):
        for word in (stem + separator + "flow", "-" + stem, stem + "-"):
            assert lookup(word) is None


@pytest.mark.parametrize("selected, word", [
    ("news,", "news"), ('"location".', "location"), ("(role)", "role"),
    ("company's", "company"), (" 【“Company’S”】。 ", "Company"),
    ("（year-on-year）", "year-on-year"),
])
def test_word_with_punctuation(selected, word):
    expected = lookup(word)
    assert expected and lookup(selected) == expected


@given(st.data(), st.text(" \t\n\u3000", max_size=5))
def test_lookup_normalization(corpus, data, pad):
    entries, words = corpus
    word = words[data.draw(st.integers(0, len(words) - 1))]
    mask = data.draw(st.integers(0, (1 << len(word)) - 1))
    variant = "".join(c.upper() if mask & (1 << i) else c for i, c in enumerate(word))
    base = dictionary._lookup_core(word)
    head = entries[word] if isinstance(entries[word], str) else word
    assert base["headword"] == head
    assert [base["phonetic"], base["senses"], base["forms"]] == entries[head]
    assert base["result"] and base["result"] == base["result"].rstrip()
    assert dictionary._lookup_core(variant) == dict(base, word=variant)
    assert lookup(pad + variant + pad) == lookup(variant)


@given(st.sampled_from(["cash-flow", "year-on-year", "email", "am", "are", "traveling"]))
@example("traveling")
@example("am")
@example("are")
@example("cash-flow")
@example("year-on-year")
@example("email")
def test_office_and_irregular_words(word):
    assert lookup(word)["headword"] == {"am": "be", "are": "be", "traveling": "travel"}.get(
        word, word
    )


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    directory = tmp_path_factory.mktemp("dictionary")
    source = directory / "mini.csv"
    source.write_bytes(
        (
            "word,exchange,bnc,frq,collins,tag,translation,phonetic\n"
            "fizz,s:fizzes,1,0,,,n. 气泡,fi:z\n"
            "fizzes,0:fizz,0,0,,,,\n"
        ).encode()
    )
    path = directory / "mini.zdict"
    with (
        patch.object(build, "_SOURCE", hashlib.sha256(source.read_bytes()).hexdigest()),
        patch.object(build, "_PATH", path),
        patch.object(dictionary, "_PATH", path),
    ):
        build.build(source)
        expected = dict(
            headword="fizz",
            phonetic="fiːz",
            senses=[["n.", "气泡"]],
            forms=["复数 fizzes"],
            result="n. 气泡",
        )
        for key in ("fizz", "fizzes"):
            assert lookup(key) == dict(expected, word=key)
    return path.read_bytes()


@given(key=st.sampled_from(["fizz", "fizzes"]), data=st.data())
def test_corrupt_block_falls_back(mini, key, data):
    # 只破坏本次查询依赖的桶。独立桶损坏不应阻断其他词。
    index = 4 * (zlib.crc32(key.encode()) % 1024)
    start, end = struct.unpack_from("<II", mini, index)
    pos = data.draw(st.integers(start, end - 1))
    flipped = bytearray(mini)
    flipped[pos] ^= 1 << data.draw(st.integers(0, 7))
    shifted = bytearray(mini)
    struct.pack_into("<I", shifted, index, data.draw(st.integers(start + 1, end)))
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "core.zdict"
        with patch.object(dictionary, "_PATH", path):
            # DEFLATE 的末尾填充位不参与校验，翻转它并未损坏数据。
            try:
                readable = zlib.decompress(flipped[start:end])
            except zlib.error:
                readable = None
            path.write_bytes(flipped)
            if readable is None:
                assert lookup("fizzes") is None
            else:
                assert readable == zlib.decompress(mini[start:end])
                assert lookup("fizzes")["headword"] == "fizz"
            for damaged in (mini[:pos], shifted, mini[: index + 7]):
                path.write_bytes(damaged)
                assert lookup("fizzes") is None
