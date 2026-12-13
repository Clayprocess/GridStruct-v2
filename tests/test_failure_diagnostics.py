"""在面向用户的失败出口核对诊断记录和界面提示。"""

import errno
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from xlsxwriter.exceptions import FileCreateError

from ocr.dialog import OCRReviewPane
from pin.window import PinTextWindow
from settings.dialog import _PackageTask
from table.dialog import TableDialog
from table.pages import collect_pages
from translation import TranslationError
from ui import translation_installed, TranslationTask


@pytest.mark.parametrize("number,hint", [(errno.ENOSPC, "磁盘空间不足"), (errno.EACCES, "权限")])
@pytest.mark.parametrize("module,save", [
    ("ocr.dialog", OCRReviewPane._export_text),
    ("pin.window", PinTextWindow._save),
    ("table.dialog", TableDialog._export_file),
])
def test_save_failure(module, save, number, hint, tmp_path, caplog):
    owner = Mock()
    owner._amount_preview = False
    owner._sheets.return_value = [("表格", None, ())]
    path = str(tmp_path / ("table.xlsx" if module == "table.dialog" else "text.txt"))
    error = OSError(number, "system-write-error")
    with patch(module + ".QFileDialog.getSaveFileName", return_value=(path, "")), \
            patch(module + ".show_message") as message, patch("settings.get_settings") as settings, \
            patch("table.export._save_xlsx", side_effect=FileCreateError(error)), \
            patch.object(Path, "write_text", side_effect=error), \
            patch("table.dialog.show_toast") as table_toast, patch("ocr.dialog.show_toast") as ocr_toast:
        settings.return_value.value.return_value = str(tmp_path)
        save(owner)
        message.assert_called_once()
        detail = message.call_args.args[2]
        assert hint in detail and "system-write-error" not in detail
        assert "system-write-error" in caplog.text and any(record.exc_info for record in caplog.records)
        if module == "table.dialog":
            assert path in detail
            settings.return_value.setValue.assert_not_called()
        table_toast.assert_not_called()
        ocr_toast.assert_not_called()
        owner._show_hud.assert_not_called()


def test_image_reader_diagnostic(caplog):
    with patch("table.pages.QImageReader") as reader:
        reader.return_value.canRead.return_value = False
        reader.return_value.errorString.return_value = "image-codec-error"
        pages, problems = collect_pages(["invoice.png"], None)
    assert not pages and problems == ["invoice.png：无法读取图片，请检查文件是否完整。"]
    assert "image-codec-error" in caplog.text


def test_package_read_diagnostic(caplog):
    error = PermissionError(errno.EACCES, "system-read-error")
    with patch("translation.is_installed", side_effect=error):
        installed, message = translation_installed()
    assert not installed and "读取权限" in message and "system-read-error" not in message
    assert any(record.exc_info and record.exc_info[1] is error for record in caplog.records)


@pytest.mark.parametrize("expected_size", [7, 8])
def test_package_import_diagnostic(tmp_path, caplog, expected_size):
    archive = tmp_path / "private-name.zip"
    archive.write_bytes(b"invalid")
    task = _PackageTask("import", str(archive))
    finished = Mock()
    task.finished.connect(finished)
    with patch("translation.package._root", return_value=tmp_path / "translation"), \
            patch("translation.package.ARCHIVE_BYTES", expected_size):
        task.execute()
    finished.assert_called_once_with("安装包不完整或已损坏，请重新下载官方离线翻译包。", False)
    assert "SHA-256" in caplog.text and archive.name not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_translation_error_does_not_log_payload(caplog):
    task = TranslationTask.for_text("private-source", None, ["private-source"])
    task.client = Mock()
    failure = TranslationError("离线翻译服务连接中断，请重试。")
    failure.__cause__ = ValueError("private-response private-translation private-credential")
    task.client.translate.side_effect = failure
    finished = Mock()
    task.finished.connect(finished)
    task.execute()
    finished.assert_called_once_with(str(failure), False)
    assert "ValueError" in caplog.text and "private-" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
