"""同卷逐文件原子替换。所有备份就绪才写入，最后提交本机文件收据。"""

import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .client import StagedUpdate, inspect_install
from .transaction import RECEIPT, begin, finish, locked_install, recover_locked
from .manifest import EXES, UPDATER, checked_path, parse_manifest


def _remove_runner(runner, digest):
    if runner.is_file() and hashlib.sha256(runner.read_bytes()).hexdigest() == digest:
        runner.unlink()
    if not any(runner.parent.iterdir()):
        runner.parent.rmdir()


def _cleanup_runner(runner, pid, digest):
    # onefile 的引导进程比 Python 子进程更晚退出。只删除本次副本，路径不拼进命令。
    if os.name != "nt":
        _remove_runner(runner, digest)
        return
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.Popen(
            [powershell, "-NoProfile", "-NonInteractive", "-Command",
             f"Wait-Process -Id {pid} -ErrorAction SilentlyContinue; "
             "if ((Get-FileHash -Algorithm SHA256 -LiteralPath $env:GRIDSTRUCT_RUNNER).Hash -ne "
             "$env:GRIDSTRUCT_RUNNER_SHA256) { exit }; "
             "[IO.File]::Delete($env:GRIDSTRUCT_RUNNER); "
             "[IO.Directory]::Delete([IO.Path]::GetDirectoryName($env:GRIDSTRUCT_RUNNER))"],
            env=dict(os.environ, GRIDSTRUCT_RUNNER=str(runner), GRIDSTRUCT_RUNNER_SHA256=digest), cwd=powershell.parent,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        # 交接已生效，不能让设置窗口再次提交或清掉待安装的文件。
        logging.exception("无法安排清理更新程序副本")


def launch_helper(helper, args, *, directory_parent=None):
    # 事务目录在更新器退出前就要删除，运行副本需另放在安装目录旁。
    digest = hashlib.sha256(helper.read_bytes()).hexdigest()
    directory = Path(tempfile.mkdtemp(prefix=".gridstruct-runner-", dir=directory_parent or helper.parent.parent))
    runner = directory / helper.name
    try:
        shutil.copy(helper, runner)
        worker = subprocess.Popen(
            [runner, *args], cwd=directory,
            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
        )
    except OSError:
        _remove_runner(runner, digest)
        raise
    _cleanup_runner(runner, worker.pid, digest)
    return worker


def _helper_for_stage(stage, helper):
    # 新版清单可能包含旧版解析器不认识的预发布版本，优先使用已校验的新版更新器。
    if helper is None or "app" not in stage.layers:
        return helper
    manifest = checked_path(stage.directory, "manifest.json")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != stage.digest:
        raise ValueError("交接清单已变化")
    data = parse_manifest(raw, stage.url)
    staged = checked_path(stage.directory, "files/" + UPDATER)
    expected = data["layers"]["app"]["files"][UPDATER]["sha256"]
    if not staged.is_file() or hashlib.sha256(staged.read_bytes()).hexdigest() != expected:
        raise ValueError("暂存更新器校验失败")
    return staged


def handoff(stage: StagedUpdate, *, helper=None):
    """启动独立应用器，返回后主程序可正常退出。"""
    args = [str(os.getpid()), stage.root, stage.directory, stage.url,
            stage.digest, stage.baseline, stage.current_version, *stage.layers]
    if helper is not None:
        selected = _helper_for_stage(stage, helper)
        return launch_helper(selected, args, directory_parent=stage.root.parent)
    if getattr(sys, "frozen", False):
        raise ValueError("便携版更新需要独立应用器")
    return subprocess.Popen(
        [sys.executable, "-m", "update.restart", *args],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
    )


def _prepare(stage):
    raw = checked_path(stage.directory, "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != stage.digest:
        raise ValueError("交接清单已变化")
    data = parse_manifest(raw, stage.url)
    layers, baseline, removed = inspect_install(stage.root, data, stage.current_version)
    if baseline != stage.baseline or layers != stage.layers:
        raise ValueError("安装内容已变化，请重新检查更新")

    inventory = {}
    changes = {}
    for name, layer in data["layers"].items():
        inventory.update(layer["files"])
        if name in stage.layers:
            for path in layer["files"]:
                changes[path] = checked_path(stage.directory, "files/" + path)
    for path in removed:
        changes[path] = None
    receipt = stage.directory / RECEIPT
    raw = json.dumps({"version": data["version"], "files": inventory}).encode()
    with receipt.open("xb") as stream:
        stream.write(raw)
    inventory[RECEIPT] = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    changes[RECEIPT] = receipt
    return changes, data, inventory


def apply_staged_update(stage: StagedUpdate, *, restart=False):
    """持锁重验基线。普通异常当场恢复，强制退出则由下次持锁者按同一日志恢复。"""
    with locked_install(stage.root):
        try:
            changes, data, inventory = _prepare(stage)
            begin(stage, changes, inventory)
            for path, source in changes.items():
                target = checked_path(stage.root, path)
                if source is None:
                    target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(source, target)
            if inspect_install(stage.root, data, stage.current_version)[0]:
                raise ValueError("写入后校验失败")
            if restart:
                subprocess.Popen([stage.root / EXES[0]], cwd=stage.root,
                                 env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
            finish(stage.root)
        except BaseException:
            recover_locked(stage.root)
            if stage.directory.exists():
                stage.discard_locked()
            raise
        recover_locked(stage.root)
