"""只在显式调用时访问分发站。暂存区位于安装目录旁，保证替换不跨卷。"""

from dataclasses import dataclass
from functools import partial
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
    LAYERS, MAX_MANIFEST, checked_path, content_hash, describe, layer_for, origin, parse_manifest, version_key,
)

from .transaction import RECEIPT, locked_install

MANIFEST_URL = ""  # 正式部署时填 https://自有域名/stable/manifest.json，或设置 GRIDSTRUCT_UPDATE_URL。


def manifest_url():
    return os.environ.get("GRIDSTRUCT_UPDATE_URL", MANIFEST_URL)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url):
    response = build_opener(_NoRedirect).open(url, timeout=30)
    if response.status != 200:
        response.close()
        raise ValueError(f"更新服务返回 HTTP {response.status}")
    return response


def _manifest(url):
    origin(url)
    with _get(url) as response:
        raw = response.read(MAX_MANIFEST + 1)
    return raw, parse_manifest(raw, url)


def inspect_install(root, data, current_version, progress=None):
    """一次读取收据和新旧清单涉及的实际文件，覆盖没有收据的首次升级。"""
    receipt = checked_path(root, RECEIPT)
    raw = receipt.read_bytes() if receipt.exists() else b""
    previous = json.loads(raw) if raw else {}
    minimum = version_key(current_version)
    if "version" in previous:
        minimum = max(minimum, version_key(previous["version"]))
        previous = previous["files"]
    target = version_key(data["version"])
    if target < minimum:
        raise ValueError("禁止安装较旧版本")

    files = {path for layer in data["layers"].values() for path in layer["files"]}
    installed = {}
    for path in files.union(previous):
        if progress:
            progress("checking", 0)
        layer_for(path)
        file = checked_path(root, path)
        if file.exists():
            if not file.is_file():
                raise ValueError(f"目标不是普通文件 {file}")
            with file.open("rb") as stream:
                installed[path] = describe(stream)
    # 只能删除旧收据中仍与安装时完全相同的下架文件。
    retained = {path.casefold() for path in files}
    removed = [path for path, info in previous.items()
               if path.casefold() not in retained and path in installed and installed[path] == info]
    changed = {layer_for(path) for path in removed}
    for name, layer in data["layers"].items():
        local = {path: installed[path] for path in layer["files"] if path in installed}
        if content_hash(local) != layer["content_sha256"]:
            changed.add(name)
    if changed and target == minimum:
        raise ValueError("禁止同版本覆盖安装")
    baseline = content_hash({"receipt": hashlib.sha256(raw).hexdigest(), "files": installed})
    return tuple(name for name in LAYERS if name in changed), baseline, removed


@dataclass(frozen=True)
class UpdatePlan:
    root: Path
    url: str
    current_version: str
    version: str
    notes: str
    layers: tuple[str, ...]
    size: int
    digest: str
    baseline: str


def _plan(root, url, current_version, raw, data, progress):
    layers, baseline, _ = inspect_install(root, data, current_version, progress)
    if not layers:
        return None
    size = sum(data["layers"][name]["size"] for name in layers)
    return UpdatePlan(root, url, current_version, data["version"], data["notes"], layers, size,
                      hashlib.sha256(raw).hexdigest(), baseline)


def check_update(root, url=None, *, current_version, progress=None):
    """以当前运行版本为最低版本。向用户展示返回计划的版本、说明、分层及总字节数。"""
    root = Path(root).absolute()
    url = url or manifest_url()
    if progress:
        progress("checking", 0)
    with locked_install(root):
        return _plan(root, url, current_version, *_manifest(url), progress)


def verify(stream, expected, dest=None, on_chunk=None):
    if describe(stream, dest, limit=expected["size"], on_chunk=on_chunk) != {
        "size": expected["size"], "sha256": expected["sha256"]
    }:
        raise ValueError("更新文件大小或 SHA-256 不符")


def _download(layer, directory, progress):
    archive = directory / "layer.zip"
    if progress:
        progress("downloading", 0)
    with _get(layer["url"]) as response, archive.open("xb") as dest:
        verify(response, layer, dest, partial(progress, "downloading") if progress else None)
    if progress:
        progress("verifying", 0)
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
                verify(source, entry, dest, partial(progress, "verifying") if progress else None)
    archive.unlink()


@dataclass(frozen=True)
class StagedUpdate:
    root: Path
    directory: Path
    url: str
    digest: str
    layers: tuple[str, ...]
    baseline: str
    current_version: str

    def __post_init__(self):
        if (self.directory.parent != self.root.parent or self.directory == self.root
                or not self.directory.name.startswith(".gridstruct-update-")):
            raise ValueError("暂存目录无效")

    def discard(self):
        shutil.rmtree(self.directory)


def stage_update(plan: UpdatePlan, *, progress=None):
    """只接受用户确认过的计划。复核失败时不下载任何 ZIP，必须重新确认。"""
    if progress:
        progress("checking", 0)
    with locked_install(plan.root):
        raw, data = _manifest(plan.url)
        if _plan(plan.root, plan.url, plan.current_version, raw, data, progress) != plan:
            raise ValueError("发布清单或本机安装已变化，请重新确认")
    directory = Path(tempfile.mkdtemp(prefix=".gridstruct-update-", dir=plan.root.parent))
    try:
        for name in plan.layers:
            _download(data["layers"][name], directory, progress)
        (directory / "manifest.json").write_bytes(raw)
        return StagedUpdate(plan.root, directory, plan.url, plan.digest, plan.layers,
                            plan.baseline, plan.current_version)
    except BaseException:
        shutil.rmtree(directory)
        raise
