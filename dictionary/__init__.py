"""便携英汉词典。只读取选中词及其原形所在的压缩块。"""

import json
from pathlib import Path
import re
import struct
import zlib

from .finance import HOVER_PATTERN as HOVER_PATTERN, finance_entry

_PATH = Path(__file__).resolve().parents[1] / "assets/app/dictionary/core.zdict"
_WORD = re.compile("[a-zA-Z]+(?:-[a-zA-Z]+)*")
_BLOCKS = 1024


def _bucket(word):
    return zlib.crc32(word.encode()) % _BLOCKS


def _read(stream, word):
    # 相邻的两个偏移量界定一个独立压缩块，无需启动时加载全词库。
    stream.seek(_bucket(word) * 4)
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
        with _PATH.open("rb") as stream:
            entry = _read(stream, key)
            if isinstance(entry, str):
                key = entry
                entry = _read(stream, key)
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
        "senses": senses,
        "forms": forms,
        "result": "\n".join(f"{tag} {meaning}".strip() for tag, meaning in senses),
    }
