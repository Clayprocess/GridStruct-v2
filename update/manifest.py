"""协议 1。content_sha256 标识安装内容，sha256 标识传输的 ZIP 字节。"""

import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote, urlsplit

LAYERS = ("app", "models", "runtime")
UPDATER = "GridStruct-Updater.exe"
EXES = ("GridStruct-V2.exe", "GridStruct-Doc.exe", UPDATER)
MODELS = {
    "_internal/assets/models/" + name + ".onnx"
    for name in ("PP-OCRv6_rec_small", "PP-OCRv6_det_small", "slanet-plus")
}
CHUNK = 1024 * 1024
MAX_MANIFEST = 8 * CHUNK
GITHUB_RELEASES = "https://github.com/Clayprocess/GridStruct-v2/releases"
GITHUB_HOSTS = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})


def origin(url):
    if not isinstance(url, str) or not url.isascii() or re.search(r"[\x00-\x20\\#\x7f]", url):
        raise ValueError("更新地址无效")
    target = urlsplit(url)
    host = target.hostname
    if (target.scheme != "https" or not host or target.netloc.lower() != host or len(host) > 253
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split("."))):
        raise ValueError("更新仅支持合法 HTTPS 主机")
    if re.fullmatch(r"[0-9.]+", host):
        IPv4Address(host)
    return host


def normalize_source(url):
    """将设置里的更新源地址规范化为指定通道的清单地址。"""
    host = origin(url)
    if "?" in url:
        raise ValueError("更新地址不允许查询参数")
    path = urlsplit(url).path
    if "//" in path or "/manifest.json/" in path:
        raise ValueError("更新地址路径无效")
    path = path.removesuffix("/") or "/stable"
    for segment in path[1:].split("/"):
        # 拒绝编码后的分隔符、二次转义和点段，避免网关解码后改变目录。
        decoded = unquote(segment, errors="strict")
        if (not re.fullmatch(r"[A-Za-z0-9._~!$&'()*+,;=:@%-]+", segment)
                or decoded in (".", "..") or re.search(r"[\x00-\x1f\x7f/\\%?#]", decoded)):
            raise ValueError("更新地址路径无效")
    if not path.endswith("/manifest.json"):
        path += "/manifest.json"
    return f"https://{host}{path}"


def validate_path(path):
    # Windows 的尾部点、设备名、短文件名和数据流都可能绕过普通路径比较。
    for part in path.split("/"):
        if (not part or part.endswith((" ", ".")) or part.casefold() in {"user-data", "translation"}
                or re.search(r'[\x00-\x1f<>:"\\|?*~]', part)
                or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]", part.split(".")[0].rstrip(), re.I)):
            raise ValueError(f"禁止的更新路径 {path!r}")
    lower = path.casefold()
    filename = lower.rsplit("/", 1)[-1]
    # 与完整包 verify_archive、verify_bundle 和 QML 资源检查保持一致。
    if (filename.endswith(".gguf") or (filename.startswith("llama-") and filename.endswith(".exe"))
            or (filename.startswith(("llama", "ggml")) and filename.endswith(".dll"))
            or filename == "mtmd.dll" or (lower.startswith("_internal/qml/") and "translation" in lower)):
        raise ValueError(f"离线扩展不能进入主包 {path}")
    if "webengine" in lower or "icuuc.dll" in lower.split("/"):
        raise ValueError(f"便携版禁止的运行库 {path}")


def layer_for(path):
    validate_path(path)
    if path.casefold().startswith("_internal/assets/icons/") and not re.fullmatch(
        r"_internal/assets/icons/(README\.md|[\w-]+\.svg)", path
    ):
        raise ValueError(f"图标目录包含非图标文件 {path}")
    if path in MODELS:
        return "models"
    if path.startswith("_internal/") and not path.casefold().startswith(("_internal/qml/", "_internal/assets/")):
        return "runtime"
    if (path.startswith(("_internal/qml/", "_internal/assets/icons/", "_internal/assets/app/", "licenses/"))
            or path in (*EXES, "LICENSE", "THIRD_PARTY_NOTICES.md", "build-manifest.json", "使用说明.txt")):
        return "app"
    raise ValueError(f"不属于便携版的文件 {path!r}")


