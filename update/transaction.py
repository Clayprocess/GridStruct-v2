"""进程锁仅保护活的写入者。事务日志独立保留，跨进程恢复无需联网。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil

from .manifest import checked_path, describe, layer_for

RECEIPT = ".gridstruct-installed.json"
PENDING = ".gridstruct-update.pending"
COMPLETE = ".gridstruct-update.complete"


@contextmanager
def _lock(root):
    # Windows 最后一个句柄关闭时自动删锁；POSIX 直接锁目录，不留下可误删的锁文件。
    if os.name == "nt":
        path = root.with_name(f".{root.name}.update-lock")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY)
    else:
        import fcntl

        fd = os.open(root, os.O_RDONLY)
    try:
        if os.name != "nt":
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise FileExistsError("另一个入口正在更新") from error
        yield
    finally:
        os.close(fd)


def _info(path):
    with path.open("rb") as stream:
        return describe(stream)


def begin(stage, changes):
    """首次安装写入前，备齐所有旧文件，记录原先不存在的文件和目录。"""
    backup = stage.directory / "backup"
    backup.mkdir()
    files = {}
    missing = set()
    for name in changes:
        target = checked_path(stage.root, name)
        if target.exists():
            copy = backup / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, copy)
            files[name] = _info(copy)
        else:
            files[name] = None
            parent = target.parent
            while not parent.exists():
                missing.add(parent.relative_to(stage.root).as_posix())
                parent = parent.parent
    record = dict(directory=stage.directory.name, files=files, missing=sorted(missing))
    temp = stage.directory / "pending"
    with temp.open("xb") as stream:
        stream.write(json.dumps(record).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, stage.root / PENDING)


def _restore(root, directory, record):
    # 先验证完整路径集合；日志也不能授予对用户目录的写权限。
    parents = set()
    for name in record["files"]:
        if name != RECEIPT:
            layer_for(name)
        parents.update(p.as_posix() for p in Path(name).parents if p != Path("."))
    if not set(record["missing"]) <= parents:
        raise ValueError("回滚目录不属于更新文件")
    errors = []
    for name, original in reversed(record["files"].items()):
        try:
            target = checked_path(root, name)
            if original is None:
                target.unlink(missing_ok=True)
            elif not target.exists() or _info(target) != original:
                # 被中断的回滚可重复执行。已经恢复的文件不再消耗备份。
                copy = checked_path(directory, "backup/" + name)
                if _info(copy) != original:
                    raise ValueError(f"回滚备份损坏 {name}")
                os.replace(copy, target)
        except (OSError, ValueError) as error:
            errors.append(error)
    for name in reversed(record["missing"]):
        try:
            path = checked_path(root, name)
            if path.exists():
                path.rmdir()
        except (OSError, ValueError) as error:
            errors.append(error)
    if errors:
        raise OSError(f"回滚未完成，请保留备份 {directory / 'backup'}") from errors[0]


def finish(root):
    """日志改名是提交点。提交后即使清理备份时中断，也只继续清理。"""
    os.replace(root / PENDING, root / COMPLETE)


def recover_locked(root):
    pending = checked_path(root, PENDING)
    complete = checked_path(root, COMPLETE)
    if not pending.exists() and not complete.exists():
        return
    journal = pending if pending.exists() else complete
    record = json.loads(journal.read_bytes())
    name = record["directory"]
    if not re.fullmatch(r"\.gridstruct-update-[a-z0-9_]+", name):
        raise ValueError("更新日志中的暂存目录无效")
    directory = checked_path(root.parent.resolve(), name)
    if directory.exists() and directory.samefile(root):
        raise ValueError("禁止将安装目录作为暂存目录")
    if journal == pending:
        _restore(root, directory, record)
        finish(root)
    if directory.exists():
        shutil.rmtree(directory)
    complete.unlink()


@contextmanager
def locked_install(root):
    if not root.is_dir() or any(part.casefold() == "user-data" for part in root.resolve().parts):
        raise ValueError("安装目录无效，禁止更新用户数据目录")
    checked_path(root, RECEIPT)
    with _lock(root):
        recover_locked(root)
        yield


def recover_update(root):
    """可在启动时单独调用。检查、暂存和应用前也会自动恢复。"""
    with locked_install(Path(root).absolute()):
        return
