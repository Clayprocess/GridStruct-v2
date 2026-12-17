"""用真实临时安装目录验证清单边界与提交点两侧的恢复。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hypothesis import example, given, strategies as st
import pytest

from update import apply, recover_update
from update.client import StagedUpdate, inspect_install
from update.manifest import content_hash, layer_for, parse_manifest, validate_path
from update.transaction import COMPLETE, PENDING, RECEIPT


URL = "https://updates.example.org/manifest.json"
APP = "GridStruct-V2.exe"
DOC = "GridStruct-V2 识别文档.exe"
UPDATER = "GridStruct-Updater.exe"
MODELS = [
    f"_internal/assets/models/{name}.onnx"
    for name in ("PP-OCRv6_rec_small", "PP-OCRv6_det_small", "slanet-plus")
]
DLL = "_internal/QtCore.dll"
OLD = "_internal/qml/old.qml"
NEW = "_internal/qml/new/views/Page.qml"
USER = "user-data/settings.ini"


def info(content):
    return {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}


def manifest(files):
    layers = {}
    for name, paths in (("app", [APP, DOC, UPDATER, NEW]), ("models", MODELS), ("runtime", [DLL])):
        entries = {path: info(files[path]) for path in paths}
        layers[name] = dict(
            info(b"zip"),
            url=f"https://updates.example.org/{name}.zip",
            files=entries,
            content_sha256=content_hash(entries),
        )
    return dict(schema=1, version="2", notes="", layers=layers)


def encode(data):
    return json.dumps(data).encode()


device = st.sampled_from(
    ["CON", "PRN", "AUX", "NUL"] + [p + n for p in ("COM", "LPT") for n in "0123456789¹²³"]
)
bad_segment = st.one_of(
    st.sampled_from(
        [
            "user-data",
            "translation",
            ".",
            "..",
            "x ",
            "x.",
            "a~1",
            "a\\b",
            "x:stream",
            "QtWebEngineCore",
            "icuuc.dll",
            "",
        ]
    ),
    st.integers(0, 31).map(lambda n: f"file{chr(n)}name"),
    st.builds(str.__add__, device, st.sampled_from(["", ".txt", " .log", ".a.b"])),
)
unsafe = st.one_of(
    bad_segment.map(lambda part: f"_internal/{part}/x.dll"),
    st.sampled_from(
        [
            "/root",
            "C:/folder",
            "//share/file",
            "../escape",
            "user-data/x",
            "_internal/test.gguf",
            "_internal/llama-app.exe",
            "_internal/llama.dll",
            "_internal/ggml-cpu.dll",
            "_internal/mtmd.dll",
        ]
    ),
)


@given(unsafe, st.booleans())
@example("_internal/../user-data/settings.ini", False)
@example("_internal/COM¹.txt", False)
@example("_internal/Translation/model.gguf", False)
@example("_internal/llama-server.exe", False)
def test_reject_unsafe_path(path, upper):
    if upper:
        path = path.upper()
    with pytest.raises(ValueError):
        validate_path(path)
    with pytest.raises(ValueError):
        layer_for(path)
    data = manifest(dict.fromkeys([APP, DOC, UPDATER, NEW, *MODELS, DLL], b"ok"))
    layer = data["layers"]["runtime"]
    layer["files"][path] = layer["files"].pop(DLL)
    layer["content_sha256"] = content_hash(layer["files"])
    with pytest.raises(ValueError):
        parse_manifest(encode(data), URL)


@given(
    st.text("abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=10),
    st.integers(0, 63),
    st.sampled_from(["app", "models", "runtime"]),
)
@example("engine", 0, "runtime")
def test_layer_and_manifest_integrity(stem, index, name):
    data = manifest(dict.fromkeys([APP, DOC, UPDATER, NEW, *MODELS, DLL], b"ok"))
    path = f"_internal/lib-{stem}.dll"
    runtime = data["layers"]["runtime"]
    runtime["files"][path] = info(b"lib")
    runtime["content_sha256"] = content_hash(runtime["files"])
    raw = encode(data)
    parsed = parse_manifest(raw, URL)
    seen = set()
    for kind, layer in parsed["layers"].items():
        for file in layer["files"]:
            assert layer_for(file) == kind
            assert file.casefold() not in seen
            seen.add(file.casefold())
    target = data["layers"][name]
    url = target["url"].encode()
    digest = target["content_sha256"].encode()
    altered = bytearray(digest)
    altered[index] = ord("1") if digest[index] == ord("0") else ord("0")
    for bad in (
        raw.replace(url, url.replace(b"https:", b"http:")),
        raw.replace(url, url.replace(b"updates.", b"other.")),
        b'{"schema": 1,' + raw[1:],
        raw.replace(digest, altered),
    ):
        with pytest.raises(ValueError):
            parse_manifest(bad, URL)

    for invalid in (path.upper().replace("_INTERNAL", "_internal"), "_internal/qml/other.qml"):
        runtime["files"][invalid] = info(b"lib")
        runtime["content_sha256"] = content_hash(runtime["files"])
        with pytest.raises(ValueError):
            parse_manifest(encode(data), URL)
        del runtime["files"][invalid]


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def snapshot(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def prepare(tmp, modified):
    root, stage = tmp / "app", tmp / ".gridstruct-update-test"
    previous = {path: path.encode() for path in (APP, DOC, UPDATER, OLD, *MODELS, DLL)}
    for name, content in previous.items():
        write(root / name, content)
    write(root / RECEIPT, encode({name: info(data) for name, data in previous.items()}))
    write(root / USER, b"custom settings")
    files = {**previous, NEW: b"added"}
    del files[OLD]
    for path in modified:
        files[path] = b"v2-" + files[path]
    data = manifest(files)
    raw = encode(data)
    write(stage / "manifest.json", raw)
    layers, baseline, removed = inspect_install(root, data, "1")
    assert removed == [OLD]
    for name in layers:
        for path in data["layers"][name]["files"]:
            write(stage / "files" / path, files[path])
    return StagedUpdate(
        root, stage, URL, hashlib.sha256(raw).hexdigest(), layers, baseline, "1"
    ), files


class Interrupted(RuntimeError):
    """强制退出时不会在当前进程执行异常清理。"""


@contextmanager
def interrupt_after(count, error):
    replace, unlink = os.replace, Path.unlink

    def step():
        nonlocal count
        count -= 1
        if count == 0:
            raise error

    def move(src, dest):
        replace(src, dest)
        step()

    def remove(path):
        unlink(path)
        step()

    with patch.object(os, "replace", move), patch.object(Path, "unlink", remove):
        yield


def check_conflict(stage, fault):
    root = stage.root
    backup = stage.directory / "backup" / APP
    if fault == "copy":
        root = shutil.copytree(root, root.parent / "copy")
    elif fault == "external":
        (root / DLL).write_bytes(b"v3")
    elif fault == "missing":
        backup.unlink()
    elif fault == "damaged":
        backup.write_bytes(b"broken")
    elif fault == "foreign":
        (root / NEW).with_name("user.txt").write_bytes(b"external")
    before = snapshot(root.parent)
    stamps = {p: p.stat().st_mtime_ns for p in root.parent.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        recover_update(root)
    assert snapshot(root.parent) == before
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in stamps.items())


faults = ["copy", "external", "missing", "damaged", "foreign"]


@given(
    st.sets(st.sampled_from([DOC, UPDATER, DLL, *MODELS])),
    st.integers(0, 11),
    st.integers(0, 11),
    st.sampled_from(["rollback", "committed", *faults]),
)
@example(set(), 0, 0, "rollback")
@example(set(), 1, 1, "rollback")
@example(set(), 2, 2, "rollback")
@example(set(), 3, 3, "rollback")
@example(set(), 4, 4, "rollback")
@example(set(), 5, 5, "rollback")
@example({DLL, MODELS[0]}, 6, 1, "rollback")
@example({DLL, MODELS[0]}, 7, 2, "rollback")
@example({DLL, MODELS[0]}, 8, 3, "rollback")
@example({DLL, MODELS[0]}, 9, 2, "rollback")
@example({DLL, MODELS[0]}, 0, 0, "committed")
@example(set(), 0, 0, "copy")
@example(set(), 0, 0, "external")
@example(set(), 0, 0, "missing")
@example(set(), 0, 0, "damaged")
@example(set(), 0, 0, "foreign")
def test_recovery_transitions(modified, stop, second, outcome):
    with TemporaryDirectory() as tmp:
        stage, files = prepare(Path(tmp).resolve(), modified | {APP})
        root = stage.root
        before = snapshot(root)
        stamp = (root / USER).stat().st_mtime_ns
        # 首次替换写入 pending，再写各层、删除下架文件、写收据，最后改名提交。
        changes = sum(p.is_file() for p in (stage.directory / "files").rglob("*")) + 2
        done = min(stop, changes) if outcome == "rollback" else changes
        committed = outcome == "committed"
        with (
            patch.object(apply, "recover_locked", side_effect=Interrupted),
            interrupt_after(1 + done + committed, Interrupted),
            pytest.raises(Interrupted),
        ):
            apply.apply_staged_update(stage)
        assert (root / (COMPLETE if committed else PENDING)).exists()
        assert (root / USER).read_bytes() == before[USER]
        assert (root / USER).stat().st_mtime_ns == stamp

        if outcome in faults:
            check_conflict(stage, outcome)
            assert (root / USER).stat().st_mtime_ns == stamp
            return
        if not committed and second and done:
            # 未改变内容的同层文件不需要回滚。由磁盘快照确定实际回滚步数。
            current = snapshot(root)
            changed = [
                p
                for p in before.keys() | current.keys()
                if p != PENDING and before.get(p) != current.get(p)
            ]
            # OSError 会被汇总后报告；强制中断则在当前文件处直接停止。
            error = Interrupted if second % 2 else OSError
            with interrupt_after(min(second, len(changed)), error), pytest.raises(error):
                recover_update(root)
            assert (root / PENDING).exists()

        for _ in range(2):
            recover_update(root)
            assert not stage.directory.exists()
            assert (root / USER).stat().st_mtime_ns == stamp
            if committed:
                actual = snapshot(root)
                receipt = json.loads(actual.pop(RECEIPT))
                assert receipt == dict(version="2", files={k: info(v) for k, v in files.items()})
                assert {k: v for k, v in actual.items() if v is not None} == {
                    **files,
                    USER: before[USER],
                }
            else:
                assert snapshot(root) == before
