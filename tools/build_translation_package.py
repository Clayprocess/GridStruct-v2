"""仅用本地固定资产构建独立 ZIP，试安装成功后才生成输出文件。"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translation import ABI, PACKAGE_ID, PLATFORM, RUNTIME_FILES, SCHEMA, install_package

QUANTIZATION = "cd6e3cb93f4c2d90bcc474d1f2fd95ec2d52c2af"
BASE = "3e6f986e50bc409f31168973183bf653b236174d"
RUNTIME = "76500211950d5337bc5750df4dd98e8584ed1384"
SOURCES = {
    "model.gguf": (
        f"https://huggingface.co/mradermacher/Hy-MT3-1.8B-i1-GGUF/resolve/{QUANTIZATION}/Hy-MT3-1.8B.i1-Q3_K_M.gguf",
        "41d295931796d3f82a24268646f87911b9dc360ebc1dc06fa310f0453e3a5a66",
    ),
    "runtime.zip": (
        "https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-cpu-x64.zip",
        "b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d",
    ),
    "LICENSE-MODEL.txt": (
        f"https://huggingface.co/tencent/Hy-MT3-1.8B/resolve/{BASE}/LICENSE.txt",
        "974b62424d5627567283a4808181293e3ea53894cea7e75341d8e9f5f1b874cc",
    ),
    "LICENSE-RUNTIME.txt": (
        f"https://raw.githubusercontent.com/ggml-org/llama.cpp/{RUNTIME}/LICENSE",
        "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d",
    ),
}


def encode(data):
    return json.dumps(data, sort_keys=True, indent=2).encode("utf-8")


def info(name):
    # 固定条目顺序、时间、平台和存储方式，外层摘要不受构建机和 zlib 版本影响。
    item = ZipInfo(name)
    item.create_system = 3
    item.external_attr = 0o100600 << 16
    return item


def write_archive(inputs, output):
    assets = {}
    for name, (url, expected) in SOURCES.items():
        path = inputs / name
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"上游资产 SHA-256 不符：{name}")
        assets[name] = {"url": url, "bytes": path.stat().st_size, "sha256": expected}

    sources = encode({
        "package_id": PACKAGE_ID, "assets": assets, "quantization_revision": QUANTIZATION,
        "base_revision": BASE, "runtime_revision": RUNTIME,
    })
    files = {}
    with ZipFile(output, "x") as archive:
        for name in ("model.gguf", "LICENSE-MODEL.txt", "LICENSE-RUNTIME.txt"):
            with (inputs / name).open("rb") as src, archive.open(info(name), "w") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            files[name] = {key: assets[name][key] for key in ("bytes", "sha256")}

        def add(name, data):
            archive.writestr(info(name), data)
            files[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

        add("SOURCES.json", sources)
        with ZipFile(inputs / "runtime.zip") as runtime:
            for name in sorted(RUNTIME_FILES):
                add(name, runtime.read(name))
        manifest = encode({
            "schema": SCHEMA, "package_id": PACKAGE_ID, "platform": PLATFORM,
            "abi": ABI, "files": files,
        })
        archive.writestr(info("package.json"), manifest)


def build(inputs, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        built = Path(temporary) / "package.zip"
        write_archive(inputs, built)
        install_package(built, Path(temporary) / "verify")
        # 同卷硬链接以独占方式发布，已有输出不会被替换。
        output.hardlink_to(built)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path, help="需包含 " + "、".join(SOURCES))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.inputs, args.output)
    print(f"离线包试安装通过：{args.output}")


if __name__ == "__main__":
    main()
