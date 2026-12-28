"""在一次性 Windows runner 上用真实上一版更新器安装本次构建的便携包。"""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch
from urllib.request import Request, urlopen
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_portable import sha256
from tools.build_release_manifest import build_release
from update import EXES, UPDATER, check_update, describe, handoff, stage_update, version_key

BASE = "https://upgrade.invalid"
URL = BASE + "/manifest.json"
RELEASE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-(?:beta|rc)\.[0-9]+)?$")


def github(path, token, accept="application/vnd.github+json"):
    url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/releases{path}"
    request = Request(url, headers={"Accept": accept})
    # 资产下载会跳转到独立的签名地址，凭据只发给 API。
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    return urlopen(request, timeout=60)


def previous_release(version, token):
    target = version_key(version)
    best = None
    # GitHub 按发布时间而非版本号排序，补发的旧版也可能排在最前面。
    for page in count(1):
        with github(f"?per_page=100&page={page}", token) as response:
            releases = json.load(response)
        for release in releases:
            tag = release["tag_name"]
            if (release["draft"] or not RELEASE_TAG.fullmatch(tag)
                    or (release["prerelease"] and "-" not in tag)):
                continue
            key = version_key(tag[1:])
            if key < target and (best is None or key > best[0]):
                best = key, release
        if len(releases) < 100:
            break
    if best is None:
        raise RuntimeError(f"找不到严格低于 {version} 的可升级版本")
    return best[1]


def download_previous(version, archive):
    # handoff 及其启动的更新器、托盘均继承当前环境，不把令牌带进任何子进程。
    token = os.environ.pop("GH_TOKEN")
    release = previous_release(version, token)
    tag = release["tag_name"]
    assets = [a for a in release["assets"] if a["name"].endswith("-portable.zip")]
    if len(assets) != 1 or assets[0]["name"] != f"GridStruct-V2-{tag}-portable.zip":
        raise RuntimeError(f"{tag} 缺少唯一的便携 ZIP")
    asset = assets[0]
    with (github(f"/assets/{asset['id']}", token, "application/octet-stream") as source,
          archive.open("xb") as dest):
        digest = describe(source, dest)["sha256"]
    if asset.get("digest") != f"sha256:{digest}":
        raise RuntimeError(f"{asset['name']} 与 GitHub SHA-256 摘要不符")
    print(f"已校验 {asset['name']} SHA-256 {digest}", flush=True)
    return tag[1:]


class UpdateHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.server.files.get(self.path)
        if path is None:
            self.send_error(404)
            return
        size = path.stat().st_size
        if self.path == "/manifest.json":
            start, end = 0, size - 1
            self.send_response(200)
        else:
            # SimpleHTTPRequestHandler 忽略 Range，会让客户端退回整包下载。
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
            if not match:
                self.send_error(416)
                return
            start, end = map(int, match.groups())
            if not start <= end < size:
                self.send_error(416)
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        length = end - start + 1
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            self.wfile.write(stream.read(length))

    def log_message(self, *args):
        pass


@contextmanager
def local_site(candidate, version, work):
    # build_release 独占创建输出目录，不能直接传已有的临时目录。
    site = work / "site"
    build_release(candidate, site, version, "", BASE)
    with ThreadingHTTPServer(("127.0.0.1", 0), UpdateHandler) as server:
        server.files = {"/" + path.name: path for path in site.iterdir()}

        def connect(connection):
            # 保留客户端和冻结更新器的 HTTPS 地址校验，仅在连接边界接入回环站。
            if connection.host != "upgrade.invalid":
                raise RuntimeError(f"演练不允许访问外站：{connection.host}")
            connection.sock = socket.create_connection(server.server_address, timeout=10)

        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with (patch("urllib.request.getproxies", return_value={}),
                  patch("http.client.HTTPSConnection.connect", connect)):
                yield
        finally:
            server.shutdown()
            thread.join()


