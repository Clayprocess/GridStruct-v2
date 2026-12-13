"""同卷逐文件原子替换。所有备份就绪才写入，最后提交本机文件收据。"""

import hashlib
import json
import os
import shutil
import subprocess
import sys

from .client import RECEIPT, StagedUpdate, changed_layers, check_root, obsolete_files, verify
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
         stage.digest, *stage.layers],
        env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
    )


def _prepare(stage):
    raw = checked_path(stage.directory, "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != stage.digest:
        raise ValueError("交接清单已变化")
    data = parse_manifest(raw, stage.url)
    if changed_layers(stage.root, data) != stage.layers:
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
    for path in obsolete_files(stage.root, data):
        changes[path] = None
    receipt = stage.directory / RECEIPT
    with receipt.open("xb") as stream:
        stream.write(json.dumps(inventory).encode())
    changes[RECEIPT] = receipt
    return changes, data


def _backup(stage, changes):
    backup = stage.directory / "backup"
    backup.mkdir()
    saved = {}
    for path in changes:
        target = checked_path(stage.root, path)
        if target.exists():
            copy = backup / path
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, copy)
            saved[path] = copy
    return saved


def _rollback(stage, saved, applied, created):
    # 单个文件恢复遇阻也要继续恢复其余文件，保留备份供人工处理。
    errors = []
    for path in reversed(applied):
        try:
            target = checked_path(stage.root, path)
            if path in saved:
                os.replace(saved[path], target)
            else:
                target.unlink()
        except (OSError, ValueError) as error:
            errors.append(error)
    for directory in reversed(created):
        try:
            directory.rmdir()
        except OSError as error:
            errors.append(error)
    if errors:
        raise OSError(f"回滚未完成，请保留备份 {stage.directory / 'backup'}") from errors[0]


def apply_staged_update(stage: StagedUpdate, *, restart=False):
    """由独立进程在主程序退出后调用。失败时恢复旧文件，回滚本身受阻时保留现场。"""
    check_root(stage.root)
    applied = []
    created = []
    saved = {}
    # 两个入口可能同时交接；第二个进程不能备份到一半新、一半旧的文件。
    lock = stage.root.with_name(f".{stage.root.name}.update-lock")
    lock.mkdir()
    try:
        changes, data = _prepare(stage)
        saved = _backup(stage, changes)
        for path, source in changes.items():
            target = checked_path(stage.root, path)
            if source is None:
                target.unlink()
            else:
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    created.append(directory)
                os.replace(source, target)
            applied.append(path)
        if changed_layers(stage.root, data):
            raise ValueError("写入后校验失败")
        if restart:
            subprocess.Popen([stage.root / EXES[0]], cwd=stage.root,
                             env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
    except BaseException:
        _rollback(stage, saved, applied, created)
        stage.discard()
        raise
    finally:
        lock.rmdir()
    stage.discard()
