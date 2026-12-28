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


@pytest.mark.parametrize("journal", [".gridstruct-update.pending", ".gridstruct-update.complete"])
def test_orphan_cleanup_skips_transaction_and_symlink(tmp_path, journal):
    root = _make_install_root(tmp_path)
    orphan = tmp_path / ".gridstruct-update-orphan"
    orphan.mkdir()
    link = tmp_path / ".gridstruct-update-link"
    try:
        link.symlink_to(orphan, target_is_directory=True)
    except OSError:
        link = None
    client._check_update_storage(root)
    assert not orphan.exists()
    if link:
        assert link.is_symlink()

    pending_orphan = tmp_path / ".gridstruct-update-pending-orphan"
    pending_orphan.mkdir()
    (root / journal).write_text("journal")
    client._check_update_storage(root)
    assert pending_orphan.exists()
    (root / journal).unlink()


@pytest.mark.parametrize(
    ("error", "fragment"),
    [
        (PermissionError(errno.EACCES, "拒绝"), "权限不足"),
        (FileNotFoundError(errno.ENOENT, "缺失"), "云盘完整下载"),
        (OSError(32, "占用"), "云同步占用"),
        (OSError(33, "占用"), "云同步占用"),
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
