"""确定性验证崩溃日志脱敏、异常原文隔离、有界轮转与钩子链。"""

from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

from settings import VERSION, crash, feedback


def _capture_traceback():
    try:
        raise RuntimeError("敏感账户 6222020001234567890 alice@corp.example.com")
    except RuntimeError:
        return sys.exc_info()


def test_sanitize_text_strips_sensitive_tokens():
    root = Path(r"C:\Apps\GridStruct-V2")
    raw = (
        r"File C:\Apps\GridStruct-V2\table\dialog.py failed for "
        r"C:\Users\Alice\Desktop\stmt.pdf, /Users/bob/docs/a.pdf, "
        r"/home/carol/work/b.pdf on host WKSTN-FIN01 contact alice.wang@example.org"
    )
    cleaned = crash.sanitize_text(raw, root=root, home=Path("/Users/bob"), hostname="WKSTN-FIN01")
    for secret in ("C:\\Apps\\GridStruct-V2", "Alice", "bob", "carol", "WKSTN-FIN01", "alice.wang@example.org"):
        assert secret not in cleaned, cleaned
    assert "table\\dialog.py" in cleaned
    assert "<user>" in cleaned and "<host>" in cleaned and "<email>" in cleaned


def test_format_crash_omits_message_and_uses_relative_paths():
    exc_type, exc_value, tb = _capture_traceback()
    assert "6222020001234567890" in str(exc_value)
    record = crash.format_crash(
        exc_type,
        tb,
        version="0.3.4",
        thread_name="Worker-1",
        root=Path(__file__).resolve().parents[1],
        hostname="SECRET-PC",
        now=datetime(2026, 12, 21, 23, 30, 0, tzinfo=timezone.utc),
    )
    assert record.startswith("2026-12-21T23:30:00+00:00 v0.3.4 [Worker-1] RuntimeError\n")
    assert "tests/test_crash_log.py:" in record
    assert "in _capture_traceback" in record
    # 严禁记录异常原文、绝对路径前缀或敏感邮箱。
    assert "6222020001234567890" not in record
    assert "alice@corp.example.com" not in record
    assert str(Path(__file__).resolve().parents[1]) not in record
    assert str(Path.home()) not in record


def test_bounded_rotation_keeps_recent_entries(tmp_path):
    log = tmp_path / "logs" / "crash.log"
    exc_type, _, tb = _capture_traceback()
    for _ in range(25):
        crash.record_crash(exc_type, tb, version="0.3.4", log_path=log, max_bytes=320)
    data = log.read_bytes()
    assert 0 < len(data) <= 320
    text = data.decode("utf-8")
    assert "RuntimeError" in text
    assert text.endswith("\n")


def test_install_crash_logger_chains_and_skips_exit(tmp_path):
    log = tmp_path / "crash.log"
    seen_sys = []
    seen_thread = []
    orig_sys = sys.excepthook
    orig_thread = threading.excepthook
    try:
        sys.excepthook = lambda t, v, tb: seen_sys.append(t)
        threading.excepthook = lambda args: seen_thread.append(args.exc_type)
        crash.install_crash_logger("0.3.4", log_path=log)

        exc_type, exc_value, tb = _capture_traceback()
        sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        sys.excepthook(exc_type, exc_value, tb)
        threading.excepthook(SimpleNamespace(exc_type=exc_type, exc_value=exc_value, exc_traceback=tb,
                                             thread=SimpleNamespace(name="BgThread")))

        assert seen_sys == [KeyboardInterrupt, RuntimeError]
        assert seen_thread == [RuntimeError]
        content = log.read_text(encoding="utf-8")
        assert content.count("RuntimeError") == 2
        assert "[BgThread]" in content
        assert "KeyboardInterrupt" not in content
    finally:
        sys.excepthook = orig_sys
        threading.excepthook = orig_thread


def test_record_crash_handles_oserror(tmp_path):
    # 把目标路径指向目录，验证写入失败不会二次抛出异常。
    blocked = tmp_path / "not-a-file"
    blocked.mkdir()
    exc_type, _, tb = _capture_traceback()
    assert crash.record_crash(exc_type, tb, version="0.3.4", log_path=blocked) is None


def test_feedback_summary_never_reads_crash_log(qapp, tmp_path):
    log = tmp_path / "logs" / "crash.log"
    log.parent.mkdir(parents=True)
    log.write_text("SECRET_CRASH_MARKER RuntimeError\n", encoding="utf-8")
    with patch("settings.storage.data_directory", return_value=tmp_path):
        summary = feedback.feedback_template(VERSION)
    assert "SECRET_CRASH_MARKER" not in summary
    assert "crash.log" not in summary


def test_install_crash_logger_is_idempotent(tmp_path):
    log = tmp_path / "crash.log"
    seen_sys = []
    seen_thread = []
    orig_sys = sys.excepthook
    orig_thread = threading.excepthook
    try:
        sys.excepthook = lambda t, v, tb: seen_sys.append(t)
        threading.excepthook = lambda args: seen_thread.append(args.exc_type)
        crash.install_crash_logger("0.3.4", log_path=log)
        crash.install_crash_logger("0.3.4", log_path=log)

        exc_type, exc_value, tb = _capture_traceback()
        sys.excepthook(exc_type, exc_value, tb)
        threading.excepthook(SimpleNamespace(exc_type=exc_type, exc_value=exc_value, exc_traceback=tb,
                                             thread=SimpleNamespace(name="Worker")))
        assert seen_sys == [RuntimeError]
        assert seen_thread == [RuntimeError]
        assert log.read_text(encoding="utf-8").count("RuntimeError") == 2
    finally:
        sys.excepthook = orig_sys
        threading.excepthook = orig_thread


def test_thread_name_with_surrogate_logs_and_chains(tmp_path):
    log = tmp_path / "crash.log"
    seen = []
    orig_sys = sys.excepthook
    orig_thread = threading.excepthook
    try:
        threading.excepthook = lambda args: seen.append(args.exc_type)
        crash.install_crash_logger("0.3.4", log_path=log)
        exc_type, exc_value, tb = _capture_traceback()
        threading.excepthook(SimpleNamespace(exc_type=exc_type, exc_value=exc_value, exc_traceback=tb,
                                             thread=SimpleNamespace(name="Bad\ud800Thread")))
        assert seen == [RuntimeError]
        text = log.read_text(encoding="utf-8")
        assert "RuntimeError" in text and "Bad?Thread" in text
    finally:
        sys.excepthook = orig_sys
        threading.excepthook = orig_thread


def test_sanitize_text_handles_spaced_usernames_and_case_variants():
    root = Path("/Applications/GridStruct-V2")
    raw = (
        r"win C:\users\Alice Smith\Documents\a.pdf "
        r"mac /users/Bob Jones/Desktop/b.pdf "
        r"linux /home/Carol Lee/work/c.pdf "
        r"host wkstn-fin01 root /applications/gridstruct-v2/table/model.py"
    )
    cleaned = crash.sanitize_text(raw, root=root, home=Path("/Users/Bob Jones"), hostname="WKSTN-FIN01")
    for secret in ("Alice", "Smith", "Bob", "Jones", "Carol", "Lee", "wkstn-fin01", "/applications/gridstruct-v2"):
        assert secret not in cleaned, cleaned
    assert "table/model.py" in cleaned
    assert cleaned.count("<user>") == 3
    assert "<host>" in cleaned
