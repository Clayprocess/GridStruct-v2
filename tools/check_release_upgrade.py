"""使用真实上一版便携目录、真实候选目录验证下载、独立更新和重启。

仅在一次性 Windows runner 执行。源代码客户端对本地合成站暂存实际三层包；
旧版冻结更新器执行真实替换与启动，新版托盘不需要人工交互。
"""

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_release_manifest import build_release
from update import EXES, UPDATER, check_update, handoff, stage_update

BASE = "https://updates.example.org"
URL = BASE + "/manifest.json"


def main_process(root, *, stop=False):
    # 只查找本次临时安装目录内的新版入口，不结束其他同名进程。
    env = dict(os.environ, GRIDSTRUCT_TEST_EXE=str(root / EXES[0]))
    command = (
        "$ErrorActionPreference='Stop'; "
        "$p = @(Get-Process -Name GridStruct-V2 -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Path -eq $env:GRIDSTRUCT_TEST_EXE }); "
        + ("$p | Stop-Process -Force -ErrorAction Stop" if stop else "if ($p.Count) { 'running' }")
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        env=env, check=True, capture_output=True, text=True, timeout=15,
    )
    return result.stdout.strip() == "running"


def upgrade(candidate, installed, old_version, new_version):
    # 人工文件独立于程序配置，即使新版正常读写 settings.ini 也要保留这个文件。
    marker = installed / "user-data/release-gate.txt"
    marker.parent.mkdir(exist_ok=True)
    marker.write_bytes(b"fictional user data")
    before = marker.stat().st_mtime_ns
    with TemporaryDirectory(dir=installed.parent) as temp:
        site = Path(temp)
        build_release(candidate, site, new_version, "", BASE)

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args):
                super().__init__(*args, directory=site)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            Thread(target=server.serve_forever, daemon=True).start()

            def connect(connection):
                assert connection.host == "updates.example.org"
                connection.sock = socket.create_connection(server.server_address, timeout=10)

            try:
                with (patch("urllib.request.getproxies", return_value={}),
                      patch("http.client.HTTPSConnection.connect", connect)):
                    plan = check_update(installed, URL, current_version=old_version)
                    assert plan and plan.version == new_version and "app" in plan.layers
                    stage = stage_update(plan)
                    print(f"Upgrade {old_version} -> {new_version}: {plan.layers}, {plan.size} bytes")
                    parent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                              stdin=subprocess.PIPE)
                    try:
                        with patch("os.getpid", return_value=parent.pid):
                            worker = handoff(stage, helper=installed / UPDATER)
                        time.sleep(1)
                        assert worker.poll() is None, "旧版更新器未等待父进程退出"
                    finally:
                        parent.communicate(timeout=10)
                    assert worker.wait(timeout=180) == 0, "旧版更新器执行失败"
                    deadline = time.monotonic() + 60
                    while stage.directory.exists() or any(installed.parent.glob(".gridstruct-runner-*")):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("事务或更新器副本未清理")
                        time.sleep(0.2)
                    assert check_update(installed, URL, current_version=new_version) is None
                    assert marker.read_bytes() == b"fictional user data"
                    assert marker.stat().st_mtime_ns == before
                    deadline = time.monotonic() + 30
                    while not main_process(installed):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("真实新版入口未重启")
                        time.sleep(1)
                    time.sleep(3)
                    assert main_process(installed), "真实新版入口启动后立即退出"
                    print("PASS 旧版更新器替换实际三层文件、重启真实入口并保留用户数据")
            finally:
                server.shutdown()
                main_process(installed, stop=True)


if __name__ == "__main__":
    if (os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise SystemExit("只在一次性 Windows runner 执行")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("installed", type=Path)
    parser.add_argument("old_version")
    parser.add_argument("new_version")
    args = parser.parse_args()
    upgrade(args.candidate.resolve(), args.installed.resolve(), args.old_version, args.new_version)
