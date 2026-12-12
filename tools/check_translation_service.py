"""合成已安装包与真实回环 SSE 子进程，不需要权重和桌面。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from multiprocessing import Pipe
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import translation as tr
from translation import package


def argument(name):
    return sys.argv[sys.argv.index(name) + 1]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    def reply(self, data):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        assert self.headers["Authorization"] == self.server.auth
        if self.path == "/props":
            self.reply(json.dumps({"model_alias": argument("--alias")}).encode())
        elif self.path == "/metrics":
            count = int(self.server.processing.is_set())
            self.reply(f"llamacpp:requests_processing {count}\nllamacpp:requests_deferred 0\n".encode())
        else:
            self.send_error(404)

    def delta(self, text, **fields):
        event = {"content": text, "stop": False, **fields}
        self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    def do_POST(self):
        assert self.path == "/completion" and self.headers["Authorization"] == self.server.auth
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["stream"] and not body["cache_prompt"] and body["seed"] == 42
        prompt = body["prompt"]
        assert prompt.startswith("<｜hy_begin▁of▁sentence｜><｜hy_User｜>将以下文本翻译为")
        assert prompt.endswith("<｜hy_Assistant｜>")
        mode = prompt.split("\n\n", 1)[1].split("<｜")[0]
        if mode == "crash":
            os._exit(9)
        if mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "/other")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        if mode in {"stall", "silent", "stuck"}:
            self.server.processing.set()
            if mode != "silent":
                self.delta("等待")
            self.connection.recv(1)
            if mode != "stuck":
                self.server.processing.clear()
            return
        if mode != "empty":
            self.delta("译")
            if mode == "disconnect":
                return
            self.delta({"think": "<think>x</think>", "risk 007": "7"}.get(mode, "文"))
        self.delta("", stop=True, stop_type="limit" if mode == "limit" else "eos",
                   truncated=mode == "truncated")


def fake_server():
    assert argument("--host") == "127.0.0.1" and argument("-np") == "1"
    assert argument("--override-kv") == "tokenizer.ggml.eos_token_id=int:120020"
    assert argument("--cache-ram") == "0" and argument("-ngl") == "0"
    assert {"--offline", "--no-webui", "--no-slots", "--no-cache-prompt",
            "--log-disable", "--metrics"}.issubset(sys.argv)
    key = Path(argument("--api-key-file"))
    if os.name != "nt":
        assert key.stat().st_mode & 0o077 == 0
    secret = key.read_text().strip()
    assert len(secret) >= 43 and secret not in " ".join(sys.argv)
    (Path(argument("-m")).parents[2] / "server.pid").write_text(str(os.getpid()))
    with ThreadingHTTPServer(("127.0.0.1", int(argument("--port"))), Handler) as server:
        server.auth = "Bearer " + secret
        server.processing = Event()
        server.serve_forever()


def sample(data):
    directory = data / "translation" / tr.PACKAGE_ID
    directory.mkdir(parents=True)
    files = {}
    for name in package._FILES:
        content = name.encode()
        (directory / name).write_bytes(content)
        files[name] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    manifest = json.dumps(dict(files=files, platform=tr.PLATFORM, schema=tr.SCHEMA,
                               package_id=tr.PACKAGE_ID, abi=tr.ABI)).encode()
    (directory / "package.json").write_bytes(manifest)
    return hashlib.sha256(manifest).hexdigest()


def simulate(stack, manifest):
    from translation import server
    original = server._command

    def command(*args):
        executable, *flags = original(*args)
        assert Path(executable).is_absolute() and Path(executable).name == "llama-server.exe"
        return [sys._base_executable, str(Path(__file__).resolve()), "--fake", *flags]

    stack.enter_context(patch.object(package, "MANIFEST_SHA256", manifest))
    stack.enter_context(patch.object(server, "_command", command))


class ServiceTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data = Path(stack.enter_context(TemporaryDirectory()))
        simulate(stack, sample(self.data))
        self.verify = stack.enter_context(patch.object(package, "use_install", wraps=package.use_install))
        self.service = tr.TranslationService(self.data)
        stack.callback(self.service.shutdown)

    def translate(self, text="hello", **kwargs):
        return self.service.translate(text, "en", "zh", **kwargs)

    def test_stream_and_lease(self):
        self.assertEqual(self.verify.call_count, 0)
        stages, deltas = [], []
        self.assertEqual(self.translate(on_delta=deltas.append, on_stage=stages.append), "译文")
        self.assertEqual(deltas, ["译", "文"])
        self.assertEqual(stages, ["verifying", "loading", "translating"])
        child = self.service._server.process
        with self.assertRaisesRegex(tr.TranslationError, "正在安装或使用"):
            tr.uninstall_package(self.data)
        self.service.translate("你好", "zh", "en", on_stage=stages.append)
        self.assertEqual(self.service._server.process.pid, child.pid)
        self.assertEqual(self.verify.call_count, 1)
        self.assertEqual(stages[3:], ["translating"])
        self.service.release()
        self.assertIsNotNone(child.poll())
        tr.uninstall_package(self.data)

    def test_not_copyable(self):
        for mode in ("limit", "empty", "truncated", "think", "disconnect", "redirect", "risk 007"):
            with self.subTest(mode=mode), self.assertRaises(tr.TranslationError):
                self.translate(mode)

    def test_identity_and_revalidation(self):
        self.translate()
        self.service._server.alias = "wrong-instance"
        with self.assertRaisesRegex(tr.TranslationError, "身份"):
            self.translate()
        self.service.release()
        model = self.data / "translation" / tr.PACKAGE_ID / "model.gguf"
        model.write_bytes(b"x" * model.stat().st_size)
        with self.assertRaisesRegex(tr.TranslationError, "损坏"):
            self.translate()
        self.assertEqual(self.verify.call_count, 2)
        tr.uninstall_package(self.data)

    def test_cancel_verification(self):
        cancel = Event()
        original = package._hash

        def interrupted(stream, check):
            cancel.set()
            return original(stream, check)

        with patch.object(package, "_hash", interrupted), self.assertRaises(tr.TranslationCancelled):
            self.translate(cancel=cancel)
        self.assertFalse((self.data / "server.pid").exists())
        tr.uninstall_package(self.data)

    def test_cancel_and_busy(self):
        cancel, first = Event(), Event()
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.translate, "stall", cancel=cancel, on_delta=lambda _: first.set())
            self.assertTrue(first.wait(10))
            with self.assertRaisesRegex(tr.TranslationError, "忙"):
                self.translate()
            start = time.monotonic()
            cancel.set()
            with self.assertRaises(tr.TranslationCancelled):
                result.result(timeout=2)
            self.assertLess(time.monotonic() - start, 1.5)
            self.assertEqual(self.translate(), "译文")
            self.assertEqual(self.verify.call_count, 1)

    def test_release_during_request(self):
        first = Event()
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.translate, "stall", on_delta=lambda _: first.set())
            self.assertTrue(first.wait(10))
            self.service.release()
            with self.assertRaises(tr.TranslationCancelled):
                result.result(timeout=2)
        tr.uninstall_package(self.data)

    def test_two_clients(self):
        from translation import host
        with patch.object(host, "_endpoint", return_value="test"), ExitStack() as stack:
            clients = []
            for _ in range(2):
                client = tr.TranslationClient()
                client._pipe, remote = Pipe()
                worker = Thread(target=host._serve, args=(remote, self.service), daemon=True)
                worker.start()
                stack.callback(worker.join, 3)
                stack.callback(client.shutdown)
                self.assertEqual(host._receive(client._pipe), ["", "hello", "test"])
                clients.append(client)
            a, b = clients
            cancel, first = Event(), Event()
            with ThreadPoolExecutor(1) as pool:
                result = pool.submit(a.translate, "stall", "en", "zh", cancel,
                                     on_delta=lambda _: first.set())
                self.assertTrue(first.wait(10))
                with self.assertRaisesRegex(tr.TranslationError, "忙"):
                    b.translate("hello", "en", "zh")
                cancel.set()
                with self.assertRaises(tr.TranslationCancelled):
                    result.result(timeout=3)
            a.shutdown()
            self.assertEqual(b.translate("hello", "en", "zh"), "译文")
            self.assertEqual(self.verify.call_count, 1)
            b.release()
            tr.uninstall_package(self.data)

    def test_late_event(self):
        from translation import host
        client = tr.TranslationClient()
        client._pipe, remote = Pipe()
        with remote, ThreadPoolExecutor(1) as pool:
            events = []
            result = pool.submit(client.translate, "hello", "en", "zh", on_delta=events.append)
            rid, _, _ = host._receive(remote)
            host._send(remote, "expired", "delta", "过期")
            host._send(remote, "expired", "result", "过期")
            host._send(remote, rid, "delta", "正确")
            host._send(remote, rid, "result", "正确")
            self.assertEqual(result.result(timeout=3), "正确")
            self.assertEqual(events, ["正确"])
            client.shutdown()

    def test_timeout(self):
        self.service.first_timeout = self.service.stall_timeout = 0.25
        for mode in ("silent", "stall", "stuck"):
            with self.assertRaisesRegex(tr.TranslationError, "超时"):
                self.translate(mode)
        self.assertIsNone(self.service._server)
        self.service.timeout = 0.01
        with self.assertRaisesRegex(tr.TranslationError, "超时"):
            self.translate(on_stage=lambda _: time.sleep(0.03))
        tr.uninstall_package(self.data)

    def test_idle_and_crash(self):
        self.service.idle_seconds = 0.3
        self.translate()
        child = self.service._server.process
        end = time.monotonic() + 4
        while self.service._server is not None and time.monotonic() < end:
            time.sleep(0.03)
        self.assertIsNotNone(child.poll())
        tr.uninstall_package(self.data)
        sample(self.data)
        with self.assertRaises(tr.TranslationError):
            self.translate("crash")
        self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(self.translate(), "译文")
        self.assertEqual(self.verify.call_count, 3)

    def test_boundaries(self):
        for text in ("", "  ", "a" * 3001, "文" * 1300):
            with self.assertRaises(tr.TranslationError):
                self.translate(text)
        for source, target in (("zh", "zh"), ("fr", "en"), ("en", "ja")):
            with self.assertRaises(tr.TranslationError):
                self.service.translate("hello", source, target)
        self.assertEqual(self.verify.call_count, 0)
        self.assertEqual(tr.detect_direction("你好"), ("zh", "en"))
        self.assertEqual(tr.detect_direction("hello"), ("en", "zh"))
        for text in ("001", "-$12.50", "5％", "=SUM(A:B)", "INV-007", "A-B", "Balance", ""):
            self.assertTrue(tr.skip_reason(text), text)
        self.assertFalse(tr.skip_reason("Accounts receivable"))
        source = "金额 -$1,234.00，编号 INV-007，2026/01/02"
        good = "Amount -$1,234.00, ID INV-007, 2026/01/02"
        self.assertFalse(tr.integrity_warning(source, good))
        for old, new in (("-", ""), ("$", ""), ("234", "243"), ("INV", "ABC"),
                         ("007", "7"), ("01/02", "02/01"), ("/", "-")):
            self.assertTrue(tr.integrity_warning(source, good.replace(old, new)))
        self.assertTrue(tr.integrity_warning("编号 ABC", "ID XYZ"))
        self.assertTrue(tr.integrity_warning("2025年02月01日", "2025 02 01"))
        self.assertFalse(tr.integrity_warning("编号 ABC", "ID ABC"))


def test_host():
    from translation import host
    root = Path(sys.argv[2])
    with ExitStack() as stack:
        simulate(stack, sys.argv[3])
        stack.enter_context(patch.object(host, "_root", return_value=root))
        (root / "host.pid").write_text(str(os.getpid()))
        return tr.run_host()


@unittest.skipUnless(os.name == "nt", "Windows 登录 SID、命名管道与 Job Object")
class WindowsHostTest(unittest.TestCase):
    def test_last_disconnect(self):
        self.check_exit(kill=False)

    def test_job_on_host_crash(self):
        self.check_exit(kill=True)

    def check_exit(self, *, kill):
        import _winapi
        from translation import host
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            data = root / "user-data"
            manifest = sample(data)
            command = [sys._base_executable, str(Path(__file__).resolve()), "--test-host",
                       str(root), manifest]
            stack.enter_context(patch.object(host, "_root", return_value=root))
            stack.enter_context(patch.object(host, "_host_command", return_value=command))
            a, b = tr.TranslationClient(), tr.TranslationClient()
            stack.callback(a.shutdown)
            stack.callback(b.shutdown)
            self.assertEqual(a.translate("hello", "en", "zh"), "译文")
            pid = (data / "server.pid").read_text()
            server = _winapi.OpenProcess(0x100000, False, int(pid))
            stack.callback(_winapi.CloseHandle, server)
            owner = _winapi.OpenProcess(0x100001, False, int((root / "host.pid").read_text()))
            stack.callback(_winapi.CloseHandle, owner)
            self.assertEqual(b.translate("world", "en", "zh"), "译文")
            a.shutdown()
            self.assertEqual(b.translate("hello", "en", "zh"), "译文")
            self.assertEqual(pid, (data / "server.pid").read_text())
            if kill:
                _winapi.TerminateProcess(owner, 9)
            else:
                b.shutdown()
            self.assertEqual(_winapi.WaitForSingleObject(owner, 5000), 0)
            self.assertEqual(_winapi.WaitForSingleObject(server, 3000), 0)
            tr.uninstall_package(data)


if __name__ == "__main__":
    if "--fake" in sys.argv:
        fake_server()
    elif "--test-host" in sys.argv:
        sys.exit(test_host())
    else:
        unittest.main(verbosity=2)
