"""只供指定 PR 的随包离线翻译构建；不供正式发布，不在应用内下载。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from translation.package import CANDIDATE, _members, verify_install

TRIAL_BRANCH = "trial/windows-3212903"
REPOSITORY = "Clayprocess/GridStruct-v2"
MODEL_REVISION = "cd6e3cb93f4c2d90bcc474d1f2fd95ec2d52c2af"
BASE_REVISION = "3e6f986e50bc409f31168973183bf653b236174d"
RUNTIME_REVISION = "76500211950d5337bc5750df4dd98e8584ed1384"
ASSETS = {
    "model.gguf": (
        f"https://huggingface.co/mradermacher/Hy-MT3-1.8B-i1-GGUF/resolve/{MODEL_REVISION}/Hy-MT3-1.8B.i1-Q3_K_M.gguf",
        CANDIDATE.model_sha256, CANDIDATE.model_size),
    "runtime.zip": (
        "https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-cpu-x64.zip",
        CANDIDATE.runtime_sha256, CANDIDATE.runtime_size),
    "LICENSE-MODEL.txt": (
        f"https://huggingface.co/tencent/Hy-MT3-1.8B/resolve/{BASE_REVISION}/LICENSE.txt",
        CANDIDATE.model_license_sha256, 9673),
    "LICENSE-RUNTIME.txt": (
        f"https://raw.githubusercontent.com/ggml-org/llama.cpp/{RUNTIME_REVISION}/LICENSE",
        CANDIDATE.runtime_license_sha256, None),
}


def allowed_event(name, event, repository):
    pr = event.get("pull_request", {})
    head = pr.get("head", {})
    return (name == "pull_request" and repository == REPOSITORY
            and head.get("ref") == TRIAL_BRANCH
            and head.get("repo", {}).get("full_name") == REPOSITORY)


def require_trial_event():
    from translation.service import QUALITY_APPROVED, TRIAL_TRANSLATION_ENABLED
    path = os.environ.get("GITHUB_EVENT_PATH")
    event = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    if not allowed_event(os.environ.get("GITHUB_EVENT_NAME"), event, os.environ.get("GITHUB_REPOSITORY")):
        raise RuntimeError("仅同仓库指定 pull_request head 允许构建含模型试用包；拒绝 tag/release/dispatch/其他分支。")
    if QUALITY_APPROVED or not TRIAL_TRANSLATION_ENABLED:
        raise RuntimeError("试用构建必须只开启 TRIAL gate，不能改变正式质量结论。")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if head != event["pull_request"]["head"]["sha"]:
        raise RuntimeError("必须检出 PR head 精确 SHA，不能使用测试合并提交或其他工作树。")
    return head


def sha256(path):
    with path.open("rb") as stream:
        return stream_hash(stream)


def stream_hash(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def download_assets(directory):
    """构建机获取固定公开资产；失败不留下可被当成已验收文件的半件。"""
    directory.mkdir(parents=True, exist_ok=True)
    for name, (url, expected, size) in ASSETS.items():
        destination = directory / name
        if destination.exists():
            if sha256(destination) != expected or (size is not None and destination.stat().st_size != size):
                raise RuntimeError(f"已有资产不符合固定契约：{name}")
            continue
        part = directory / f"{name}.part"
        try:
            received = 0
            digest = hashlib.sha256()
            with urlopen(url, timeout=60) as response, part.open("xb") as output:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    received += len(chunk)
                    if received > (size if size is not None else 1024 * 1024):
                        raise RuntimeError(f"资产大小超过固定上限：{name}")
                    output.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != expected or (size is not None and received != size):
                raise RuntimeError(f"下载资产 SHA/大小不符：{name}")
            part.rename(destination)
        finally:
            part.unlink(missing_ok=True)


def prepare_directory(root):
    directory = root / CANDIDATE.package_id
    download_assets(directory)
    runtime = directory / "runtime"
    runtime.mkdir(exist_ok=False)
    with zipfile.ZipFile(directory / "runtime.zip") as archive:
        for item in _members(archive, 512 * 1024 * 1024):
            target = runtime / item.filename
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
    verify_install(directory, CANDIDATE, Event())
    sources = {
        "package_id": CANDIDATE.package_id,
        "quantization": "mradermacher / Hy-MT3-1.8B-i1-GGUF / i1-Q3_K_M",
        "quantization_revision": MODEL_REVISION, "base_revision": BASE_REVISION,
        "runtime_revision": RUNTIME_REVISION,
        "assets": {name: {"url": url, "sha256": digest, "bytes": (directory / name).stat().st_size}
                   for name, (url, digest, _size) in ASSETS.items()},
        "quality_approved": False,
    }
    (directory / "SOURCES.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")
    return directory


def bundle_hashes(bundle):
    directory = bundle / "translation" / CANDIDATE.package_id
    verify_install(directory, CANDIDATE, Event())
    return {p.relative_to(bundle).as_posix(): sha256(p) for p in sorted(directory.rglob("*")) if p.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-event", action="store_true")
    parser.add_argument("--prepare", type=Path)
    args = parser.parse_args()
    print(f"Verified trial PR head: {require_trial_event()}")
    if args.prepare:
        print(prepare_directory(args.prepare))


if __name__ == "__main__":
    main()
