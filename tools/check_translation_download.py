"""合成受信包，HTTPS 连接只在测试中替换为回环 HTTP，保留真实请求头与响应解析。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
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

    def do_CONNECT(self):
        self.server.requests.append((self.path, self.headers))
        if self.server.tunnel == "silent":
            self.server.waiting.set()
            self.server.resume.wait(3)
            return
        if self.server.tunnel:
            self.send_response(200)
            self.end_headers()
            if self.server.tunnel == "handshake":
                self.server.resume.wait(3)
                return
            self.close_connection = False
            return
        self.send_response(407, "Proxy Authentication Required")
        self.end_headers()

    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        code, headers, body, pause = self.server.responses.pop(0)
        if code in ("silent", "drip"):
            if code == "drip":
                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            self.server.waiting.set()
            while not self.server.resume.wait(.15):
                if code == "drip":
                    self.wfile.write(b"X-Line: more\r\n")
            return
        if callable(code):
            code = code()
        self.send_response(code)
        for key, value in headers.items():
            for item in value if isinstance(value, tuple) else (value,):
                self.send_header(key, item)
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
        server.tunnel = False
        server.waiting = Event()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        stack.callback(server.resume.set)
        Thread(target=server.serve_forever, args=(.02,), daemon=True).start()

        local = socket.getaddrinfo(*server.server_address, type=socket.SOCK_STREAM)

        class LocalSocket(socket.socket):
            def do_handshake(self):
                return

        def local_tls(context, sock, host):
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            local = LocalSocket(fileno=sock.detach())
            local.setblocking(False)
            return local

        stack.enter_context(patch("urllib.request.getproxies", return_value={}))
        stack.enter_context(patch("socket.getaddrinfo", return_value=local))
        stack.enter_context(patch("translation.transport._tls", local_tls))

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

    def test_proxy(self):
        proxy = f"user:secret@127.0.0.1:{self.server.server_port}"
        with patch("urllib.request.getproxies", return_value={"https": "https://" + proxy}), \
                patch("urllib.request.proxy_bypass", return_value=False), \
                patch("socket.socket.connect_ex", side_effect=AssertionError("不应建连")), \
                patch("socket.socket.connect", side_effect=AssertionError("不应建连")), \
                self.assertRaisesRegex(tr.TranslationError, "当前代理不支持直接下载"):
            self.download()
        self.assertFalse(self.server.requests)
        with patch("urllib.request.getproxies", return_value={"https": "http://" + proxy}), \
                patch("urllib.request.proxy_bypass", return_value=False), \
                self.assertRaisesRegex(tr.TranslationError, "代理需要身份认证") as failure:
            self.download()
        self.assertNotIn("secret", str(failure.exception))
        self.assertNotIn("dXNlcjpzZWNyZXQ=", str(failure.exception))
        self.assertEqual(self.server.requests[-1][0], "github.com:443")
        self.assertEqual(self.server.requests[-1][1]["Proxy-Authorization"], "Basic dXNlcjpzZWNyZXQ=")
        with patch.dict(os.environ, https_proxy="https://" + proxy, no_proxy="github.com"), \
                patch("urllib.request.getproxies", return_value={"https": "https://" + proxy}):
            self.reply()
            self.installed()
            self.assertNotIn("Proxy-Authorization", self.server.requests[-1][1])

    def test_tunnel(self):
        self.server.tunnel = True
        self.reply()
        with patch("urllib.request.getproxies", return_value={"https": "http://user:secret@proxy"}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            self.installed()
        self.assertEqual(len(self.server.requests), 2)
        self.assertNotIn("Proxy-Authorization", self.server.requests[-1][1])

    def test_cancel_tunnel_and_handshake(self):
        for mode in ("silent", "handshake"):
            with self.subTest(mode=mode), ExitStack() as stack:
                self.interrupted()
                self.server.tunnel = mode
                self.server.waiting.clear()
                self.server.resume = Event()
                stack.enter_context(patch("urllib.request.getproxies", return_value={"https": "http://proxy"}))
                stack.enter_context(patch("urllib.request.proxy_bypass", return_value=False))
                if mode == "handshake":
                    def tls(context, sock, host):
                        self.server.waiting.set()
                        return context.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)
                    stack.enter_context(patch("translation.transport._tls", tls))
                cancel = Event()
                pool = stack.enter_context(ThreadPoolExecutor(1))
                stack.callback(self.server.resume.set)
                task = pool.submit(self.download, cancel=cancel.is_set)
                self.assertTrue(self.server.waiting.wait(2))
                cancel.set()
                with self.assertRaises(tr.TranslationCancelled):
                    task.result(timeout=.5)
                self.clean()

    def test_redirect_proxy(self):
        self.reply(302, b"", Location="https://release-assets.githubusercontent.com/file")
        with patch("urllib.request.getproxies", side_effect=[{}, {"https": "socks5://proxy"}]), \
                patch("urllib.request.proxy_bypass", return_value=False), \
                self.assertRaisesRegex(tr.TranslationError, "代理"):
            self.download()
        self.assertEqual(len(self.server.requests), 1)
        self.clean()

    def test_dns_cancel(self):
        cancel, started = Event(), Event()

        def resolve(*args, **kwargs):
            started.set()
            self.server.resume.wait(3)
            return []

        with patch("socket.getaddrinfo", resolve), ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.download, cancel=cancel.is_set)
            try:
                self.assertTrue(started.wait(2))
                cancel.set()
                with self.assertRaises(tr.TranslationCancelled):
                    task.result(timeout=.5)
                tr.discard_download(self.data)
                self.clean()
            finally:
                self.server.resume.set()

    def test_header_deadline(self):
        self.reply("drip")
        with patch("translation.transport._HEADER_TIMEOUT", .6), patch("translation.download._ATTEMPTS", 1), \
                self.assertRaisesRegex(tr.TranslationError, "超时"):
            start = monotonic()
            self.download()
        self.assertLess(monotonic() - start, 1.5)
        self.assertTrue(self.server.waiting.is_set())
        self.clean()

    def test_header_cancel(self):
        for mode in ("silent", "drip"):
            with self.subTest(mode=mode), ThreadPoolExecutor(1) as pool:
                self.interrupted()
                self.server.resume = Event()
                self.server.waiting.clear()
                self.reply(mode)
                cancel = Event()
                task = pool.submit(self.download, cancel=cancel.is_set)
                try:
                    self.assertTrue(self.server.waiting.wait(3))
                    sleep(.18)
                    start = monotonic()
                    cancel.set()
                    with self.assertRaises(tr.TranslationCancelled):
                        task.result(timeout=.5)
                    self.assertLess(monotonic() - start, .5)
                finally:
                    self.server.resume.set()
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
        self.reply(206, self.body[123:], **{"Content-Range": f"bytes 123-{self.size - 1}/{self.size}",
                                            "Content-Type": ("Application/Zip", "application/zip")})
        self.installed()
        headers = self.server.requests[-1][1]
        self.assertEqual(headers["Range"], f"bytes=123-{self.size - 1}")
        self.assertEqual(headers["If-Range"], '"first"')

    def test_reset(self):
        self.interrupted()
        self.reply(200, ETag='"second"', **{"Content-Type": 'application/zip; name="a,b.zip"'})
        self.installed()
        self.assertEqual(self.server.requests[-1][1]["Range"], f"bytes=123-{self.size - 1}")

    def test_no_validator(self):
        for etag in ('""', 'W/"weak"', 'no', '"a","b"'):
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
        self.assertEqual(self.server.requests[-1][1]["Range"], f"bytes=0-{self.size - 1}")

    def test_416(self):
        self.interrupted()
        self.reply(416, b"")
        self.reply()
        self.installed()
        self.assertEqual(self.server.requests[-1][1]["Range"], f"bytes=0-{self.size - 1}")
        tr.uninstall_package(self.data)
        for body in (bytes(self.size), self.body):
            self.interrupted()
            next(self.cache.glob("*.part")).write_bytes(body)
            self.server.requests.clear()
            if body == self.body:
                self.installed()
            else:
                with self.assertRaisesRegex(tr.TranslationError, "安装包不完整"):
                    self.download()
                self.clean()
            self.assertFalse(self.server.requests)

    def test_invalid_media_type(self):
        for status, mime in ((200, "multipart/byteranges; boundary=xyz"),
                             (206, "application/zip, multipart/byteranges; boundary=xyz"),
                             (206, "application/zip; name=x, multipart/mixed"),
                             (200, "application /zip"),
                             (200, ("application/zip", "text/html"))):
            with self.subTest(status=status, mime=mime):
                self.interrupted()
                headers = {"Content-Type": mime, "ETag": '"first"'}
                if status == 206:
                    headers["Content-Range"] = f"bytes 123-{self.size - 1}/{self.size}"
                self.reply(status, b"--xyz" * 10, **headers)
                with self.assertRaisesRegex(tr.TranslationError, "下载数据异常") as failure:
                    self.download()
                self.assertNotIn("Content-Type", str(failure.exception))
                self.assertIn("Content-Type", str(failure.exception.__cause__))
                self.clean()
                self.interrupted()
                self.assertEqual(self.server.requests[-1][1]["Range"], f"bytes=0-{self.size - 1}")
                tr.discard_download(self.data)

    def test_bad_ranges(self):
        for value in ("invalid", f"bytes 0-{self.size - 1}/{self.size}",
                      f"bytes 123-{self.size - 2}/{self.size}", f"bytes 123-{self.size - 1}/{self.size + 1}"):
            self.interrupted()
            self.reply(206, self.body[123:], **{"Content-Range": value})
            with self.assertRaisesRegex(tr.TranslationError, "续传校验未通过") as failure:
                self.download()
            self.assertNotIn("Content-Range", str(failure.exception))
            self.assertIn("Content-Range", str(failure.exception.__cause__))
            self.clean()

    def test_ambiguous_range(self):
        for headers in ({"Content-Type": "MultiPart/ByteRanges; boundary=x"},
                        {"Transfer-Encoding": "chunked", "Content-Length": str(self.size - 123)}):
            with self.subTest(headers=headers):
                self.interrupted()
                headers["Content-Range"] = f"bytes 123-{self.size - 1}/{self.size}"
                self.reply(206, self.body[123:], **headers)
                with self.assertRaisesRegex(tr.TranslationError, "下载数据异常") as failure:
                    self.download()
                for field in headers.keys() - {"Content-Range"}:
                    self.assertIn(field, str(failure.exception.__cause__))
                    self.assertNotIn(field, str(failure.exception))
                self.clean()

    def test_rejected(self):
        for url in ("http://github.com/x", "https://github.com.evil.org", "https://evil@github.com/"):
            self.interrupted()
            self.reply(302, b"", Location=url)
            with self.assertRaisesRegex(tr.TranslationError, "在线下载服务暂不可用"):
                self.download()
            self.clean()
        for _ in range(6):
            self.reply(307, b"", Location="/again")
        with self.assertRaisesRegex(tr.TranslationError, "在线下载服务暂不可用"):
            self.download()
        self.clean()
        for status, body, error in ((404, b"", "ZIP"), (200, self.body + b"x", "下载数据异常"),
                                    (200, bytes(self.size), "安装包不完整")):
            self.interrupted()
            self.reply(status, body)
            with self.assertRaisesRegex(tr.TranslationError, error):
                self.download()
            self.clean()

    def test_part_swap(self):
        self.interrupted()
        part = self.cache / "package.part"
        sentinel = self.data / "sentinel"
        sentinel.write_bytes(b"untouched")
        blocked = Event()

        def swap():
            try:
                part.rename(self.data / "original")
            except PermissionError:
                blocked.set()
            else:
                part.symlink_to(sentinel)
            return 206

        self.reply(swap, self.body[123:], **{"Content-Range": f"bytes 123-{self.size - 1}/{self.size}"})
        if os.name == "nt":
            self.installed()
            self.assertTrue(blocked.is_set())
        else:
            with self.assertRaises(tr.TranslationError):
                self.download()
            self.assertTrue(part.is_symlink())
            self.assertTrue((self.cache / "package.json").is_file())
        self.assertEqual(sentinel.read_bytes(), b"untouched")

    @unittest.skipIf(os.name == "nt", "Windows 独占写入期间禁止替换")
    def test_part_replaced_with_regular_file(self):
        self.interrupted()
        part = self.cache / "package.part"

        def replace():
            part.rename(self.data / "original")
            part.write_bytes(bytes(123))
            return 206

        self.reply(replace, self.body[123:], **{"Content-Range": f"bytes 123-{self.size - 1}/{self.size}"})
        with self.assertRaises(tr.TranslationError):
            self.download()
        self.assertEqual(part.read_bytes(), bytes(123))
        self.assertTrue((self.cache / "package.json").is_file())

    def test_unsafe_cache_cannot_be_discarded(self):
        self.interrupted()
        meta = self.cache / "package.json"
        os.link(meta, self.data / "linked")
        self.assertEqual(tr.download_state(self.data), (False, False))
        with self.assertRaises(tr.TranslationError):
            tr.discard_download(self.data)
        self.assertEqual((self.cache / "package.part").read_bytes(), self.body[:123])
        self.assertTrue(meta.is_file())

    def test_directory_swap(self):
        self.interrupted()
        outside = self.data / "sentinels"
        outside.mkdir()
        for name in ("package.part", "package.json"):
            (outside / name).write_bytes(b"untouched")
        blocked = Event()

        def swap():
            try:
                self.cache.rename(self.data / "original")
            except PermissionError:
                blocked.set()
            else:
                self.cache.symlink_to(outside, target_is_directory=True)
            return 404

        self.reply(swap)
        with self.assertRaises(tr.TranslationError):
            self.download()
        if os.name == "nt":
            self.assertTrue(blocked.is_set())
        else:
            self.assertTrue(self.cache.is_symlink())
        for name in ("package.part", "package.json"):
            self.assertEqual((outside / name).read_bytes(), b"untouched")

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
            if "正在检查安装包" in message:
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
            self.assertLess(monotonic() - start, .1)
        self.clean()

    def test_stream_pause(self):
        # 停顿超过轮询间隔但未达到读取超时，分块头不能丢失。
        chunk = f"{self.size:x}\r\n".encode() + self.body + b"\r\n0\r\n\r\n"
        self.reply(body=(chunk[:2], chunk[2:]), **{"Transfer-Encoding": "chunked"})
        self.assertTrue(self.download(cancel=Event().is_set))
        self.clean()

    def test_timeout_and_discard(self):
        self.reply(body=self.body[:123], pause=True, ETag='"first"')
        with patch("translation.download._READ_TIMEOUT", .4), self.assertRaisesRegex(tr.TranslationError, "超时"):
            self.download(cancel=Event().is_set)
        self.assertTrue(tr.can_resume_download(self.data))
        tr.discard_download(self.data)
        self.clean()

    def test_queued_cancel_preserves_busy_or_changed_cache(self):
        from translation import package
        self.interrupted()
        identity = tr.download_identity(self.data)
        self.server.requests.clear()

        def cancel():
            with self.assertRaisesRegex(tr.TranslationCancelled, "正被占用，请稍后清除"):
                self.download(cancel=lambda: True, queued_identity=identity)
            self.assertFalse(self.server.requests)

        with package._locked(self.data, exclusive=True):
            cancel()
        self.assertTrue(tr.can_resume_download(self.data))
        replacement = self.data / "new.part"
        replacement.write_bytes(b"x" * 123)
        replacement.replace(self.cache / "package.part")
        cancel()
        self.assertEqual((self.cache / "package.part").read_bytes(), b"x" * 123)
        self.assertTrue(tr.can_resume_download(self.data))

    def test_queued_cancel(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from settings import SettingsDialog
        from tools import check_translation_ui as ui
        from ui import TranslationTask

        app = QApplication.instance() or QApplication([])
        ui.app = app
        config = QSettings(str(self.data.parent / "test.ini"), QSettings.IniFormat)
        self.interrupted()
        self.server.requests.clear()
        running, release = Event(), Event()

        def preload(cancel):
            running.set()
            release.wait(2)

        with patch("settings.data_directory", return_value=self.data), \
                patch("settings.dialog.get_settings", return_value=config), \
                patch.object(tr.TranslationClient, "warmup", side_effect=preload):
            dialog = SettingsDialog()
            self.assertEqual(dialog._download.property("text"), "继续下载")
            TranslationTask.session().warmup(lambda: False)
            self.assertTrue(running.wait(1))
            dialog._download.click()
            QTest.qWait(100)
            self.assertEqual(dialog._download.property("text"), "取消下载")
            dialog._download.click()
            release.set()
            ui.wait(app, dialog._import_zip.isEnabled, "未取消")
            self.assertEqual(dialog._package_result.property("text"), "已取消下载。")
            self.assertFalse(self.server.requests)
            self.assertEqual(tr.download_state(), (False, False))
            self.clean()
            dialog.reject()

    def test_ui(self):
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QWidget
        from tools import check_translation_ui as ui
        from ui import TranslationPreview, TranslationTask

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
            self.assertEqual(dialog._download.property("text"), "继续下载")
            self.assertTrue(dialog._discard.isVisible())
            (self.cache / "package.json").write_bytes(b"broken")
            dialog._refresh_package()
            self.assertFalse(tr.can_resume_download(self.data))
            self.assertEqual(dialog._download.property("text"), "下载翻译包")
            self.assertTrue(dialog._discard.isVisible())
            dialog._discard.click()
            ui.wait(app, dialog._import_zip.isEnabled, "清理未完成")
            self.clean()
            self.assertEqual(dialog._download.property("text"), "下载翻译包")
            dialog._download.forceActiveFocus()
            QTest.keyClick(dialog._view, Qt.Key_Tab)
            self.assertTrue(dialog._import_zip.hasActiveFocus())
            dialog._ocr_copy.toggle()
            self.reply(404, b"")
            self.reply(body=self.body[:123], pause=True, ETag='"first"')
            dialog._download.click()
            ui.wait(app, lambda: "正在下载" in panel.status.text(), "未显示字节进度")
            self.assertEqual([(h["Host"], path) for path, h in self.server.requests[-2:]], [
                ("downloads.clayclay.cc", "/stable/manifest.json"),
                ("github.com", f"/Clayprocess/GridStruct-v2/releases/download/translation-pack-v2/{tr.PACKAGE_ID}.zip"),
            ])
            self.assertFalse(dialog._import_zip.isEnabled() or dialog._uninstall.isEnabled())
            self.assertEqual(dialog._download.property("text"), "取消下载")
            self.assertEqual(dialog._package_result.property("text"), panel.status.text())
            self.assertIn("%", panel.status.text())
            dialog._root.navigate(0)
            dialog._item("search").setProperty("text", "截图")
            QTest.qWait(40)
            self.assertFalse(dialog._download.isVisible())
            self.assertTrue(dialog._item("progress").isVisible() and dialog._package_result.isVisible())
            dialog.reject()
            ui.flush(app)
            self.assertTrue(config.value("ocr/direct_copy", type=bool))
            ui.themes(panel, "download-preview")
            dialog = ui.open_settings(panel)
            dialog.resize(640, 440)
            ui.flush(app)
            scroll = dialog._item("scroll")
            self.assertEqual(scroll.property("contentWidth"), scroll.width())
            self.assertEqual(dialog._download.property("text"), "取消下载")
            self.assertTrue(dialog._item("progress").isVisible())
            scroll.setProperty("contentY", max(0, scroll.property("contentHeight") - scroll.height()))
            ui.themes(dialog, "download-settings")
            for item in (dialog._item("progress"), dialog._package_result):
                self.assertTrue(scroll.boundingRect().contains(item.mapRectToItem(scroll, item.boundingRect())))
            dialog._download.click()
            dialog._root.navigate(1)
            ui.wait(app, dialog._import_zip.isEnabled, "未取消")
            self.assertIn("取消", panel.error.text())
            self.assertTrue(dialog._package_result.isVisible())
            dialog.show_translation()
            self.clean()
            self.reply(body=b"invalid manifest")
            self.reply()
            dialog._download.click()
            dialog.reject()
            ui.wait(app, panel.copy.isEnabled, "下载后未自动翻译")
            ui.wait(app, lambda: TranslationTask.session().active is None, "翻译任务未收尾")
            ui.wait(app, lambda: panel.task is None, "译文预览未收尾")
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
            with patch.object(config, "status", return_value=QSettings.AccessError):
                dialog._warmup.setChecked(True)
            self.assertFalse(config.contains("translation/warmup"))
            self.assertFalse(dialog._warmup.isChecked())
            dialog._warmup.setChecked(True)
            self.assertTrue(config.value("translation/warmup", type=bool))
            doc = SettingsDialog()
            self.assertFalse(doc._warmup.isEnabled())
            doc._warmup.setChecked(False)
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
            running, yielded = Event(), Event()

            def preload(cancel):
                running.set()
                end = monotonic() + 1
                while monotonic() < end:
                    if cancel.is_set():
                        yielded.set()
                        return
                    sleep(.01)

            warm.side_effect = preload
            start()
            self.assertTrue(running.wait(1))
            with OCREngine()._lock:
                self.assertTrue(yielded.wait(.3))
            ui.wait(app, lambda: TranslationTask.session().active is None, "预热未礼让 OCR")


if __name__ == "__main__":
    unittest.main()
