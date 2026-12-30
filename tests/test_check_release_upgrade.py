"""只替换 GitHub API，清单生成、回环分块下载和校验走真实实现。"""

from hashlib import sha256
from io import BytesIO
import json
import os
from random import Random
from shutil import copytree

import pytest

from tests.test_update_manifest import DLL, MODELS, write
from tools import check_release_upgrade as smoke
from update import EXES, LAYERS, check_update, parse_manifest, stage_update
from update.client import CHUNK_SIZE


def release(tag, *, draft=False, prerelease=False):
    return dict(tag_name=tag, draft=draft, prerelease=prerelease)


@pytest.mark.parametrize(("version", "expected"), [("0.5.2", "v0.5.1"), ("0.5.3", "v0.5.2")])
def test_latest_lower_stable_across_pages(monkeypatch, version, expected):
    first = [release("v0.5.0"), release("v0.5.3"), release("v0.5.2", draft=True),
             release("v0.5.1", prerelease=True), release("v0.5.2-rc1")]
    first.extend(release(f"v0.4.{i}") for i in range(95))
    pages = [first, [release("v0.5.2"), release("v0.5.1")]]
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/project")

    def fetch(request, timeout):
        page = 3 - len(pages)
        assert request.full_url == f"https://api.github.com/repos/example/project/releases?per_page=100&page={page}"
        assert request.get_header("Authorization") == "Bearer test"
        assert "Authorization" not in request.headers
        return BytesIO(json.dumps(pages.pop(0)).encode())

    monkeypatch.setattr(smoke, "urlopen", fetch)
    selected = smoke.previous_release(version, "test")
    assert selected == release(expected)
    assert not pages


@pytest.mark.parametrize(("version", "expected"), [
    ("0.5.4-rc.2", "v0.5.4-rc.1"),
    ("0.5.4", "v0.5.4-rc.2"),
])
def test_latest_lower_release_includes_prerelease_chain(monkeypatch, version, expected):
    entries = [release("v0.5.3"), release("v0.5.4-rc.1", prerelease=True), release("v0.5.4-rc.2", prerelease=True)]
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/project")
    monkeypatch.setattr(smoke, "github", lambda *args: BytesIO(json.dumps(entries).encode()))
    assert smoke.previous_release(version, "test")["tag_name"] == expected


def test_no_lower_stable(monkeypatch):
    entries = [release("v0.5.2"), release("v0.5.3"), release("v0.5.1", draft=True),
               release("v0.5.0", prerelease=True), release("v0.4.9-beta")]
    monkeypatch.setattr(smoke, "github", lambda *args: BytesIO(json.dumps(entries).encode()))
    with pytest.raises(RuntimeError, match="严格低于"):
        smoke.previous_release("0.5.2", "test")


@pytest.mark.parametrize("valid", [True, False])
def test_download_checks_digest_and_removes_token(tmp_path, monkeypatch, valid):
    content = b"previous ZIP"
    digest = sha256(content if valid else b"other").hexdigest()
    asset = dict(name="GridStruct-V2-v0.5.1-portable.zip", digest=f"sha256:{digest}", id=42)
    monkeypatch.setenv("GH_TOKEN", "test")
    monkeypatch.setattr(smoke, "previous_release", lambda *args: dict(tag_name="v0.5.1", assets=[asset]))

    def download(path, token, accept):
        assert (path, token, accept) == ("/assets/42", "test", "application/octet-stream")
        return BytesIO(content)

    monkeypatch.setattr(smoke, "github", download)
    archive = tmp_path / "previous.zip"
    if valid:
        assert smoke.download_previous("0.5.2", archive) == "0.5.1"
        assert archive.read_bytes() == content
    else:
        with pytest.raises(RuntimeError, match="SHA-256"):
            smoke.download_previous("0.5.2", archive)
    assert "GH_TOKEN" not in os.environ


def test_build_new_site_and_stage_ranges(tmp_path):
    candidate = tmp_path / "candidate"
    for path in (*EXES, DLL, *MODELS):
        write(candidate, path, path.encode())
    installed = copytree(candidate, tmp_path / "installed")
    # 不易压缩的合成数据，确保实际 ZIP 跨过默认 4 MiB 分块边界触发多分块 Range 下载。
    payload = Random(0).randbytes(CHUNK_SIZE + 512 * 1024)
    write(candidate, EXES[0], payload)
    with smoke.local_site(candidate, "0.5.2", tmp_path):
        raw = (tmp_path / "site/manifest.json").read_bytes()
        assert set(parse_manifest(raw, smoke.URL)["layers"]) == set(LAYERS)
        plan = check_update(installed, smoke.URL, current_version="0.5.1")
        assert plan.layers == ("app",)
        chunks = []

        def progress(step, size):
            if step == "downloading" and size:
                chunks.append(size)

        stage = stage_update(plan, progress=progress)
        assert len(chunks) >= 2 and sum(chunks) == plan.size
        assert (stage.directory / "files" / EXES[0]).read_bytes() == payload
        stage.discard()


@pytest.mark.parametrize(("previous", "version"), [
    ("0.5.3", "0.5.4-rc.1"),
    ("0.5.4-rc.1", "0.5.4-rc.2"),
    ("0.5.4-rc.1", "0.5.4"),
])
def test_prerelease_upgrade_paths_build_and_plan(tmp_path, previous, version):
    candidate = tmp_path / "candidate"
    for path in (*EXES, DLL, *MODELS):
        write(candidate, path, path.encode())
    installed = copytree(candidate, tmp_path / "installed")
    write(candidate, EXES[0], version.encode())
    with smoke.local_site(candidate, version, tmp_path):
        plan = check_update(installed, smoke.URL, current_version=previous)
        assert plan and plan.version == version and plan.layers == ("app",)
        assert smoke.version_key(previous) < smoke.version_key(version)
        stage_update(plan).discard()
