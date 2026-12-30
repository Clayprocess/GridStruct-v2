"""本地表格术语表。仅用于表格单元格的整格直出，不参与普通文本翻译。"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import shutil
import sys
from threading import Lock
import unicodedata
from typing import Iterable


_ALLOWED_SUFFIXES = {".tsv", ".csv", ".txt"}
_SOURCE_ALIASES = {"英文术语", "英文", "原文", "术语", "source", "src", "en", "english", "term"}
_TARGET_ALIASES = {"中文译法", "中文", "译文", "译法", "target", "tgt", "zh", "cn", "chinese", "translation"}
_PUNCTUATION = str.maketrans({
    "，": ",", "。": ".", "？": "?", "！": "!", "、": ",", "：": ":",
    "；": ";", "（": "(", "）": ")", "【": "[", "】": "]", "／": "/",
})
_VALUE_RE = re.compile(
    r"^[\s]*(?:\(\s*)?[+\-]?[+$€£¥]?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:[\s,]+\d{3})*(?:\.\d+)?\s*(?:%|USD|CNY|RMB|EUR|GBP|JPY|元|美元|欧元|英镑)?\s*\)?[\s]*$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"^[\s]*(?:\d{4}年\d{1,2}月\d{1,2}日|\d{2,4}([./-]\d{1,2}){1,2})[\s]*$")
_FORMULA_RE = re.compile(r"^\s*=")
_WS_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_PURE_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def normalize_glossary_key(text: str) -> str:
    """将术语键规范化，保持大小写和全角标点差异不影响整格匹配。"""
    if not isinstance(text, str):
        raise TypeError("术语键必须是字符串")
    if text.isascii():
        return " ".join(text.split()).lower()
    text = unicodedata.normalize("NFKC", text).strip().translate(_PUNCTUATION)
    return _WS_RE.sub(" ", text).casefold()


def _header_key(text: str) -> str:
    return _WS_RE.sub("", text.strip().casefold())


_SOURCE_HEADER_KEYS = frozenset(_header_key(alias) for alias in _SOURCE_ALIASES)
_TARGET_HEADER_KEYS = frozenset(_header_key(alias) for alias in _TARGET_ALIASES)


def _is_protected_value(text: str) -> bool:
    return bool(_FORMULA_RE.match(text) or _VALUE_RE.fullmatch(text) or _DATE_RE.fullmatch(text))


def _is_pure_chinese(text: str) -> bool:
    if text.isascii():
        return False
    return bool(_PURE_CJK_RE.fullmatch(_NON_WORD_RE.sub("", text)))


@dataclass(frozen=True)
class GlossaryFile:
    name: str
    entries: int
    enabled: bool
    error: str = ""


class Glossary:
    """可重载的本地术语表集合。实例不持有 Qt 或界面状态。"""

    def __init__(self, directory: str | Path | None = None, *, enabled: bool = False,
                 disabled_files: Iterable[str] = (), builtin_finance: bool = False):
        self.directory = Path(directory) if directory is not None else glossary_directory()
        self.enabled = bool(enabled)
        self.builtin_finance = bool(builtin_finance)
        self.disabled_files = {str(name) for name in disabled_files}
        self.entries: dict[str, str] = {}
        self.files: tuple[GlossaryFile, ...] = ()
        self.fingerprint = ""
        self._directory_signature: tuple[tuple[str, int, int], ...] | None = None
        self.reload()

    @classmethod
    def from_settings(cls, settings=None, directory: str | Path | None = None) -> "Glossary":
        settings = _resolve_settings(settings)
        enabled = _setting_bool(settings, "translation/glossary_enabled", False)
        builtin_finance = _setting_bool(settings, "translation/glossary_builtin_finance", False)
        disabled = _setting_list(settings, "translation/glossary_disabled_files")
        return cls(directory, enabled=enabled, disabled_files=disabled, builtin_finance=builtin_finance)

    def reload(self, *, enabled: bool | None = None, disabled_files: Iterable[str] | None = None,
               builtin_finance: bool | None = None) -> "Glossary":
        if enabled is not None:
            self.enabled = bool(enabled)
        if disabled_files is not None:
            self.disabled_files = {str(name) for name in disabled_files}
        if builtin_finance is not None:
            self.builtin_finance = bool(builtin_finance)
        if not self.enabled:
            self.entries = {}
            self.files = ()
            self._directory_signature = None
            self.fingerprint = ""
            return self
        entries: dict[str, str] = {}
        summaries: list[GlossaryFile] = []
        if not self.directory.is_dir():
            if self.builtin_finance:
                entries.update(_builtin_entries())
            self.entries = entries
            self.files = ()
            self._directory_signature = _directory_signature(self.directory)
            self._update_fingerprint()
            return self
        if self.builtin_finance:
            entries.update(_builtin_entries())
        for path in sorted((p for p in self.directory.iterdir() if p.is_file() and p.suffix.lower() in _ALLOWED_SUFFIXES),
                           key=lambda item: (item.name.casefold(), item.name)):
            file_entries, error = _read_file(path)
            file_enabled = path.name not in self.disabled_files
            if file_enabled:
                entries.update(file_entries)
            summaries.append(GlossaryFile(path.name, len(file_entries), file_enabled, error))
        self.entries = entries
        self.files = tuple(summaries)
        self._directory_signature = _directory_signature(self.directory)
        self._update_fingerprint()
        return self

    def ensure_current(self) -> "Glossary":
        """目录文件签名未变化时 O(1) 返回，变化后立即重载。"""
        if not self.enabled:
            return self
        signature = _directory_signature(self.directory)
        if signature != self._directory_signature:
            self.reload()
        return self

    def _update_fingerprint(self):
        if self.enabled and self.entries:
            canonical = "\n".join(f"{key}\t{self.entries[key]}" for key in sorted(self.entries))
            self.fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        else:
            self.fingerprint = ""

    @property
    def total_entries(self) -> int:
        return len(self.entries) if self.enabled else 0

    @property
    def builtin_entries(self) -> int:
        return len(_builtin_entries()) if self.enabled and self.builtin_finance else 0

    def lookup(self, text: str, direction: tuple[str, str] | None = None) -> str | None:
        """只在英译中方向返回整格译文，未命中返回 None。"""
        if not self.enabled or not self.entries or not isinstance(text, str):
            return None
        source, target = direction or ("en", "zh")
        if (source, target) != ("en", "zh") or _is_pure_chinese(text) or _is_protected_value(text):
            return None
        key = normalize_glossary_key(text)
        result = self.entries.get(key)
        add_colon = False
        if result is None and text.rstrip().endswith((":", "：")):
            without_colon = text.rstrip()[:-1].rstrip()
            result = self.entries.get(normalize_glossary_key(without_colon))
            add_colon = result is not None
        if result is None:
            return None
        if add_colon and not result.endswith("："):
            result += "："
        return result

    def summary(self) -> dict:
        return {
            "enabled": self.enabled,
            "builtin_finance": self.builtin_finance,
            "builtin_entries": self.builtin_entries,
            "fingerprint": self.fingerprint,
            "total_entries": self.total_entries,
            "files": tuple({"name": item.name, "entries": item.entries, "enabled": item.enabled, "error": item.error}
                           for item in self.files),
        }

    def import_glossary_file(self, src_path: str | Path) -> Path:
        source = Path(src_path)
        if source.suffix.lower() not in _ALLOWED_SUFFIXES:
            raise ValueError("术语表仅支持 .tsv、.csv 或 .txt 文件")
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / source.name
        if source.resolve() == target.resolve():
            self.disabled_files.discard(target.name)
            self.reload(enabled=True)
            return target
        shutil.copyfile(source, target)
        self.disabled_files.discard(target.name)
        self.reload(enabled=True)
        return target

    def delete_glossary_file(self, filename: str) -> None:
        name = Path(filename).name
        if name != filename or Path(name).suffix.lower() not in _ALLOWED_SUFFIXES:
            raise ValueError("无效的术语表文件名")
        path = self.directory / name
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        self.disabled_files.discard(name)
        self.reload()

    def open_glossary_dir(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory


def glossary_directory() -> Path:
    """解析 user-data 下的目录，读取设置时不提前创建 glossary 目录。"""
    try:
        from settings import data_directory
        try:
            root = data_directory(create=False)
        except TypeError:  # 兼容旧测试和外部调用的无参 monkeypatch
            root = data_directory()
        return root / "translation" / "glossary"
    except (ImportError, OSError):
        root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        return root / "user-data" / "translation" / "glossary"


def _directory_signature(directory: Path) -> tuple[tuple[str, int, int], ...]:
    if not directory.is_dir():
        return ()
    return tuple(sorted(
        ((path.name, path.stat().st_mtime_ns, path.stat().st_size)
         for path in directory.iterdir()
         if path.is_file() and path.suffix.lower() in _ALLOWED_SUFFIXES),
        key=lambda item: (item[0].casefold(), item[0])))


def builtin_finance_path(directory: str | Path | None = None) -> Path:
    return (Path(directory) if directory is not None else glossary_directory()) / "default-finance.tsv"


def builtin_finance_sha256() -> str:
    return hashlib.sha256(_builtin_path().read_bytes()).hexdigest()


def _setting_value(settings, key: str, default):
    if settings is None:
        return default
    return settings.value(key, default) if hasattr(settings, "value") else settings.get(key, default)


def _settings_set(settings, key: str, value) -> None:
    if settings is None:
        return
    if hasattr(settings, "setValue"):
        settings.setValue(key, value)
        settings.sync()
    else:
        settings[key] = value


def ensure_default_finance(settings=None, directory: str | Path | None = None, *, force=False) -> Path:
    """首次使用释放默认词表，升级时仅覆盖程序上次写入且未被改动的文件。"""
    if settings is None:
        try:
            from settings import get_settings
            settings = get_settings()
        except (ImportError, OSError):
            settings = None
    target = builtin_finance_path(directory)
    source = _builtin_path()
    current_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    previous_hash = str(_setting_value(settings, "translation_glossary_default_sha256", "") or "")
    target_hash = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else ""
    should_write = force or (not previous_hash and not target.exists())
    if not should_write and previous_hash and previous_hash != current_hash:
        should_write = target.is_file() and target_hash == previous_hash
    if should_write:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    if should_write or (previous_hash and previous_hash == current_hash):
        _settings_set(settings, "translation_glossary_default_sha256", current_hash)
    return target

def _builtin_path() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return root / "assets" / "app" / "glossary" / "builtin_finance_glossary.tsv"


_BUILTIN_CACHE: tuple[tuple[Path, int, int], dict[str, str]] | None = None
_GLOSSARY_CACHE: dict[tuple[Path, bool, bool, frozenset[str]], Glossary] = {}
_GLOSSARY_LOCK = Lock()


def _resolve_settings(settings):
    if settings is None:
        try:
            from settings import get_settings
            return get_settings()
        except (ImportError, OSError):
            return None
    return settings


def _builtin_entries() -> dict[str, str]:
    global _BUILTIN_CACHE
    path = _builtin_path()
    if not path.is_file():
        return {}
    stat = path.stat()
    signature = (path.resolve(), stat.st_mtime_ns, stat.st_size)
    cached = _BUILTIN_CACHE
    if cached is not None and cached[0] == signature:
        return cached[1]
    entries, _ = _read_file(path)
    _BUILTIN_CACHE = (signature, entries)
    return entries


def load_glossary(settings=None, directory: str | Path | None = None) -> Glossary:
    resolved = _resolve_settings(settings)
    enabled = _setting_bool(resolved, "translation/glossary_enabled", False)
    builtin_finance = _setting_bool(resolved, "translation/glossary_builtin_finance", False)
    disabled = _setting_list(resolved, "translation/glossary_disabled_files")
    target_dir = Path(directory) if directory is not None else glossary_directory()
    key = (target_dir.resolve(), enabled, builtin_finance, frozenset(disabled))
    with _GLOSSARY_LOCK:
        glossary = _GLOSSARY_CACHE.get(key)
        if glossary is None:
            if len(_GLOSSARY_CACHE) >= 16:
                _GLOSSARY_CACHE.pop(next(iter(_GLOSSARY_CACHE)))
            glossary = Glossary(target_dir, enabled=enabled, disabled_files=disabled, builtin_finance=builtin_finance)
            _GLOSSARY_CACHE[key] = glossary
        else:
            glossary.ensure_current()
    return glossary


def import_glossary_file(src_path: str | Path, settings=None, directory: str | Path | None = None) -> Path:
    return Glossary.from_settings(settings=settings, directory=directory).import_glossary_file(src_path)


def delete_glossary_file(filename: str, settings=None, directory: str | Path | None = None) -> None:
    Glossary.from_settings(settings=settings, directory=directory).delete_glossary_file(filename)


def open_glossary_dir(settings=None, directory: str | Path | None = None) -> Path:
    target = ensure_default_finance(settings=settings, directory=directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.parent


def _setting_bool(settings, key: str, default: bool) -> bool:
    if settings is None:
        return default
    value = settings.value(key, default) if hasattr(settings, "value") else settings.get(key, default)
    return str(value).lower() == "true" if isinstance(value, str) else bool(value)


def _setting_list(settings, key: str) -> list[str]:
    if settings is None:
        return []
    value = settings.value(key, [], type=list) if hasattr(settings, "value") else settings.get(key, [])
    if isinstance(value, str):
        return [item for item in value.split(",") if item]
    return [str(item) for item in (value or [])]


def _detect_delimiter(path: Path, stream) -> str:
    if path.suffix.lower() == ".tsv":
        return "\t"
    for line in stream:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return "\t" if "\t" in stripped else ","
    return ","


def _read_stream(path: Path, stream) -> dict[str, str]:
    delimiter = _detect_delimiter(path, stream)
    if path.suffix.lower() != ".tsv":
        stream.seek(0)
    source_index, target_index = 0, 1
    required = 1
    checked_header = False
    entries: dict[str, str] = {}
    for row in csv.reader(stream, delimiter=delimiter):
        if not row or row[0].lstrip().startswith("#"):
            continue
        if not checked_header:
            if not any(cell.strip() for cell in row):
                continue
            checked_header = True
            source_header = next((i for i, cell in enumerate(row) if _header_key(cell) in _SOURCE_HEADER_KEYS), None)
            target_header = next((i for i, cell in enumerate(row) if _header_key(cell) in _TARGET_HEADER_KEYS), None)
            if source_header is not None and target_header is not None:
                source_index, target_index = source_header, target_header
                required = max(source_index, target_index)
                continue
        if required >= len(row):
            continue
        source, target = row[source_index].strip(), row[target_index].strip()
        if source and target:
            entries[normalize_glossary_key(source)] = target
    return entries


def _read_file(path: Path) -> tuple[dict[str, str], str]:
    last_decode_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with path.open("r", encoding=encoding, newline="") as stream:
                return _read_stream(path, stream), ""
        except UnicodeDecodeError as exc:
            last_decode_error = exc
            continue
        except (OSError, UnicodeError, csv.Error, IndexError) as exc:
            return {}, f"无法读取：{exc}"
    return {}, f"无法读取：{last_decode_error or '无法按 UTF-8 或 GB18030 解码'}"
