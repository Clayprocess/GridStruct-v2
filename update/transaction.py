"""进程锁仅保护活的写入者。事务日志独立保留，跨进程恢复无需联网。"""

from contextlib import contextmanager
import hashlib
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
def install_lock(root):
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


def _info(path, limit=None):
    with path.open("rb") as stream:
        return describe(stream, limit=limit)


def _identity(directory):
    info = directory.stat()
    return [os.path.normcase(str(directory.resolve())), info.st_dev, info.st_ino]


def stage_identity(root, directory):
    return hashlib.sha256(json.dumps([_identity(root), _identity(directory)]).encode()).digest()


def _persist(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def begin(stage, changes, inventory):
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
    # 备份可能耗时较长，临近写入再核对暂存区，包括本次生成的收据。
    for name, source in changes.items():
        if source is not None:
            checked_path(stage.directory, source.relative_to(stage.directory).as_posix())
            expected = inventory[name]
            if (not source.is_file() or source.stat().st_nlink != 1
                    or _info(source, expected["size"]) != expected):
                raise ValueError(f"暂存文件无效 {name}")

    record = dict(root=_identity(stage.root), directory=stage.directory.name,
                  stage=_identity(stage.directory), backup=_identity(backup),
                  before=files, after=inventory, missing=sorted(missing))
    raw = json.dumps(record).encode()
    # 两侧绑定同一次事务，防止复制的安装目录或替换过的备份互相挪用。
    _persist(backup / ".transaction", hashlib.sha256(raw).digest())
    temp = stage.directory / "pending"
    _persist(temp, raw)
    os.replace(temp, stage.root / PENDING)


def _recovery_plan(root, directory, record):
    """只读检查全部受管路径，验证通过后才能执行第一项回滚。"""
    before, after = record["before"], record["after"]
    names = before.keys() | after.keys()
    parents = set()
    actions = {}
    for name in names:
        if name != RECEIPT:
            layer_for(name)
        parents.update(p.as_posix() for p in Path(name).parents if p != Path("."))
        target = checked_path(root, name)
        original = before.get(name, after.get(name))
        if target.exists() and not target.is_file():
            raise ValueError(f"恢复冲突，{name} 已不是普通文件。请保留现场。")
        current = _info(target) if target.exists() else None
        if current == original:
            # 回滚本身可能被中断，已恢复的文件无需再次取得备份。
            continue
        if current != after.get(name):
            raise ValueError(f"恢复冲突，{name} 已被外部修改。请保留现场，核对当前安装版本。")
        if original is not None:
            copy = checked_path(directory, "backup/" + name)
            if not copy.is_file() or _info(copy) != original:
                raise ValueError(f"缺少或损坏的备份 {copy}，请找回原备份后重试。")
        actions[name] = original

    if not set(record["missing"]) <= parents:
        raise ValueError("回滚目录不属于更新文件")
    allowed = names | parents
    for name in record["missing"]:
        folder = checked_path(root, name)
        if folder.exists() and (not folder.is_dir() or any(
            item.relative_to(root).as_posix() not in allowed for item in folder.iterdir()
        )):
            raise ValueError(f"恢复冲突，{folder} 已加入其他文件，请保留现场。")
    return actions


def _restore(root, directory, record):
    actions = _recovery_plan(root, directory, record)
    errors = []
    for name in reversed(record["before"]):
        if name not in actions:
            continue
        try:
            target = checked_path(root, name)
            if actions[name] is None:
                target.unlink()
            else:
                copy = checked_path(directory, "backup/" + name)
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
    raw = journal.read_bytes()
    record = json.loads(raw)
    if record.get("root") != _identity(root):
        raise ValueError("恢复记录不属于当前目录。请保留副本，在原安装目录运行 --recover。")
    name = record["directory"]
    if not re.fullmatch(r"\.gridstruct-update-[a-z0-9_]+", name):
        raise ValueError("更新日志中的暂存目录无效")
    directory = checked_path(root.parent.resolve(), name)
    if directory.exists() and (directory.samefile(root) or _identity(directory) != record["stage"]):
        raise ValueError("暂存目录与原备份不匹配，请保留现场并找回原目录。")
    backup = checked_path(directory, "backup")
    marker = checked_path(backup, ".transaction")
    # 提交后的清理也可能被打断。已清掉的备份无需再找回，仍存在的必须归属本事务。
    if ((journal == pending and not marker.is_file())
            or (backup.exists() and _identity(backup) != record["backup"])
            or (marker.exists() and marker.read_bytes() != hashlib.sha256(raw).digest())):
        raise ValueError(f"备份与更新记录不匹配，请找回原备份 {backup} 后重试。")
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
    with install_lock(root):
        recover_locked(root)
        yield


def recover_update(root):
    """可在启动时单独调用。检查、暂存和应用前也会自动恢复。"""
    with locked_install(Path(root).absolute()):
        return
