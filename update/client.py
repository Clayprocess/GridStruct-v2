"""只在显式调用时访问分发站。暂存区位于安装目录旁，保证替换不跨卷。"""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from urllib.request import HTTPRedirectHandler, build_opener
from zipfile import ZipFile

from .manifest import (
    LAYERS, MAX_MANIFEST, checked_path, content_hash, describe, layer_for, origin, parse_manifest,
)

MANIFEST_URL = ""  # 正式部署时填 https://自有域名/stable/manifest.json，或设置 GRIDSTRUCT_UPDATE_URL。
RECEIPT = ".gridstruct-installed.json"


def manifest_url():
    return os.environ.get("GRIDSTRUCT_UPDATE_URL", MANIFEST_URL)


def check_root(root):
    if not root.is_dir() or any(part.casefold() == "user-data" for part in root.resolve().parts):
        raise ValueError("安装目录无效，禁止更新用户数据目录")
    checked_path(root, RECEIPT)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url):
    response = build_opener(_NoRedirect).open(url, timeout=30)
    if response.status != 200:
        response.close()
        raise ValueError(f"更新服务返回 HTTP {response.status}")
    return response


def fetch_manifest(url=None):
    url = url or manifest_url()
    origin(url)
    with _get(url) as response:
        raw = response.read(MAX_MANIFEST + 1)
    return parse_manifest(raw, url)


def obsolete_files(root, data):
    # 旧版便携包没有收据。只移除上次成功安装、此次已下架且本地未被修改的文件。
    receipt = checked_path(root, RECEIPT)
    if not receipt.exists():
        return []
    current = {p.casefold() for layer in data["layers"].values() for p in layer["files"]}
    previous = json.loads(receipt.read_bytes())
    removed = []
    for name, info in previous.items():
        layer_for(name)
        if name.casefold() not in current:
            path = checked_path(root, name)
            if path.is_file():
                with path.open("rb") as stream:
                    if describe(stream) == info:
                        removed.append(name)
    return removed


def changed_layers(root, data):
    """按实际安装字节比对。首次从整包升级也能跳过未变的层。"""
    root = Path(root)
    changed = {layer_for(name) for name in obsolete_files(root, data)}
    for name in LAYERS:
        layer = data["layers"][name]
        installed = {}
        for path in layer["files"]:
            file = checked_path(root, path)
            if file.exists():
                if not file.is_file():
                    raise ValueError(f"目标不是普通文件 {file}")
                with file.open("rb") as stream:
                    installed[path] = describe(stream)
        if content_hash(installed) != layer["content_sha256"]:
            changed.add(name)
    return tuple(name for name in LAYERS if name in changed)


def verify(stream, expected, dest=None):
    if describe(stream, dest, limit=expected["size"]) != {
        "size": expected["size"], "sha256": expected["sha256"]
    }:
        raise ValueError("更新文件大小或 SHA-256 不符")


def _download(layer, directory):
    archive = directory / "layer.zip"
    with _get(layer["url"]) as response, archive.open("xb") as dest:
        verify(response, layer, dest)
    files = layer["files"]
    with ZipFile(archive) as zipped:
        if len(zipped.filelist) != len(files) or set(zipped.namelist()) != files.keys():
            raise ValueError("ZIP 条目与清单不符")
        for info in zipped.infolist():
            entry = files[info.filename]
            if (info.orig_filename != info.filename or info.file_size != entry["size"]
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                    or info.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)):
                raise ValueError(f"ZIP 条目类型或大小无效 {info.filename}")
            path = checked_path(directory, "files/" + info.filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipped.open(info) as source, path.open("xb") as dest:
                verify(source, entry, dest)
    archive.unlink()


@dataclass(frozen=True)
class StagedUpdate:
    root: Path
    directory: Path
    url: str
    digest: str
    layers: tuple[str, ...]

    def __post_init__(self):
        if (self.directory.parent != self.root.parent or self.directory == self.root
                or not self.directory.name.startswith(".gridstruct-update-")):
            raise ValueError("暂存目录无效")

    def discard(self):
        shutil.rmtree(self.directory)


def stage_update(root, url=None):
    """无变化返回 None。成功后交给 apply_staged_update，用户取消则调用 discard。"""
    root = Path(root).absolute()
    check_root(root)
    url = url or manifest_url()
    data = fetch_manifest(url)
    layers = changed_layers(root, data)
    if not layers:
        return None
    directory = Path(tempfile.mkdtemp(prefix=".gridstruct-update-", dir=root.parent))
    try:
        for name in layers:
            _download(data["layers"][name], directory)
        raw = json.dumps(data, ensure_ascii=False).encode()
        (directory / "manifest.json").write_bytes(raw)
        return StagedUpdate(root, directory, url, hashlib.sha256(raw).hexdigest(), layers)
    except BaseException:
        shutil.rmtree(directory)
        raise
