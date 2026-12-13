"""离线回环更新验收。使用项目真实模型、图标和 QML，EXE 和 DLL 为模拟文件。"""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_portable import EXECUTABLES, MODELS
from tools.build_release_manifest import build_release
from update import apply_staged_update, check_update, stage_update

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
    first, second = [path for path in layers["app"]["files"] if path in EXECUTABLES]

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
            finally:
                server.shutdown()


if __name__ == "__main__":
    main()
