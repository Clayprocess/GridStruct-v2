"""离线回环更新验收。使用项目真实模型、图标和 QML，可传入 Windows 实包更新器和用于记录启动的测试入口。"""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_portable import EXECUTABLES, MODELS
from tools.build_release_manifest import build_release
from update import UPDATER, apply_staged_update, check_update, handoff, stage_update

BASE = "https://updates.example.org"
URL = BASE + "/manifest.json"


def check(root, requests):
    source = root / "build"
    internal = source / "_internal"
    shutil.copytree(ROOT / "assets", internal / "assets")
    for file in (ROOT / "qml").rglob("*.qml"):
        dest = internal / file.relative_to(ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)
    for exe in EXECUTABLES:
        (source / exe).write_bytes(b"new")
    (internal / "python312.dll").write_bytes(b"runtime")
    (internal / "onnxruntime.dll").write_bytes(b"runtime")
    local = root / "installed"
    shutil.copytree(source, local)
    user = local / "user-data"
    (user / "translation").mkdir(parents=True)
    settings = user / "settings.ini"
    model = user / "translation/model.gguf"
    settings.write_bytes(b"preferences")
    model.write_bytes(b"user")
    stamps = [file.stat().st_mtime_ns for file in (settings, model)]
    output = root / "site"
    layers = build_release(source, output, "2.1.0", "更正识别", BASE)["layers"]
    assert set(Path(name).name for name in layers["models"]["files"]) == set(MODELS)
    assert check_update(local, URL, current_version="2.0") is None and requests == ["/manifest.json"]
    print("PASS 同版只取清单，三份真实模型共", layers["models"]["size"], "字节（压缩后）")

    requests.clear()
    for exe in EXECUTABLES:
        (local / exe).write_bytes(b"old")
    stage = stage_update(check_update(local, URL, current_version="2.0"))
    assert requests == ["/manifest.json", "/manifest.json", layers["app"]["url"].removeprefix(BASE)]
    replace = os.replace
    first, second, *_ = [path for path in layers["app"]["files"] if path in EXECUTABLES]

    def locked(src, dest):
        if dest == local / second:
            assert (local / first).read_bytes() == b"new"
            raise PermissionError("模拟第二个入口占用")
        replace(src, dest)

    with patch("os.replace", locked):
        try:
            apply_staged_update(stage)
        except PermissionError as error:
            assert "模拟第二个入口占用" in str(error)
        else:
            raise AssertionError("未触发模拟文件占用")
    assert all((local / exe).read_bytes() == b"old" for exe in EXECUTABLES)
    assert not stage.directory.exists()
    print("PASS 只下载 app，第二个入口占用时恢复第一个入口")

    apply_staged_update(stage_update(check_update(local, URL, current_version="2.0")))
    assert check_update(local, URL, current_version="2.0") is None
    assert all((local / exe).read_bytes() == b"new" for exe in EXECUTABLES)
    assert settings.read_bytes() == b"preferences" and model.read_bytes() == b"user"
    assert stamps == [file.stat().st_mtime_ns for file in (settings, model)]
    assert not list(root.glob(".gridstruct-update-*"))
    print("PASS 解除占用后安装，再检查无差异，用户配置和扩展内容、修改时间均未变化")


def check_packaged(root, updater, probe):
    source, local = root / "build", root / "installed"
    app = EXECUTABLES[0]
    dll = "_internal/python312.dll"
    shutil.copyfile(updater, source / UPDATER)
    shutil.copyfile(probe, source / app)
    (source / dll).write_bytes(b"updated")
    shutil.rmtree(root / "site")
    build_release(source, root / "site", "2.2", "", BASE)

    # 保留替换完毕、尚未提交时的现场。此时安装目录里的恢复工具也必须回滚自身。
    stage = stage_update(check_update(local, URL, current_version="2.1"))
    with (patch("update.apply.finish", side_effect=InterruptedError),
          patch("update.apply.recover_locked", side_effect=InterruptedError)):
        try:
            apply_staged_update(stage)
        except InterruptedError:
            assert (local / ".gridstruct-update.pending").exists()
    subprocess.run([local / UPDATER, "--recover", "."], cwd=local, check=True, timeout=60)
    wait_clean(root, stage)
    assert (local / app).read_bytes() == (local / UPDATER).read_bytes() == b"new"
    assert (local / dll).read_bytes() == b"runtime"
    print("PASS 实包 --recover 离线恢复主入口、更新器自身和运行库")

    shutil.copyfile(updater, local / UPDATER)
    original = (local / UPDATER).stat()
    stage = stage_update(check_update(local, URL, current_version="2.1"))
    parent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        with patch("os.getpid", return_value=parent.pid):
            worker = handoff(stage, helper=local / UPDATER)
        time.sleep(1)
        assert worker.poll() is None and (local / app).read_bytes() == b"new"
    finally:
        parent.communicate(timeout=10)
    assert worker.wait(timeout=60) == 0
    wait_clean(root, stage, local / "started")
    assert not os.path.samestat(original, (local / UPDATER).stat())
    assert check_update(local, URL, current_version="2.2") is None
    print("PASS 独立单文件等待父进程退出、替换自身与运行库、启动新版入口并清理副本")


def wait_clean(root, stage, marker=None):
    deadline = time.monotonic() + 60
    while (stage.directory.exists() or any(root.glob(".gridstruct-runner-*"))
           or marker is not None and not marker.exists()):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"更新、启动或清理未完成：{list(root.iterdir())}")
        time.sleep(0.1)


def main():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        requests = []

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args):
                super().__init__(*args, directory=root / "site")

            def log_message(self, *args):
                requests.append(self.path)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            Thread(target=server.serve_forever, daemon=True).start()

            def connect(connection):
                assert connection.host == "updates.example.org"
                connection.sock = socket.create_connection(server.server_address, timeout=10)

            try:
                with (patch("urllib.request.getproxies", return_value={}),
                      patch("http.client.HTTPSConnection.connect", connect)):
                    check(root, requests)
                    if sys.argv[1:]:
                        check_packaged(root, *sys.argv[1:])
            finally:
                server.shutdown()


if __name__ == "__main__":
    main()
