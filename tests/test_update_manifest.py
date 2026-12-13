"""真实 onedir 布局、发布 CLI 和安装目录断言，全程不连接实际分发站。"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://updates.example.org/releases"
APP = "GridStruct-V2.exe"
DOCUMENT = "GridStruct-V2 识别文档.exe"
QML = "_internal/qml/Settings.qml"
MODELS = [
    f"_internal/assets/models/{name}.onnx"
    for name in ("PP-OCRv6_rec_small", "PP-OCRv6_det_small", "slanet-plus")
]
DLL = "_internal/PySide6/Qt6Core.dll"
USER = "user-data/translation/pack/model.gguf"


def write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "便携版"
    for name in (APP, DOCUMENT, QML, *MODELS, DLL, USER, "user-data/settings.ini"):
        write(root, name, name.encode())
    return root


def build(bundle, output):
    subprocess.run(
        [sys.executable, ROOT / "tools/build_release_manifest.py", bundle,
         "--output", output, "--version", "2.1.0", "--notes", "修订识别",
         "--base-url", BASE],
        check=True,
    )
    return json.loads((output / "manifest.json").read_bytes())


def test_release_cli(bundle, tmp_path):
    output = tmp_path / "release"
    data = build(bundle, output)
    assert (data["version"], data["notes"]) == ("2.1.0", "修订识别")
    expected = {"app": {APP, DOCUMENT, QML}, "models": set(MODELS), "runtime": {DLL}}
    assert data["layers"].keys() == expected.keys()
    for name, paths in expected.items():
        layer = data["layers"][name]
        archive = output / layer["url"].removeprefix(BASE + "/")
        assert archive.stat().st_size == layer["size"]
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == layer["sha256"]
        with ZipFile(archive) as zipped:
            assert set(zipped.namelist()) == layer["files"].keys() == paths
            for path in paths:
                content = (bundle / path).read_bytes()
                assert zipped.read(path) == content
                assert layer["files"][path] == {
                    "size": len(content), "sha256": hashlib.sha256(content).hexdigest()
                }

@pytest.fixture
def site(bundle, tmp_path, monkeypatch):
    from io import BytesIO
    from urllib.request import OpenerDirector
    from tools.build_release_manifest import build_release

    output = tmp_path / "site"
    data = build_release(bundle, output, "2.0", "更新", BASE)
    requests = []

    def fetch(self, url, **kwargs):
        requests.append(url)
        body = (output / url.removeprefix(BASE + "/")).read_bytes()
        response = BytesIO(body)
        response.status = 200
        return response

    monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", BASE + "/manifest.json")
    monkeypatch.setattr(OpenerDirector, "open", fetch)
    return output, data, requests


@pytest.mark.parametrize("modified, expected", [
    ([], []), ([APP], ["app"]), ([MODELS[1]], ["models"]), ([DLL], ["runtime"]),
    ([APP, MODELS[0], DLL], ["app", "models", "runtime"]),
])
def test_delta(bundle, site, modified, expected):
    from update import stage_update

    output, data, requests = site
    for path in modified:
        write(bundle, path, b"old")
    stage = stage_update(bundle)
    assert requests == [BASE + "/manifest.json"] + [data["layers"][n]["url"] for n in expected]
    if not expected:
        assert stage is None
        return
    assert list(stage.layers) == expected
    for path in modified:
        assert (bundle / path).read_bytes() == b"old"
        assert (stage.directory / "files" / path).read_bytes() == path.encode()
    stage.discard()
    assert not stage.directory.exists()

def snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


@pytest.mark.parametrize("fault", ["bad_zip", "short", "oversize", "bad_file", "traversal", "link", "extra"])
def test_reject_before_install(bundle, site, fault):
    import stat
    from zipfile import ZipInfo
    from update import content_hash, stage_update

    output, data, requests = site
    for name in (APP, DLL):
        write(bundle, name, b"old")
    before = snapshot(bundle)
    layer = data["layers"]["runtime"]
    archive = output / layer["url"].split("/")[-1]
    if fault == "bad_zip":
        layer["sha256"] = "0" * 64
    elif fault in ("short", "oversize"):
        layer["size"] += 1 if fault == "short" else -1
    else:
        with ZipFile(archive, "w") as zipped:
            info = ZipInfo("../escape" if fault == "traversal" else DLL)
            if fault == "link":
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zipped.writestr(info, bytes(len(DLL)) if fault == "bad_file" else DLL.encode())
            if fault == "extra":
                zipped.writestr(USER, b"bad")
        layer["size"] = archive.stat().st_size
        layer["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    layer["content_sha256"] = content_hash(layer["files"])
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_update(bundle)
    assert snapshot(bundle) == before
    assert not (bundle.parent / "escape").exists()
    assert not list(bundle.parent.glob(".gridstruct-update-*"))


@pytest.mark.parametrize("path", [
    "../user-data/settings.ini", "/root", "C:/x", r"_internal\..\escape", "UsEr-DaTa/xxx",
    "_internal/../user-data/file", "_internal/user-data./x", "_internal/USER-D~1/x",
    "_internal/test:ads", "_internal/CON.txt", "_internal/translation/foo",
    "_internal/weights.gguf", "_internal/llama-server.exe",
])
def test_manifest_rejects_paths_before_download(bundle, site, path):
    from update import content_hash, stage_update

    output, data, requests = site
    layer = data["layers"]["runtime"]
    layer["files"][path] = layer["files"].pop(DLL)
    layer["content_sha256"] = content_hash(layer["files"])
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_update(bundle)
    assert requests == [BASE + "/manifest.json"]


def test_install_and_repeat(bundle, site):
    from update import apply_staged_update, stage_update

    users = snapshot(bundle / "user-data")
    write(bundle, APP, b"old")
    (bundle / QML).unlink()
    stamp = (bundle / DLL).stat().st_mtime_ns
    stage = stage_update(bundle)
    apply_staged_update(stage)
    assert not stage.directory.exists()
    assert (bundle / APP).read_bytes() == APP.encode()
    assert (bundle / QML).read_bytes() == QML.encode()
    assert (bundle / DLL).stat().st_mtime_ns == stamp
    assert snapshot(bundle / "user-data") == users
    assert stage_update(bundle) is None

@pytest.mark.parametrize("failure", [DLL, ".gridstruct-installed.json"])
def test_rollback(bundle, site, monkeypatch, failure):
    import os
    from update import apply_staged_update, stage_update

    write(bundle, APP, b"old")
    write(bundle, DLL, b"locked")
    (bundle / QML).unlink()
    (bundle / QML).parent.rmdir()
    before = snapshot(bundle)
    stage = stage_update(bundle)
    replace = os.replace

    def locked(source, dest):
        if Path(dest) == bundle / failure:
            assert (bundle / APP).read_bytes() == APP.encode()
            assert (bundle / QML).exists()
            raise PermissionError("文件被占用")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(PermissionError, match="占用"):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
    assert not stage.directory.exists()


def test_recheck_on_handoff(bundle, site):
    from update import apply_staged_update, stage_update

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_update(bundle)
    write(stage.directory / "files", APP, b"changed")
    with pytest.raises(ValueError):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
    assert not stage.directory.exists()

def test_restart_handoff(bundle, site, tmp_path):
    """独立进程只在父进程退出后替换。用不能执行的 EXE 验证启动失败也会回滚。"""
    from update import stage_update

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_update(bundle)
    parent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        worker = subprocess.Popen(
            [sys.executable, "-m", "update.restart", str(parent.pid), stage.root, stage.directory,
             stage.url, stage.digest, *stage.layers], cwd=ROOT,
            stderr=subprocess.PIPE,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            worker.wait(timeout=0.4)
        assert snapshot(bundle) == before
    finally:
        parent.communicate(timeout=10)
    _, error = worker.communicate(timeout=10)
    assert worker.returncode != 0 and (b"OSError" in error or b"PermissionError" in error)
    assert not stage.directory.exists()
    assert snapshot(bundle) == before

@pytest.mark.parametrize("tampered", [False, True])
def test_translation_explicit_download(bundle, tmp_path, monkeypatch, tampered):
    from tools.build_release_manifest import build_release
    from tools.check_translation_download import Download
    from translation import TranslationError

    fixture = Download()
    try:
        fixture.setUp()
        source = tmp_path / "offline.zip"
        source.write_bytes(fixture.body)
        data = build_release(bundle, tmp_path / "site", "2.0", "更新", BASE, source)
        monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", BASE + "/manifest.json")
        if tampered:
            data["translation"]["sha256"] = "0" * 64
        fixture.reply(body=json.dumps(data).encode())
        assert not fixture.server.requests
        if tampered:
            with pytest.raises(TranslationError):
                fixture.download()
            fixture.clean()
        else:
            fixture.reply()
            fixture.installed()
        expected = ["/releases/manifest.json"]
        if not tampered:
            expected.append("/releases/offline.zip")
        assert [path for path, headers in fixture.server.requests] == expected
        assert all(headers["Host"] == "updates.example.org" for path, headers in fixture.server.requests)
    finally:
        fixture.doCleanups()

def test_unchanged_payload_reuses_objects(bundle, tmp_path):
    import os
    from tools.build_release_manifest import build_release

    old = build_release(bundle, tmp_path / "first", "2.0", "更新", BASE)
    os.utime(bundle / DLL, (1000000000, 1000000000))
    os.utime(bundle / MODELS[2], (1000000000, 1000000000))
    write(bundle, APP, b"new")
    new = build_release(bundle, tmp_path / "second", "2.1", "更新", BASE)
    assert old["layers"]["app"]["url"] != new["layers"]["app"]["url"]
    for layer in ("models", "runtime"):
        assert old["layers"][layer] == new["layers"][layer]


def test_only_remove_obsolete_managed_files(bundle, site):
    import shutil
    from update import apply_staged_update, stage_update
    from tools.build_release_manifest import build_release

    output, data, requests = site
    local = bundle.parent / "installed"
    local.mkdir()
    apply_staged_update(stage_update(local))
    (bundle / QML).unlink()
    write(local, "_internal/qml/mine.txt", b"local")
    shutil.rmtree(output)
    build_release(bundle, output, "2.2", "下架旧页面", BASE)
    stage = stage_update(local)
    assert stage.layers == ("app",)
    apply_staged_update(stage)
    assert not (local / QML).exists()
    assert (local / "_internal/qml/mine.txt").read_bytes() == b"local"
    assert stage_update(local) is None


@pytest.mark.parametrize("url", ["http://updates.example.org/manifest.json", "file:///a", ""])
def test_reject_insecure_source(bundle, site, monkeypatch, url):
    from update import stage_update

    monkeypatch.setenv("GRIDSTRUCT_UPDATE_URL", url)
    with pytest.raises(ValueError):
        stage_update(bundle)
    assert site[2] == []


def test_reject_cross_origin(bundle, site):
    from update import stage_update

    output, data, requests = site
    data["layers"]["app"]["url"] = "https://elsewhere.example.org/app.zip"
    (output / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        stage_update(bundle)
    assert requests == [BASE + "/manifest.json"]


def test_reject_install_link(bundle, site):
    import os
    from update import apply_staged_update, stage_update

    (bundle / QML).unlink()
    folder = (bundle / QML).parent
    folder.rmdir()
    stage = stage_update(bundle)
    users = snapshot(bundle / "user-data")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", folder, bundle / "user-data"], check=True)
    else:
        folder.symlink_to(bundle / "user-data", target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        apply_staged_update(stage)
    assert snapshot(bundle / "user-data") == users
    assert not stage.directory.exists()


def test_rollback_io_failure_keeps_backup(bundle, site, monkeypatch):
    import os
    from update import apply_staged_update, stage_update

    write(bundle, APP, b"old")
    write(bundle, DLL, b"old")
    stage = stage_update(bundle)
    replace = os.replace

    def blocked(src, dest):
        if dest == bundle / DLL or (dest == bundle / APP and "backup" in Path(src).parts):
            raise PermissionError("占用")
        replace(src, dest)

    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(OSError, match="回滚未完成"):
        apply_staged_update(stage)
    assert (stage.directory / "backup" / APP).read_bytes() == b"old"
    assert (bundle / USER).read_bytes() == USER.encode()

def test_parallel_apply_does_not_mix_installations(bundle, site, monkeypatch):
    import os
    from update import apply_staged_update, stage_update

    write(bundle, APP, b"old")
    first = stage_update(bundle)
    second = stage_update(bundle)
    replace = os.replace
    attempts = []

    def overlap(src, dest):
        if not attempts:
            attempts.append(dest)
            with pytest.raises(FileExistsError):
                apply_staged_update(second)
        replace(src, dest)

    monkeypatch.setattr(os, "replace", overlap)
    apply_staged_update(first)
    assert (bundle / APP).read_bytes() == APP.encode()
    second.discard()

def test_reject_data_directory_as_install_root(bundle, site):
    from update import stage_update

    with pytest.raises(ValueError):
        stage_update(bundle / "user-data" / "translation")
    assert not site[2]


def test_reject_content_changed_after_backup_started(bundle, site, monkeypatch):
    import shutil
    from update import apply_staged_update, stage_update

    write(bundle, APP, b"old")
    before = snapshot(bundle)
    stage = stage_update(bundle)
    copy = shutil.copy2

    def change(src, dest):
        copy(src, dest)
        write(stage.directory / "files", APP, b"tampered")

    monkeypatch.setattr(shutil, "copy2", change)
    with pytest.raises(ValueError):
        apply_staged_update(stage)
    assert snapshot(bundle) == before
