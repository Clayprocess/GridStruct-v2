"""合成受信包，HTTPS 连接只在测试中替换为回环 HTTP，保留真实请求头与响应解析。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import translation as tr
from tools import check_translation_package as fixtures


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        code, headers, body, pause = self.server.responses.pop(0)
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if isinstance(body, tuple):
            self.wfile.write(body[0])
            sleep(.5)
            self.wfile.write(body[1])
            return
        self.wfile.write(body)
        if pause:
            self.server.resume.wait(10)


class Download(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        connect = socket.socket.connect
        fixture = fixtures.OfflineInstall()
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        stack.enter_context(patch.object(socket.socket, "connect", connect))
        self.data, self.source, self.body = fixture.data, fixture.source, fixture.original
        self.cache = self.data / "translation" / ".download"
        self.size = len(self.body)
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.requests, server.responses, server.resume = [], [], Event()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        stack.callback(server.resume.set)
        Thread(target=server.serve_forever, args=(.02,), daemon=True).start()

        def local(connection):
            connection.sock = socket.create_connection(server.server_address, connection.timeout)

        stack.enter_context(patch("urllib.request.getproxies", return_value={}))
        stack.enter_context(patch.object(HTTPSConnection, "connect", local))

    def reply(self, code=200, body=None, pause=False, **headers):
        self.server.responses.append((code, headers, self.body if body is None else body, pause))

    def download(self, **options):
        return tr.download_package(self.data, **options)

    def interrupted(self, etag='"first"'):
        self.reply(body=self.body[:123], ETag=etag, **{"Content-Length": str(self.size)})
        with self.assertRaisesRegex(tr.TranslationError, "中断"):
            self.download()

    def clean(self):
        self.assertFalse(tr.can_resume_download(self.data))
        self.assertEqual(list(self.cache.iterdir()), [])

    def installed(self):
        self.assertTrue(self.download())
        tr.verify_install(self.data)
        self.clean()

    def test_full(self):
        self.assertFalse(tr.can_resume_download(self.data))
        self.assertFalse(self.data.exists())
        self.reply(302, b"", Location="https://release-assets.githubusercontent.com/a?signature=server")
        self.reply()
        self.installed()
        self.assertEqual(self.server.requests[0][0],
                         f"/Clayprocess/GridStruct-v2/releases/download/translation-pack-v2/{tr.PACKAGE_ID}.zip")

    def test_resume(self):
        self.interrupted()
        self.assertTrue(tr.can_resume_download(self.data))
        self.reply(206, self.body[123:], **{"Content-Range": f"bytes 123-{self.size - 1}/{self.size}"})
        self.installed()
        headers = self.server.requests[-1][1]
        self.assertEqual(headers["Range"], "bytes=123-")
        self.assertEqual(headers["If-Range"], '"first"')

    def test_reset(self):
        self.interrupted()
        self.reply(200, ETag='"second"')
        self.installed()
        self.assertEqual(self.server.requests[-1][1]["Range"], "bytes=123-")

    def test_no_validator(self):
        for etag in ('W/"weak"', 'no', '"a","b"'):
            self.interrupted(etag)
            self.clean()
        self.reply(body=self.body[:123])
        with self.assertRaisesRegex(tr.TranslationError, "中断"):
            self.download()
        self.clean()
        self.interrupted()
        meta = next(self.cache.glob("*.json"))
        meta.write_text(json.dumps({**json.loads(meta.read_bytes()), "archive_sha256": "old"}))
        self.reply()
        self.installed()
        self.assertNotIn("If-Range", self.server.requests[-1][1])
        self.assertNotIn("Range", self.server.requests[-1][1])

    def test_416(self):
        self.interrupted()
        self.reply(416, b"")
        self.reply()
        self.installed()
        self.assertNotIn("Range", self.server.requests[-1][1])
        tr.uninstall_package(self.data)
        for body in (bytes(self.size), self.body):
            self.interrupted()
            next(self.cache.glob("*.part")).write_bytes(body)
            self.reply(416, b"")
            if body == self.body:
                self.installed()
            else:
                with self.assertRaisesRegex(tr.TranslationError, "SHA-256"):
                    self.download()
                self.clean()

    def test_bad_ranges(self):
        for value in ("invalid", f"bytes 0-{self.size - 1}/{self.size}",
                      f"bytes 123-{self.size - 2}/{self.size}", f"bytes 123-{self.size - 1}/{self.size + 1}"):
            self.interrupted()
            self.reply(206, self.body[123:], **{"Content-Range": value})
            with self.assertRaisesRegex(tr.TranslationError, "Content-Range"):
                self.download()
            self.clean()

    def test_rejected(self):
        for url in ("http://github.com/x", "https://github.com.evil.org", "https://evil@github.com/"):
            self.interrupted()
            self.reply(302, b"", Location=url)
            with self.assertRaisesRegex(tr.TranslationError, "重定向"):
                self.download()
            self.clean()
        for _ in range(6):
            self.reply(307, b"", Location="/again")
        with self.assertRaisesRegex(tr.TranslationError, "重定向"):
            self.download()
        self.clean()
        for status, body, error in ((404, b"", "ZIP"), (200, self.body + b"x", "大小"),
                                    (200, bytes(self.size), "SHA-256")):
            self.interrupted()
            self.reply(status, body)
            with self.assertRaisesRegex(tr.TranslationError, error):
                self.download()
            self.clean()

    def test_cross_process_lock(self):
        import subprocess
        code = """
