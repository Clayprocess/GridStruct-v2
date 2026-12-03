"""离线包只接受随代码审核的固定模型和运行时；包自身不能声明信任。"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import uuid
import stat
import tempfile
import zipfile


class TranslationError(RuntimeError):
    pass


class TranslationCancelled(TranslationError):
    pass


@dataclass(frozen=True)
class ModelPackage:
    package_id: str
    model_sha256: str
    model_size: int
    runtime_sha256: str
    runtime_size: int
    executable: str
    platform: str
    model_license_sha256: str
    runtime_license_sha256: str


# 用户指定的唯一模型契约；不代表翻译评分或 Windows 实机验收已通过。
# 固定来源与 revision 见 docs/hymt3-integration.md；不接受包内覆盖这些值。
CANDIDATE = ModelPackage(
    "hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v1",
    "41d295931796d3f82a24268646f87911b9dc360ebc1dc06fa310f0453e3a5a66",
    951023424,
    "b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d",
    25565576,
    "llama-completion.exe",
    "win32-x86_64",
    "974b62424d5627567283a4808181293e3ea53894cea7e75341d8e9f5f1b874cc",
    "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d",
)


def check_cancel(cancel):
    if cancel.is_set():
        raise TranslationCancelled("已取消")


def _hash(stream, cancel):
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        check_cancel(cancel)
        digest.update(chunk)
    return digest.hexdigest()


def _verify(path, expected, cancel):
    if path.is_symlink() or not path.is_file():
        raise TranslationError("模型包文件缺失或路径无效，请重新导入经校验的离线包。")
    with path.open("rb") as stream:
        if _hash(stream, cancel) != expected:
            raise TranslationError("模型包校验失败，文件可能已损坏。请重新获取离线包。")


def _members(archive, max_size):
    entries = archive.infolist()
    if len(entries) > 256 or sum(item.file_size for item in entries) > max_size:
        raise TranslationError("离线包大小或文件数量不符合约定。")
    seen = set()
    for item in entries:
        path = PurePosixPath(item.filename)
        # Windows 解压同样拒绝盘符、ADS、保留路径、大小写重复与符号链接。
        if (not item.filename or "\\" in item.filename or ":" in item.filename
                or path.is_absolute() or ".." in path.parts
                or any(part.rstrip(" .") != part for part in path.parts)
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.filename.casefold() in seen or item.flag_bits & 1):
            raise TranslationError("离线包含有不安全或重复的路径。")
        seen.add(item.filename.casefold())
    return entries


def _copy(source, destination, cancel):
    with destination.open("xb") as output:
        while chunk := source.read(1024 * 1024):
            check_cancel(cancel)
            output.write(chunk)


def verify_install(directory, package, cancel):
    """每次推理前在工作线程校验，不能只信安装标记或修改时间。"""
    if directory.is_symlink():
        raise TranslationError("模型目录不能是符号链接。")
    _verify(directory / "model.gguf", package.model_sha256, cancel)
    _verify(directory / "runtime.zip", package.runtime_sha256, cancel)
    _verify(directory / "LICENSE-MODEL.txt", package.model_license_sha256, cancel)
    _verify(directory / "LICENSE-RUNTIME.txt", package.runtime_license_sha256, cancel)
    runtime = directory / "runtime"
    with zipfile.ZipFile(directory / "runtime.zip") as archive:
        expected = set()
        for item in _members(archive, 512 * 1024 * 1024):
            if item.is_dir():
                continue
            expected.add(item.filename)
            with archive.open(item) as stream:
                digest = _hash(stream, cancel)
            _verify(runtime / item.filename, digest, cancel)
        actual = {path.relative_to(runtime).as_posix() for path in runtime.rglob("*") if path.is_file()}
        if actual != expected or any(path.is_symlink() for path in runtime.rglob("*")):
            raise TranslationError("运行时目录内容已变更，请重新安装模型包。")
    if not (runtime / package.executable).is_file():
        raise TranslationError("模型包缺少约定的本地运行时。")
    return runtime / package.executable


def install_package(source, root, package, cancel):
    """在同卷临时目录校验完整包后发布；中断/失败不触及已有安装。"""
    root.mkdir(parents=True, exist_ok=True)
    destination = root / package.package_id
    with tempfile.TemporaryDirectory(prefix=".install-", dir=root) as staging:
        stage = Path(staging) / "payload"
        stage.mkdir()
        with zipfile.ZipFile(source) as archive:
            entries = _members(archive, package.model_size + package.runtime_size + 1024 * 1024)
            expected = {"package.json", "model.gguf", "runtime.zip", "LICENSE-MODEL.txt", "LICENSE-RUNTIME.txt"}
            if {item.filename for item in entries} != expected:
                raise TranslationError("离线包内容不符合本版本格式。")
            if archive.getinfo("package.json").file_size > 4096:
                raise TranslationError("离线包说明过大。")
            manifest = json.loads(archive.read("package.json"))
            if manifest != {"schema": 1, "package_id": package.package_id}:
                raise TranslationError("此模型包不受当前版本支持。")
            for name, size in (("model.gguf", package.model_size), ("runtime.zip", package.runtime_size)):
                if archive.getinfo(name).file_size != size:
                    raise TranslationError("离线包文件大小不符。")
            for name in expected - {"package.json"}:
                with archive.open(name) as stream:
                    _copy(stream, stage / name, cancel)
        _verify(stage / "model.gguf", package.model_sha256, cancel)
        _verify(stage / "runtime.zip", package.runtime_sha256, cancel)
        _verify(stage / "LICENSE-MODEL.txt", package.model_license_sha256, cancel)
        _verify(stage / "LICENSE-RUNTIME.txt", package.runtime_license_sha256, cancel)
        runtime = stage / "runtime"
        runtime.mkdir()
        with zipfile.ZipFile(stage / "runtime.zip") as archive:
            for item in _members(archive, 512 * 1024 * 1024):
                target = runtime / item.filename
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as stream:
                        _copy(stream, target, cancel)
        verify_install(stage, package, cancel)
        check_cancel(cancel)
        backup = root / f".replaced-{uuid.uuid4().hex}"
        if destination.is_symlink():
            raise TranslationError("模型目录不能是符号链接。")
        if destination.exists():
            try:
                verify_install(destination, package, cancel)
            except TranslationCancelled:
                raise
            except TranslationError:
                # 完整新包已校验成功才替换损坏版本；替换失败回滚旧目录。
                destination.rename(backup)
            else:
                return "已校验并复用现有离线模型。"
        try:
            stage.rename(destination)
        except OSError:
            if backup.exists():
                backup.rename(destination)
            raise
        if backup.exists():
            try:
                shutil.rmtree(backup)
            except OSError as error:
                raise TranslationError(f"模型已安装，但旧备份未清理，请手动移除：{backup}") from error
    return "离线模型安装完成，可在本机重复使用。"