def checked_path(root: Path, name: str) -> Path:
    """清单路径已过 layer_for，另查磁盘上的链接和 Windows 联接点。"""
    path = root
    for part in ("", *name.split("/")):
        path = path / part
        if os.path.lexists(path):
            info = path.lstat()
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError(f"拒绝链接 {path}")
    return path


def describe(stream, dest=None, *, limit=None, on_chunk=None):
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(CHUNK):
        size += len(block)
        if limit is not None and size > limit:
            raise ValueError("文件超出声明大小")
        digest.update(block)
        if dest is not None:
            dest.write(block)
        if on_chunk:
            on_chunk(len(block))
    return {"size": size, "sha256": digest.hexdigest()}


def content_hash(files):
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("清单包含重复键")
    return obj


def _validate_file(entry):
    if (type(entry["size"]) is not int or entry["size"] < 0
            or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])):
        raise ValueError("文件大小或 SHA-256 无效")


def _validate_archive(entry, host, version):
    _validate_file(entry)
    if origin(entry["url"]) != host:
        raise ValueError("拒绝跨站下载")
    if host == "github.com":
        base, _, asset = entry["url"].rpartition("/")
        if (base not in {f"{GITHUB_RELEASES}/latest/download", f"{GITHUB_RELEASES}/download/v{version}"}
                or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.zip", asset)):
            raise ValueError("拒绝非本仓库同版本的发行文件")


def version_key(version):
    if not isinstance(version, str):
        raise ValueError("版本号应为数字点分格式")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+){0,2})(?:-([a-zA-Z]+)((?:\.[0-9]+)*))?", version)
    if not match or (match.group(2) and match.group(1).count(".") != 2):
        raise ValueError("版本号应为数字点分格式")
    numbers = tuple(map(int, match.group(1).split(".")))
    # 同一核心版本先按预发布名称排序，再逐段比较数字；正式版永远排在最后。
    stage = (match.group(2) or "").lower()
    revisions = tuple(map(int, (match.group(3) or "").split(".")[1:]))
    return numbers + (0,) * (3 - len(numbers)) + (not stage, stage, revisions)


class ManifestError(ValueError):
    """服务端清单不符合更新协议。"""


def parse_manifest(raw, url):
    """构建和下载共用同一协议，所有静态对象必须来自清单所在站点。"""
    try:
        return _parse_manifest(raw, url, EXES)
    except ValueError as error:
        raise ManifestError(str(error)) from error


def parse_previous_manifest(raw, url):
    """发布时只继承旧版本和翻译包，旧版无需包含新版新增的入口。"""
    return _parse_manifest(raw, url, ())


def _parse_manifest(raw, url, required_exes):
    host = origin(url)
    if len(raw) > MAX_MANIFEST:
        raise ValueError("更新清单过大")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
        version_key(data["version"])
        if host == "github.com" and url not in {
            f"{GITHUB_RELEASES}/latest/download/manifest.json",
            f"{GITHUB_RELEASES}/download/v{data['version']}/manifest.json",
        }:
            raise ValueError("拒绝非本仓库同版本的更新清单")
        if (type(data["schema"]) is not int or data["schema"] != 1
                or not isinstance(data["notes"], str) or set(data["layers"]) != set(LAYERS)):
            raise ValueError("不支持的更新清单")
        if "translation" in data:
            _validate_archive(data["translation"], host, data["version"])
        seen = set()
        for name, layer in data["layers"].items():
            _validate_archive(layer, host, data["version"])
            files = layer["files"]
            if not files or content_hash(files) != layer["content_sha256"]:
                raise ValueError(f"{name} 内容清单校验失败")
            for path, entry in files.items():
                # 仅发布工具读取上一份清单时允许旧文档入口，新包仍严格限定三个文件名。
                previous_doc = not required_exes and path == "GridStruct-V2 识别文档.exe"
                if (("app" if previous_doc else layer_for(path)) != name or path.casefold() in seen
                        or set(entry) != {"size", "sha256"}):
                    raise ValueError(f"文件归属或路径冲突 {path}")
                seen.add(path.casefold())
                _validate_file(entry)
        if (not set(required_exes) <= data["layers"]["app"]["files"].keys()
                or data["layers"]["models"]["files"].keys() != MODELS):
            raise ValueError("缺少便携版入口或识别模型")
        return data
    except (KeyError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError("更新清单格式错误") from error