def check_restart(installed, runner, *, stop=False):
    # onefile 有同路径的引导进程和 Python 子进程；超时也只回收本次演练的进程树。
    command = r"""
        $ErrorActionPreference = 'Stop'
        function Find-Exact($image) {
            Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($image)) -ErrorAction SilentlyContinue |
                Where-Object { $_.Path -eq $image }
        }
        if ($env:STOP_SMOKE -eq 'True') {
            foreach ($image in $env:SMOKE_RUNNER, $env:SMOKE_MAIN) {
                foreach ($p in (Find-Exact $image)) {
                    if (!$p.HasExited) { $p.Kill($true); $p.WaitForExit() }
                }
            }
        } else {
            # 划词服务由托盘用同一 EXE 加 --multiprocessing-fork 启动，只有托盘本身不带参数。
            $processes = @(Find-Exact $env:SMOKE_MAIN)
            $main = @($processes | Where-Object { $_.CommandLine.Trim('"') -eq $env:SMOKE_MAIN })
            Write-Host "同路径进程数 $($processes.Count)，无参数托盘进程 PID $($main.Id)"
            if ($main.Count -ne 1 -or $main[0].WaitForExit(5000)) { exit 1 }
        }
        exit 0
    """
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command], timeout=30,
        env=dict(os.environ, SMOKE_MAIN=str(installed / EXES[0]),
                 SMOKE_RUNNER=str(runner), STOP_SMOKE=str(stop)),
    )
    if result.returncode:
        raise RuntimeError("演练进程回收失败" if stop else "新版入口未启动或过早退出")


def wait_clean(installed):
    deadline = time.monotonic() + 60
    while True:
        pending = [*installed.parent.glob(".gridstruct-runner-*"),
                   *installed.parent.glob(".gridstruct-update-*"), *installed.glob(".gridstruct-update.*")]
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"更新事务或更新器副本未清理：{pending}")
        time.sleep(0.2)


def install(stage):
    installed = stage.root
    original = sha256(installed / EXES[0])
    parent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        with patch("os.getpid", return_value=parent.pid):
            worker = handoff(stage, helper=installed / UPDATER)
        try:
            time.sleep(1)
            if worker.poll() is not None or sha256(installed / EXES[0]) != original:
                raise RuntimeError("旧版更新器未等待父进程退出")
            parent.communicate(timeout=10)
            if worker.wait(timeout=240) != 0:
                raise RuntimeError(f"旧版更新器执行失败：{worker.returncode}")
            wait_clean(installed)
            check_restart(installed, worker.args[0])
        finally:
            worker.kill()
            worker.wait(timeout=10)
            check_restart(installed, worker.args[0], stop=True)
    finally:
        parent.kill()
        parent.wait(timeout=10)


def upgrade(candidate, installed, previous, version, work):
    marker = installed / "user-data/release-gate.txt"
    marker.parent.mkdir(exist_ok=True)
    data = b"fictional user data"
    marker.write_bytes(data)
    before = marker.stat().st_mtime_ns
    with local_site(candidate, version, work):
        plan = check_update(installed, URL, current_version=previous)
        if not plan or plan.version != version or "app" not in plan.layers:
            raise RuntimeError(f"未生成 {previous} -> {version} 的应用更新计划：{plan}")
        print(f"升级 {previous} -> {version}：{plan.layers}，{plan.size:,} 字节", flush=True)
        install(stage_update(plan))
        for exe in EXES:
            if sha256(installed / exe) != sha256(candidate / exe):
                raise RuntimeError(f"升级后 {exe} 与候选版摘要不符")
        if check_update(installed, URL, current_version=version) is not None:
            raise RuntimeError("升级后仍有待更新文件")
        if marker.read_bytes() != data or marker.stat().st_mtime_ns != before:
            raise RuntimeError("升级触碰了 user-data 哨兵文件")
    print("PASS 旧版更新器替换、重启、回收、三入口摘要和用户数据校验通过")


def main():
    if (os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise SystemExit("只在一次性 Windows runner 执行")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        archive = work / "previous.zip"
        previous = download_previous(args.version, archive)
        with ZipFile(archive) as zipped:
            zipped.extractall(work / "old")
        with ZipFile(args.candidate) as zipped:
            zipped.extractall(work / "new")
        upgrade(work / "new/GridStruct-V2", work / "old/GridStruct-V2", previous, args.version, work)


if __name__ == "__main__":
    main()
