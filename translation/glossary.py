"""本地表格术语表。仅用于表格单元格的整格直出，不参与普通文本翻译。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import csv
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from threading import Lock
from types import MappingProxyType
import unicodedata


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


_EMPTY_ENTRIES: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class GlossaryFile:
    name: str
    entries: int
    enabled: bool
    error: str = ""


@dataclass(frozen=True)
class _GlossarySnapshot:
    signature: tuple | None
    entries: Mapping[str, str]
    files: tuple[GlossaryFile, ...]
    fingerprint: str


class Glossary:
    """可重载的本地术语表集合。实例不持有 Qt 或界面状态。"""

    def __init__(self, directory: str | Path | None = None, *, enabled: bool = False,
                 disabled_files: Iterable[str] = (), builtin_finance: bool = False):
        self.directory = Path(directory) if directory is not None else glossary_directory()
        self.enabled = bool(enabled)
        self.builtin_finance = bool(builtin_finance)
        self.disabled_files = {str(name) for name in disabled_files}
        self.entries: Mapping[str, str] = _EMPTY_ENTRIES
        self.files: tuple[GlossaryFile, ...] = ()
        self.fingerprint = ""
        self._source_signature: tuple | None = None
        self.reload()

    @classmethod
    def _from_snapshot(cls, directory: Path, *, enabled: bool, disabled_files: Iterable[str],
                       builtin_finance: bool, snapshot: _GlossarySnapshot) -> "Glossary":
        instance = cls.__new__(cls)
        instance.directory = directory
        instance.enabled = bool(enabled)
        instance.builtin_finance = bool(builtin_finance)
        instance.disabled_files = {str(name) for name in disabled_files}
        instance.entries = snapshot.entries
        instance.files = snapshot.files
        instance.fingerprint = snapshot.fingerprint
        instance._source_signature = snapshot.signature
        return instance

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
            self.entries = _EMPTY_ENTRIES
            self.files = ()
            self._source_signature = None
            self.fingerprint = ""
            return self
        snapshot = _build_snapshot(self.directory, self.builtin_finance, frozenset(self.disabled_files))
        self.entries = snapshot.entries
        self.files = snapshot.files
        self._source_signature = snapshot.signature
        self.fingerprint = snapshot.fingerprint
        return self

    def ensure_current(self) -> "Glossary":
        """目录与内置词表签名未变化时 O(1) 返回，变化后立即重载。"""
        if not self.enabled:
            return self
        signature = _source_signature(self.directory, self.builtin_finance)
        if signature != self._source_signature:
            self.reload()
        return self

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


def _directory_signature(directory: Path) -> tuple[tuple[str, int, int, int], ...]:
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return ()
    items: list[tuple[str, int, int, int]] = []
    for entry in entries:
        if Path(entry.name).suffix.lower() not in _ALLOWED_SUFFIXES:
            continue
        try:
            st = entry.stat(follow_symlinks=True)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            items.append((entry.name, st.st_mtime_ns, st.st_size, st.st_ino))
    items.sort(key=lambda item: (item[0].casefold(), item[0]))
    return tuple(items)


def _builtin_signature() -> tuple[Path, int, int, int] | None:
    path = _builtin_path()
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (path.resolve(), st.st_mtime_ns, st.st_size, st.st_ino)


def _source_signature(directory: Path, builtin_finance: bool) -> tuple:
    return (_directory_signature(directory), _builtin_signature() if builtin_finance else None)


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


_BUILTIN_CACHE: tuple[tuple[Path, int, int, int], Mapping[str, str]] | None = None
_GLOSSARY_CACHE: dict[tuple[Path, bool, frozenset[str]], _GlossarySnapshot] = {}
_GLOSSARY_LOCK = Lock()


def _resolve_settings(settings):
    if settings is None:
        try:
            from settings import get_settings
            return get_settings()
        except (ImportError, OSError):
            return None
    return settings


def _compute_fingerprint(entries: Mapping[str, str]) -> str:
    if not entries:
        return ""
    canonical = "\n".join(f"{key}\t{entries[key]}" for key in sorted(entries))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _builtin_entries() -> Mapping[str, str]:
    global _BUILTIN_CACHE
    path = _builtin_path()
    entries: dict[str, str] = {}
    for _ in range(2):
        before = _builtin_signature()
        if before is None:
            return _EMPTY_ENTRIES
        with _GLOSSARY_LOCK:
            cached = _BUILTIN_CACHE
            if cached is not None and cached[0] == before:
                return cached[1]
        entries, _ = _read_file(path)
        after = _builtin_signature()
        if before == after:
            frozen = MappingProxyType(entries)
            with _GLOSSARY_LOCK:
                _BUILTIN_CACHE = (after, frozen)
            return frozen
    return MappingProxyType(entries)


def _parse_sources(directory: Path, builtin_finance: bool,
                   disabled_files: frozenset[str]) -> tuple[dict[str, str], tuple[GlossaryFile, ...]]:
    entries: dict[str, str] = {}
    if builtin_finance:
        entries.update(_builtin_entries())
    if not directory.is_dir():
        return entries, ()
    summaries: list[GlossaryFile] = []
    for path in sorted((p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in _ALLOWED_SUFFIXES),
                       key=lambda item: (item.name.casefold(), item.name)):
        file_entries, error = _read_file(path)
        file_enabled = path.name not in disabled_files
        if file_enabled:
            entries.update(file_entries)
        summaries.append(GlossaryFile(path.name, len(file_entries), file_enabled, error))
    return entries, tuple(summaries)


def _build_snapshot(directory: Path, builtin_finance: bool,
                    disabled_files: frozenset[str]) -> _GlossarySnapshot:
    # 读写间隙若文件变化，重读一次；仍不稳定则不写签名，禁止把陈旧快照放入缓存。
    signature: tuple | None = None
    entries: dict[str, str] = {}
    files: tuple[GlossaryFile, ...] = ()
    for _ in range(2):
        before = _source_signature(directory, builtin_finance)
        entries, files = _parse_sources(directory, builtin_finance, disabled_files)
        after = _source_signature(directory, builtin_finance)
        if before == after:
            signature = after
            break
    return _GlossarySnapshot(signature, MappingProxyType(entries), files, _compute_fingerprint(entries))


def load_glossary(settings=None, directory: str | Path | None = None) -> Glossary:
    resolved = _resolve_settings(settings)
    enabled = _setting_bool(resolved, "translation/glossary_enabled", False)
    builtin_finance = _setting_bool(resolved, "translation/glossary_builtin_finance", False)
    disabled = _setting_list(resolved, "translation/glossary_disabled_files")
    target_dir = Path(directory) if directory is not None else glossary_directory()
    if not enabled:
        return Glossary(target_dir, enabled=False, disabled_files=disabled, builtin_finance=builtin_finance)
    disabled_key = frozenset(disabled)
    key = (target_dir.resolve(), builtin_finance, disabled_key)
    current_signature = _source_signature(target_dir, builtin_finance)
    with _GLOSSARY_LOCK:
        snapshot = _GLOSSARY_CACHE.get(key)
    if snapshot is None or snapshot.signature != current_signature:
        snapshot = _build_snapshot(target_dir, builtin_finance, disabled_key)
        if snapshot.signature is not None:
            with _GLOSSARY_LOCK:
                if len(_GLOSSARY_CACHE) >= 16 and key not in _GLOSSARY_CACHE:
                    _GLOSSARY_CACHE.pop(next(iter(_GLOSSARY_CACHE)))
                _GLOSSARY_CACHE[key] = snapshot
    return Glossary._from_snapshot(target_dir, enabled=True, disabled_files=disabled,
                                   builtin_finance=builtin_finance, snapshot=snapshot)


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
            return "\t" if "\t" in line else ","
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
