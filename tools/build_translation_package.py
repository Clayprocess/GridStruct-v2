"""将已下载的固定候选资产组为独立离线包；只读本地文件，无联网或发布动作。"""

import argparse
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translation.package import CANDIDATE, _verify, install_package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--model-license", type=Path, required=True)
    parser.add_argument("--runtime-license", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cancel = Event()
    files = [("model.gguf", args.model, CANDIDATE.model_sha256),
             ("runtime.zip", args.runtime, CANDIDATE.runtime_sha256),
             ("LICENSE-MODEL.txt", args.model_license, CANDIDATE.model_license_sha256),
             ("LICENSE-RUNTIME.txt", args.runtime_license, CANDIDATE.runtime_license_sha256)]
    for _name, source, digest in files:
        _verify(source, digest, cancel)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件与最终输出同卷；失败不留一个看似可用的半包，也不覆盖既有包。
    with tempfile.TemporaryDirectory(prefix="translation-pack-", dir=args.output.parent) as temporary:
        built = Path(temporary) / "package.zip"
        with zipfile.ZipFile(built, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("package.json", json.dumps({"schema": 1, "package_id": CANDIDATE.package_id}))
            for name, source, _digest in files:
                archive.write(source, name)
        install_package(built, Path(temporary) / "verify", CANDIDATE, cancel)
        # hard link 的原子创建不会在并发写入时覆盖已有输出。
        args.output.hardlink_to(built)
    print(f"已生成候选离线包（不代表质量验收通过）：{args.output}")


if __name__ == "__main__":
    main()
