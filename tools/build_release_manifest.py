"""生成待上传的 R2 静态文件。先上传按摘要命名的 ZIP，最后发布 manifest.json。

python tools/build_release_manifest.py dist/GridStruct-V2 --version 2.1.0 --notes "改进识别" \
    --base-url https://updates.example.org/stable --output dist/release-2.1.0
--translation-zip 可附带同目录托管的独立扩展元数据，原 ZIP 另行上传。
"""

import argparse
import json
from pathlib import Path
import sys
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.icon_checks import check_icon_files
from update import (
    EXES, LAYERS, checked_path, content_hash, describe, layer_for, origin, parse_manifest, validate_path,
)


def collect(bundle, directory, groups):
    for file in sorted(directory.iterdir()):
        if file.name.casefold() == "user-data":
            continue
        path = file.relative_to(bundle).as_posix()
        checked_path(bundle, path)
        if file.is_dir():
            validate_path(path)
            collect(bundle, file, groups)
        elif file.is_file():
            groups[layer_for(path)].append(path)
        else:
            raise ValueError(f"非普通文件 {path}")


def pack(bundle, paths, output, name, base):
    archive = output / f"{name}.zip"
    files = {}
    with ZipFile(archive, "x") as zipped:
        for path in paths:
            # 文件时间和本机权限不参与分包，重复构建可直接复用 R2 对象。
            info = ZipInfo(path)
            info.compress_type = ZIP_DEFLATED
            with (bundle / path).open("rb") as source, zipped.open(info, "w") as dest:
                files[path] = describe(source, dest)
    with archive.open("rb") as stream:
        entry = describe(stream)
    filename = f"{name}-{entry['sha256']}.zip"
    archive.rename(output / filename)
    return dict(entry, url=f"{base}/{filename}", files=files, content_sha256=content_hash(files))


def build_release(bundle, output, version, notes, base_url, translation_zip=None):
    base = base_url.rstrip("/")
    origin(base)
    if "?" in base or output.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("请使用无查询参数的基础地址和便携目录外的新输出目录")
    groups = {name: [] for name in LAYERS}
    collect(bundle, bundle, groups)
    for name in EXES:
        if name not in groups["app"]:
            raise ValueError(f"缺少便携版入口 {name}")
    if (bundle / "_internal/assets/icons").exists():
        check_icon_files(bundle / "_internal")
    output.mkdir(parents=True)
    layers = {name: pack(bundle, paths, output, name, base) for name, paths in groups.items()}
    data = dict(schema=1, version=version, notes=notes, layers=layers)
    if translation_zip:
        with translation_zip.open("rb") as stream:
            data["translation"] = dict(describe(stream), url=f"{base}/{quote(translation_zip.name)}")
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
    parse_manifest(raw, base + "/manifest.json")
    (output / "manifest.json").write_bytes(raw)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--translation-zip", type=Path)
    args = parser.parse_args()
    release = build_release(**vars(args))
    for layer, entry in release["layers"].items():
        print(f"{layer}  {len(entry['files'])} 个文件  {entry['size']:,} B  {entry['url']}")
    print(args.output / "manifest.json")
