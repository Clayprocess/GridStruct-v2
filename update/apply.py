"""同卷逐文件原子替换。所有备份就绪才写入，最后提交本机文件收据。"""

import hashlib
import json
import os
import subprocess
import sys

from .client import StagedUpdate, inspect_install, verify
from .transaction import RECEIPT, begin, finish, locked_install, recover_locked
from .manifest import EXES, checked_path, parse_manifest


def handoff(stage: StagedUpdate, *, helper=None):
    """启动独立应用器，返回后主程序可正常退出。便携版传入独立打包的辅助 EXE。"""
    if helper is not None:
        command = [helper]
    elif getattr(sys, "frozen", False):
        raise ValueError("便携版更新需要独立应用器")
    else:
        command = [sys.executable, "-m", "update.restart"]
    return subprocess.Popen(
        [*command, str(os.getpid()), stage.root, stage.directory, stage.url,
         stage.digest, stage.baseline, stage.current_version, *stage.layers],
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
            for path, entry in layer["files"].items():
                source = checked_path(stage.directory, "files/" + path)
                if not source.is_file() or source.stat().st_nlink != 1:
                    raise ValueError(f"暂存文件无效 {path}")
                with source.open("rb") as stream:
                    verify(stream, entry)
                changes[path] = source
    for path in removed:
        changes[path] = None
    receipt = stage.directory / RECEIPT
    with receipt.open("xb") as stream:
        stream.write(json.dumps({"version": data["version"], "files": inventory}).encode())
    changes[RECEIPT] = receipt
    return changes, data


def apply_staged_update(stage: StagedUpdate, *, restart=False):
    """持锁重验基线。普通异常当场恢复，强制退出则由下次持锁者按同一日志恢复。"""
    with locked_install(stage.root):
        try:
            changes, data = _prepare(stage)
            begin(stage, changes)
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
                stage.discard()
            raise
        recover_locked(stage.root)