import sys, translation
from unittest.mock import patch
with patch("socket.socket.connect", side_effect=AssertionError("锁争用时不应联网")):
    for operation in (translation.download_package, translation.discard_download):
        try:
            operation(sys.argv[1])
        except translation.TranslationError as exc:
            assert "正在" in str(exc)
        else:
            raise AssertionError("第二个进程取得下载锁")
"""
        self.reply()

        def competing_process(message):
            if "校验离线 ZIP" in message:
                subprocess.run([sys.executable, "-c", code, self.data], cwd=ROOT, check=True, timeout=20)
                stages.append(message)

        stages = []
        self.download(on_stage=competing_process)
        self.assertTrue(stages)
        self.clean()

    def test_cancel_and_lock(self):
        self.reply(body=self.body[:123], pause=True, ETag='"first"')
        started, cancel = Event(), Event()
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.download, cancel=cancel.is_set,
                               on_stage=lambda text: started.set() if "正在下载" in text else None)
            self.assertTrue(started.wait(5))
            for action in (self.download, lambda: tr.install_package(self.source, self.data),
                           lambda: tr.discard_download(self.data), lambda: tr.uninstall_package(self.data)):
                with self.assertRaisesRegex(tr.TranslationError, "正在"):
                    action()
            start = monotonic()
            cancel.set()
            with self.assertRaises(tr.TranslationCancelled):
                task.result(timeout=2)
            self.assertLess(monotonic() - start, 2)
        self.clean()

    def test_stream_pause(self):
        # 停顿超过轮询间隔但未达到读取超时，分块头不能丢失。
        chunk = f"{self.size:x}\r\n".encode() + self.body + b"\r\n0\r\n\r\n"
        self.reply(body=(chunk[:2], chunk[2:]), **{"Transfer-Encoding": "chunked"})
        self.assertTrue(self.download(cancel=Event().is_set))
        self.clean()

    def test_timeout_and_discard(self):
        self.reply(body=self.body[:123], pause=True, ETag='"first"')
        with patch("translation.download._TIMEOUT", .4), self.assertRaisesRegex(tr.TranslationError, "超时"):
            self.download(cancel=Event().is_set)
        self.assertTrue(tr.can_resume_download(self.data))
        tr.discard_download(self.data)
        self.clean()

    def test_ui(self):
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QWidget
        from tools import check_translation_ui as ui
        from ui import TranslationPreview

        app = QApplication.instance() or QApplication([])
        ui.app = app
        ui.OUTPUT.mkdir(exist_ok=True, parents=True)
        config = QSettings(str(self.data.parent / "test.ini"), QSettings.IniFormat)
        self.interrupted()
        with ExitStack() as stack:
            stack.enter_context(patch("settings.data_directory", return_value=self.data))
            stack.enter_context(patch("settings.dialog.get_settings", return_value=config))
            translate = stack.enter_context(patch.object(tr.TranslationClient, "translate", return_value="译文"))
            owner = QWidget()
            owner.show()
            stack.callback(owner.close)
            with patch("socket.getaddrinfo", side_effect=AssertionError("页面不应解析域名")), \
                    patch("socket.socket.connect", side_effect=AssertionError("页面不应联网")):
                panel = TranslationPreview(owner, text="hello")
                panel.show()
                dialog = ui.open_settings(panel)
            dialog.resize(640, 440)
            self.assertEqual(dialog._download.text(), "继续下载")
            self.assertTrue(dialog._discard.isVisible())
            dialog._discard.click()
            ui.wait(app, dialog._import_zip.isEnabled, "清理未完成")
            self.clean()
            self.assertEqual(dialog._download.text(), "下载扩展包")
            dialog._download.setFocus()
            QTest.keyClick(dialog._download, Qt.Key_Tab)
            self.assertIs(dialog.focusWidget(), dialog._import_zip)
            dialog._ocr_copy.toggle()
            self.reply(body=self.body[:123], pause=True, ETag='"first"')
            dialog._download.click()
            ui.wait(app, lambda: "正在下载" in panel.status.text(), "未显示字节进度")
            self.assertFalse(dialog._import_zip.isEnabled() or dialog._uninstall.isEnabled())
            self.assertEqual(dialog._download.text(), "取消下载")
            self.assertEqual(dialog._package_result.text(), panel.status.text())
            self.assertIn("%", panel.status.text())
            dialog.reject()
            ui.flush(app)
            self.assertFalse(config.contains("ocr/direct_copy"))
            ui.themes(panel, "download-preview")
            dialog = ui.open_settings(panel)
            dialog.resize(640, 440)
            ui.flush(app)
            self.assertEqual(dialog._package_page.horizontalScrollBar().maximum(), 0)
            self.assertEqual(dialog._download.text(), "取消下载")
            scroll = dialog._package_page.verticalScrollBar()
            scroll.setValue(scroll.maximum())
            ui.themes(dialog, "download-settings")
            dialog._download.click()
            ui.wait(app, dialog._import_zip.isEnabled, "未取消")
            self.assertIn("取消", panel.error.text())
            self.clean()
            self.reply()
            dialog._download.click()
            dialog.reject()
            ui.wait(app, panel.copy.isEnabled, "下载后未自动翻译")
            translate.assert_called_once()
            self.assertEqual(panel.output.toPlainText(), "译文")
            self.clean()

    def test_warmup(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        import main
        from ocr import OCREngine
        from settings import SettingsDialog
        from tools import check_translation_ui as ui
        from ui import TranslationTask

        app = QApplication.instance() or QApplication([])
        ui.app = app
        config = QSettings(str(self.data.parent / "test.ini"), QSettings.IniFormat)
        with ExitStack() as stack:
            stack.enter_context(patch("settings.data_directory", return_value=self.data))
            stack.enter_context(patch("settings.dialog.get_settings", return_value=config))
            stack.enter_context(patch("settings.dialog._write_autostart"))
            stack.enter_context(patch("settings.dialog._restore_autostart"))
            stack.enter_context(patch("settings.dialog.show_message"))
            timer = stack.enter_context(patch("main.QTimer.singleShot"))
            warm = stack.enter_context(patch.object(tr.TranslationClient, "warmup"))
            translate = stack.enter_context(patch.object(tr.TranslationClient, "translate"))
            main._schedule_translation_warmup(config)
            timer.assert_not_called()
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            self.assertFalse(dialog._warmup.isChecked())
            dialog._warmup.setChecked(True)
            with patch.object(config, "status", return_value=QSettings.AccessError):
                dialog._save()
            self.assertFalse(config.contains("translation/warmup"))
            dialog._save()
            self.assertTrue(config.value("translation/warmup", type=bool))
            doc = SettingsDialog()
            self.assertFalse(doc._warmup.isEnabled())
            doc._warmup.setChecked(False)
            doc._save()
            self.assertTrue(config.value("translation/warmup", type=bool))
            timer.reset_mock()
            main._schedule_translation_warmup(config)
            self.assertEqual(timer.call_args.args[0], 8000)
            start = timer.call_args.args[1]
            start()
            warm.assert_not_called()
            tr.install_package(self.source, self.data)
            with OCREngine()._lock:
                start()
                self.assertIsNone(TranslationTask.session().active)
            warm.assert_not_called()
            start()
            ui.wait(app, lambda: TranslationTask.session().active is None, "预热线程未完成")
            warm.assert_called_once()
            translate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
