import errno
import logging
from pathlib import Path

import pytest

import update
from settings.update_errors import _message, report_update_error
from update import client


def _make_install_root(tmp_path):
    root = tmp_path / "install"
    root.mkdir()
    (root / "user-data").mkdir()
    return root


@pytest.mark.parametrize("role", ["安装目录", "上一级暂存目录", "数据目录"])
def test_update_storage_probe_reports_each_role(tmp_path, monkeypatch, role):
    root = _make_install_root(tmp_path)

    def probe(path, current_role):
        if current_role == role:
            raise update.UpdateStorageError(current_role, PermissionError(errno.EACCES, "拒绝"))

    monkeypatch.setattr(client, "_probe_directory", probe)
    with pytest.raises(update.UpdateStorageError) as raised:
        client._check_update_storage(root)
    message = _message(raised.value)
    assert role in message and "权限不足" in message
    assert str(tmp_path) not in message


def test_check_does_not_delete_unowned_siblings(tmp_path, monkeypatch):
    root = _make_install_root(tmp_path)
    orphan = tmp_path / ".gridstruct-update-orphan"
    orphan.mkdir()
    link = tmp_path / ".gridstruct-update-link"
    try:
        link.symlink_to(orphan, target_is_directory=True)
    except OSError:
        link = None
    files = [tmp_path / ".gridstruct-update-notes", orphan / "keep.txt",
             tmp_path / ".gridstruct-runner-unknown" / update.UPDATER]
    for file in files:
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"private")
    monkeypatch.setattr(client, "_manifest", lambda *args: (b"", {"version": "1", "layers": {}}))
    assert update.check_update(root, current_version="1") is None
    assert all(file.read_bytes() == b"private" for file in files)
    if link:
        assert link.is_symlink()


@pytest.mark.parametrize(
    ("error", "fragment"),
    [
        (PermissionError(errno.EACCES, "拒绝"), "权限不足"),
        (FileNotFoundError(errno.ENOENT, "缺失"), "云盘完整下载"),
        (OSError(errno.EPIPE, "中断"), "读写失败"),
        (OSError(errno.ENOSPC, "满"), "磁盘空间不足"),
    ],
)
def test_update_error_messages_are_specific_and_redacted(tmp_path, error, fragment):
    error = update.UpdateStorageError("数据目录", error)
    message = _message(error)
    assert fragment in message
    assert "数据目录" in message
    assert str(tmp_path) not in message
    assert "/Users/" not in message


@pytest.mark.parametrize(("code", "fragment"), [
    (32, "占用"), (33, "占用"), (5, "权限不足"), (362, "云文件提供程序未运行"),
    (388, "网络不可用"), (391, "云文件正在使用"), (396, "硬链接"), (112, "磁盘空间不足"),
])
def test_winerror_takes_priority_over_permission_error(tmp_path, code, fragment, caplog):
    cause = PermissionError(errno.EACCES, "private-path")
    cause.winerror = code
    assert fragment in _message(cause)
    error = update.UpdateStorageError("安装目录", cause)
    message = report_update_error(tmp_path, "checking", error)
    log = (tmp_path / "user-data/update.log").read_text(encoding="utf-8")
    assert fragment in message and "安装目录" in message and f"错误码 {code}" in message
    assert f"code={code}" in log and "private-path" not in message + log + caplog.text
    if code != 5:
        assert "权限不足" not in message and "完整下载" not in message


def test_update_log_write_failure_keeps_exception_trace(tmp_path, monkeypatch, caplog):
    root = _make_install_root(tmp_path)

    def fail_open(self, *args, **kwargs):
        raise OSError(errno.EACCES, "无法写入")

    monkeypatch.setattr(Path, "open", fail_open)
    with caplog.at_level(logging.ERROR):
        message = report_update_error(root, "checking", PermissionError(errno.EACCES, "拒绝"))
    assert "权限不足" in message
    assert "无法写入更新日志" in caplog.text
    assert "Traceback" in caplog.text
