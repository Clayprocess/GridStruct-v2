"""便携英汉词典。只读取选中词及其原形所在的压缩块。"""

from functools import lru_cache
import json
from pathlib import Path
import re
import struct
import zlib

from .finance import HOVER_PATTERN as HOVER_PATTERN, finance_entry

_PATH = Path(__file__).resolve().parents[1] / "assets/app/dictionary/core.zdict"
_DEFAULT_PATH = _PATH
_WORD = re.compile("[a-zA-Z]+(?:-[a-zA-Z]+)*")
_BLOCKS = 1024


def _bucket(word):
    return zlib.crc32(word.encode()) % _BLOCKS


@lru_cache(maxsize=64)
def _read_bucket(bucket):
    # 相邻的两个偏移量界定一个独立压缩块，仅缓存只读内置词库的热点桶（上限约 300 KB）。
    with _DEFAULT_PATH.open("rb") as stream:
        stream.seek(bucket * 4)
        start, end = struct.unpack("<II", stream.read(8))
        stream.seek(start)
        return json.loads(zlib.decompress(stream.read(end - start)))


def _read(stream, word):
    # 兼容直接传文件流与测试替换 _PATH 路径。
    bucket = _bucket(word)
    if stream == _DEFAULT_PATH:
        return _read_bucket(bucket).get(word)
    if isinstance(stream, Path):
        with stream.open("rb") as handle:
            handle.seek(bucket * 4)
            start, end = struct.unpack("<II", handle.read(8))
            handle.seek(start)
            return json.loads(zlib.decompress(handle.read(end - start))).get(word)
    stream.seek(bucket * 4)
    start, end = struct.unpack("<II", stream.read(8))
    stream.seek(start)
    return json.loads(zlib.decompress(stream.read(end - start))).get(word)


def lookup(text):
    # 括号按外层标点处理。前导小数点属于数值，不能与句末标点一起剥掉。
    punctuation = """ ;:!?"'()[]{}“”‘’（）【】，。；：！？《》"""
    word = text.strip().lstrip(punctuation).rstrip(punctuation + ".,")
    if not re.match(r"[.,]+[0-9]", word):
        word = word.lstrip(".,")
    if word.endswith(("'s", "’s", "'S", "’S")):
        word = word[:-2]
    return finance_entry(word) or _lookup_core(word)


def _lookup_core(word):
    if not _WORD.fullmatch(word):
        return None
    key = word.lower()
    try:
        entry = _read(_PATH, key)
        if isinstance(entry, str):
            key = entry
            entry = _read(_PATH, key)
    except (OSError, struct.error, zlib.error, ValueError):
        # 便携资源缺失或损坏时，保留划词原有的翻译路径。
        return None
    if not entry:
        return None
    phonetic, senses, forms = entry
    return {
        "word": word,
        "headword": key,
        "phonetic": phonetic,
        "senses": [list(pair) for pair in senses],
        "forms": list(forms),
        "result": "\n".join(f"{tag} {meaning}".strip() for tag, meaning in senses),
    }
