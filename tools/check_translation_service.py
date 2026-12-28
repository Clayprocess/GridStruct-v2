"""合成已安装包与真实回环 SSE 子进程，不需要权重和桌面。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from multiprocessing import BufferTooShort, Pipe
import os
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, Thread
import time
import unittest
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import translation as tr
from translation import package


WARNINGS = (
    ("$12.00", "12.00美元"),
    ("账户 A -100.00 元", "Account A 100.00 yuan"),
    ("变动额 100\t-50", "Changes 100\t50"),
    ("余额变动 100 -50", "Balance changes 100 50"),
    ("金额 USD+100", "Amount USD 100"),
    ("金额 -  100.00", "Amount 100.00"),
    ("金额 +  100", "Amount 100"),
    ("应付 ￥  100", "Amount $  100"),
    ("金额 100 ￥", "Amount 100 $"),
    ("金额 100\t\t￥", "Amount 100"),
    ("金额 -\t￥  100", "Amount ￥100"),
    ("编号为 123-ABC", "The number is 123-XYZ"),
    ("编号 123-ABC", "ID 123-XYZ"),
    ("编号 INV-007", "ID INV-008"),
    ("2025-02-01-ABC", "2025-02-01-XYZ"),
    ("编码为 123-abc", "Reference 123-xyz"),
    ("单号为 123-abc", "Number 123-xyz"),
    ("金额 - 100.00", "Amount 100.00"),
    ("应付 ￥ 100", "Amount $ 100"),
    ("金额 + 50", "Amount 50"),
)
COPYABLE = (
    ("编号 123-ABC", "Number 123-ABC"),
    ("编号 123-ABC", "Reference 123-ABC"),
    ("编号为 123-abc", "Number 123-abc"),
    ("编号 123-abc", "Reference 123-abc"),
    ("金额 100  ￥", "Amount 100¥"),
    ("24 小时", "24-hour"),
    ("24 小时支持", "24-Hour Support"),
    ("2 倍", "2x"),
    ("2 倍速度", "2X speed"),
    ("范围 10 至 20", "Range 10 - 20"),
    ("项目 A 至 10", "Item A - 10"),
    ("这里没有人工智能。", "There is no AI here."),
    ("2025年02月01日", "February 1, 2025"),
    ("February 1, 2025", "2025年02月01日"),
)
SKIPPED = (
    "二〇二五年五月一日", "二〇二五年 五月 一日", "二〇二五年十二月三十一日",
    "壹佰元整", "壹佰元 整", "人民币 壹佰元整", "人民币（大写）壹佰元整",
    "壹亿贰仟万元伍角陆分", "＝SUM(A:B)", " ＝SUM(A:B) ",
)
TRANSLATABLE = (
    "一般情况", "统一管理", "第一季度", "十分重要", "两方协议", "零售", "No data available",
    "一元复始", "今年计划", "每月报告", "元旦假期", "入职年月日", "元件清单",
)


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
            data = Path(argument("-m")).parents[2]
            if (data / "delay-props").exists():
                (data / "prefill").touch()
                time.sleep(6)
                return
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
        if mode in {"prefill", "partial"}:
            self.server.processing.set()
            if mode == "partial":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'data: {"content":')
            (Path(argument("-m")).parents[2] / "prefill").touch()
            time.sleep(6)  # 计算期间既不读 socket，也不响应客户端 FIN。
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        if mode == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            # 一个汉字跨 HTTP 分块，最后一块含多个 SSE 行。
            data = ('data: {"content":"译","stop":false}\r\n\r\n'
                    'data: {"content":"文","stop":true,"stop_type":"eos","truncated":false}\n\n').encode()
            split = data.index("译".encode()) + 1
            for chunk in (data[:split], data[split:]):
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            return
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

    def test_invalid_output(self):
        for mode in ("limit", "empty", "truncated", "think", "disconnect", "redirect"):
            with self.subTest(mode=mode), self.assertRaises(tr.TranslationError):
                self.translate(mode)

    def test_split_thinking_tag(self):
        self.assertEqual(self.translate("risk 007"), "译7")
        for chunks in (["译<", "th", "ink>内部"], ["译", "</THI", "NK>"]):
            seen = []
            with patch.object(self.service._server, "stream", return_value=chunks):
                with self.assertRaisesRegex(tr.TranslationError, "翻译结果异常") as failure:
                    self.translate(on_delta=seen.append)
                self.assertIn("思考块", str(failure.exception.__cause__))
            self.assertEqual("".join(seen), "译")
        with patch.object(self.service._server, "stream", return_value=["x <", " y"]):
            seen = []
            self.assertEqual(self.translate(on_delta=seen.append), "x < y")
            self.assertEqual("".join(seen), "x < y")

    def test_identity_and_revalidation(self):
        self.translate()
        self.service._server.alias = "wrong-instance"
        with self.assertRaisesRegex(tr.TranslationError, "连接中断") as failure:
            self.translate()
        self.assertIn("身份", str(failure.exception.__cause__))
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

    def test_release_blocks_new_requests(self):
        # 让旧请求清理完后，释放线程暂时让出条件锁，确定性地插入竞争者。
        first = Event()
        state = self.service._state
        wait = state.wait_for

        def compete(predicate, timeout=None):
            done = wait(predicate, timeout)
            state.release()
            try:
                with self.assertRaisesRegex(tr.TranslationError, "忙"):
                    pool.submit(self.translate).result(timeout=3)
                pool.submit(self.service.warmup).result(timeout=3)
                self.assertEqual(self.verify.call_count, 1)
            finally:
                state.acquire()
            return done

        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.translate, "stall", on_delta=lambda _: first.set())
            self.assertTrue(first.wait(10))
            with patch.object(state, "wait_for", compete):
                self.service.release()
            with self.assertRaises(tr.TranslationCancelled):
                result.result(timeout=2)
        self.assertIsNone(self.service._active)
        self.assertIsNone(self.service._server)
        tr.uninstall_package(self.data)

    def test_release_while_closing_idle_server(self):
        self.assertEqual(self.translate(), "译文")
        closing, resume = Event(), Event()

        def pause():
            closing.set()
            self.assertTrue(resume.wait(5))

        self.service._resources.callback(pause)
        with ThreadPoolExecutor(3) as pool:
            released = pool.submit(self.service.release)
            try:
                self.assertTrue(closing.wait(2))
                foreground = pool.submit(self.translate)
                warmup = pool.submit(self.service.warmup)
                with self.assertRaisesRegex(tr.TranslationError, "忙"):
                    foreground.result(timeout=2)
                warmup.result(timeout=2)
            finally:
                resume.set()
            released.result(timeout=3)
        self.assertEqual(self.verify.call_count, 1)
        self.assertIsNone(self.service._server)
        tr.uninstall_package(self.data)

    def test_release_between_admission_and_state_lock(self):
        from translation.service import _Request

        def cross_release(*args):
            self.service.release()
            return _Request(*args)

        with patch("translation.service._Request", cross_release):
            with self.assertRaisesRegex(tr.TranslationError, "忙"):
                self.translate()
            self.service.warmup()
        self.verify.assert_not_called()
        self.assertEqual(self.translate(), "译文")

    def test_release_after_warmup_before_foreground_resumes(self):
        service = self.service
        state = service._state
        start, wait = service._start, state.wait
        warming, waiting, resume = Event(), Event(), Event()

        def warm(*args):
            warming.set()
            self.assertTrue(waiting.wait(3))
            return start(*args)

        def delay_foreground(timeout=None):
            if service._foreground and not waiting.is_set():
                # 预热先完成，前台仍在条件锁外，释放线程先拿到锁。
                state.release()
                try:
                    waiting.set()
                    self.assertTrue(resume.wait(8))
                finally:
                    state.acquire()
                return True
            return wait(timeout)

        with ThreadPoolExecutor(3) as pool, patch.object(service, "_start", warm), \
                patch.object(state, "wait", delay_foreground):
            warmup = pool.submit(service.warmup)
            self.assertTrue(warming.wait(2))
            pending = pool.submit(self.translate)
            warmup.result(timeout=5)
            self.assertIsNone(service._active)
            self.assertIsNotNone(service._foreground)
            released = pool.submit(service.release)
            try:
                self.assertTrue(service._foreground.release.wait(2))
                with state:
                    self.assertFalse(released.done())
            finally:
                resume.set()
            released.result(timeout=3)
            self.assertIsNone(service._foreground)
            self.assertIsNone(service._server)
            self.assertEqual(self.translate(), "译文")
            with self.assertRaises(tr.TranslationCancelled):
                pending.result(timeout=1)

    def test_chunked(self):
        self.assertEqual(self.translate("chunked"), "译文")

    def test_ready_cancel(self):
        (self.data / "delay-props").touch()
        self.check_cancel_without_recv("hello")

    def test_prefill_cancel(self):
        self.check_cancel_without_recv("partial")

    def check_cancel_without_recv(self, mode):
        cancel = Event()
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.translate, mode, cancel=cancel)
            end = time.monotonic() + 10
            while not (self.data / "prefill").exists():
                self.assertLess(time.monotonic(), end)
                time.sleep(0.02)
            cancel.set()
            with self.assertRaises(tr.TranslationCancelled):
                result.result(timeout=3)
        self.assertIsNone(self.service._server)
        tr.uninstall_package(self.data)

    def test_prefill_timeout_before_headers(self):
        self.translate()
        self.service.first_timeout = 0.4
        start = time.monotonic()
        with self.assertRaisesRegex(tr.TranslationError, "响应超时") as failure:
            self.translate("prefill")
        self.assertIn("首字超时", str(failure.exception.__cause__))
        self.assertTrue((self.data / "prefill").exists())
        self.assertLess(time.monotonic() - start, 3)
        self.assertIsNone(self.service._server)

    def test_launch_failure(self):
        from translation import server
        with patch.object(server, "_launch", side_effect=OSError), self.assertRaisesRegex(
                tr.TranslationError, "启动失败"):
            self.translate()
        tr.uninstall_package(self.data)

    @contextmanager
    def clients(self, count):
        from translation import host
        with patch.object(host, "_endpoint", return_value="test"), ExitStack() as stack:
            clients = []
            for _ in range(count):
                client = tr.TranslationClient()
                client._pipe, remote = Pipe()
                worker = Thread(target=host._serve, args=(remote, self.service), daemon=True)
                worker.start()
                stack.callback(worker.join, 3)
                stack.callback(client.shutdown)
                self.assertEqual(host._receive(client._pipe), ["", "hello", "test"])
                clients.append(client)
            yield clients

    def test_pipe_diagnostics(self):
        self.translate()
        with self.clients(1) as (client,):
            for text, reason in (("redirect", "本机翻译请求失败"), ("private-source", "本机翻译进程身份不符")):
                if text == "private-source":
                    self.service._server.alias = "private-alias"
                auth = self.service._server.headers["Authorization"]
                with self.assertLogs(level="WARNING") as logs, self.assertRaises(tr.TranslationError) as failure:
                    client.translate(text, "en", "zh")
                self.assertEqual(str(failure.exception), "离线翻译服务连接中断，请重试。")
                recorded = "\n".join(logs.output)
                self.assertIn(reason, recorded)
                for secret in (text, auth, "private-alias"):
                    self.assertNotIn(secret, recorded)
                self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_foreground_during_warmup(self):
        from translation import host, server
        for phase in ("verify", "load", "ready", "same-client"):
            with self.subTest(phase=phase), self.clients(3) as (a, b, c), ThreadPoolExecutor(2) as pool:
                self.service.release()
                entered, resume = Event(), Event()
                obj, attr = (package, "_verify") if phase == "verify" else (server.Server, "ready")
                original = getattr(obj, attr)

                def pause(*args):
                    entered.set()
                    assert resume.wait(5)
                    return original(*args)

                with patch.object(obj, attr, pause), ExitStack() as stack:
                    self.verify.reset_mock()
                    if phase == "same-client":
                        pipe, b._pipe = b._pipe, None
                        stack.enter_context(patch.object(host, "_connect", return_value=pipe))
                        b = a
                    warmup = pool.submit(a.warmup)
                    try:
                        self.assertTrue(entered.wait(5))
                        if phase == "ready":
                            resume.set()
                            warmup.result(timeout=5)
                        else:
                            cancel = Event()
                            waiting = pool.submit(b.translate, "hello", "en", "zh", cancel)
                            time.sleep(.12)
                            cancel.set()
                            with self.assertRaises(tr.TranslationCancelled):
                                waiting.result(timeout=.5)
                        result = pool.submit(b.translate, "hello", "en", "zh")
                        if phase != "ready":
                            time.sleep(.12)
                            self.assertFalse(result.done())
                            with self.assertRaisesRegex(tr.TranslationError, "忙"):
                                c.translate("other", "en", "zh")
                    finally:
                        resume.set()
                    warmup.result(timeout=5)
                    pid = self.service._server.process.pid
                    self.assertEqual(result.result(timeout=5), "译文")
                    self.assertEqual(self.service._server.process.pid, pid)
                    self.assertEqual(self.verify.call_count, 1)
                a.release()

    def test_two_clients(self):
        with self.clients(2) as (a, b):
            with patch("translation.server.Server.stream", side_effect=AssertionError("预热不能推理")):
                a.warmup()
                b.warmup()
            self.assertEqual(self.verify.call_count, 1)
            self.assertIsNone(self.service._server.process.poll())
            cancel, first = Event(), Event()
            with ThreadPoolExecutor(1) as pool:
                result = pool.submit(a.translate, "stall", "en", "zh", cancel,
                                     on_delta=lambda _: first.set())
                self.assertTrue(first.wait(10))
                b.warmup()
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

    def test_pre_cancel_preserves_pipe(self):
        client = tr.TranslationClient()
        client._pipe, remote = Pipe()
        with remote, client._pipe as pipe:
            cancel = Event()
            cancel.set()
            with self.assertRaises(tr.TranslationCancelled):
                client.translate("hello", "en", "zh", cancel)
            self.assertIs(client._pipe, pipe)
            self.assertFalse(remote.poll())

    def test_pipe_limit(self):
        from translation import host
        pipe = MagicMock()
        pipe.recv_bytes.side_effect = BufferTooShort(b"private-pipe-data")
        with self.assertRaisesRegex(tr.TranslationError, "连接中断") as failure:
            host._receive(pipe)
        self.assertIsInstance(failure.exception.__cause__, BufferTooShort)
        pipe.recv_bytes.assert_called_once_with(256 * 1024)
        with patch.object(host, "_endpoint", return_value="test"), self.assertLogs(level="WARNING") as logs:
            host._serve(pipe, self.service)
        self.assertIn("BufferTooShort", logs.output[0])
        self.assertNotIn("private-pipe-data", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    def test_cancel_after_launch(self):
        from translation import host

        lock = Lock()
        started, waiting, cancel = Event(), Event(), Event()
        a, b = tr.TranslationClient(), tr.TranslationClient()
        pipe, remote = Pipe()
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            stack.enter_context(patch.object(host, "_root", return_value=root))
            stack.enter_context(patch.object(host, "_endpoint", return_value="test"))
            windows = stack.enter_context(patch.object(host, "windows", create=True))
            stack.enter_context(patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True))
            launch = stack.enter_context(patch.object(subprocess, "Popen"))
            child = Mock(pid=os.getpid())
            child.poll.return_value = None

            def launch_child(*args, **kwargs):
                nonlocal ready
                ready = time.monotonic() + .45
                started.set()
                return child

            def startup(name, cancel=None):
                if lock.locked():
                    waiting.set()
                return lock

            ready = float("inf")
            launch.side_effect = launch_child
            windows.startup_lock.side_effect = startup
            windows.connect.side_effect = lambda name, cancel: pipe if time.monotonic() >= ready else None
            service = Mock()
            service.translate.return_value = "译文"
            with ThreadPoolExecutor(3) as pool:
                server = pool.submit(host._serve, remote, service)
                try:
                    first = pool.submit(a.warmup, cancel)
                    self.assertTrue(started.wait(1))
                    second = pool.submit(b.translate, "hello", "en", "zh")
                    self.assertTrue(waiting.wait(1))
                    time.sleep(.1)
                    cancel.set()
                    with self.assertRaises(tr.TranslationCancelled):
                        first.result(timeout=.2)
                    self.assertEqual(second.result(timeout=2), "译文")
                    self.assertEqual(launch.call_count, 1)
                finally:
                    b.shutdown()
                    pipe.close()
                server.result(timeout=1)

    def test_cancel_before_host_start(self):
        from translation import host
        for phase in ("hello", "lock", "acquired"):
            with self.subTest(phase=phase), ExitStack() as stack:
                cancel, entered, release = Event(), Event(), Event()
                client = tr.TranslationClient()
                pipe, remote = Pipe()
                stack.enter_context(remote)
                stack.enter_context(pipe)
                stack.enter_context(patch.object(host, "_endpoint", return_value="test"))
                launch = stack.enter_context(patch.object(subprocess, "Popen"))
                windows = stack.enter_context(patch.object(host, "windows", create=True))

                def connect(name, cancel=None):
                    if phase == "hello":
                        entered.set()
                        return pipe

                @contextmanager
                def startup(name, cancel=None):
                    entered.set()
                    while not release.wait(.01):
                        if cancel and cancel():
                            raise tr.TranslationCancelled("取消")
                    yield

                windows.connect.side_effect = connect
                windows.startup_lock.side_effect = startup
                with ThreadPoolExecutor(1) as pool:
                    task = pool.submit(client.warmup, cancel)
                    try:
                        self.assertTrue(entered.wait(2))
                        start = time.monotonic()
                        cancel.set()
                        if phase == "acquired":
                            release.set()
                        with self.assertRaises(tr.TranslationCancelled):
                            task.result(timeout=.3)
                        self.assertLess(time.monotonic() - start, .3)
                    finally:
                        release.set()
                        remote.close()
                launch.assert_not_called()
                if phase == "hello":
                    self.assertTrue(pipe.closed)

    def test_handshake_retry(self):
        from translation import host
        stale, current = Mock(), Mock()
        stale.recv_bytes.side_effect = EOFError
        current.recv_bytes.return_value = b'["","hello","test"]'
        with patch.object(host, "_endpoint", return_value="test"), patch.object(
                host, "_open_pipe", side_effect=[stale, current]) as connect:
            self.assertIs(host._connect(start=False), current)
            stale.close.assert_called_once()
            connect.assert_called_with("test", False, cancel=None)

    def test_open_pipe_retry(self):
        from translation import host
        current = Mock()
        current.recv_bytes.return_value = b'["","hello","test"]'
        with patch.object(host, "_endpoint", return_value="test"), patch.object(
                host, "_open_pipe", side_effect=[BrokenPipeError, current]) as connect:
            self.assertIs(host._connect(), current)
            self.assertEqual(connect.call_args_list, [call("test", True, cancel=None)] * 2)
            connect.side_effect = ConnectionResetError
            with self.assertRaises(ConnectionResetError):
                host._connect()
            self.assertEqual(connect.call_count, 4)

    def test_connect_timeout(self):
        from translation import server
        instance = Mock(port=1234)
        instance.process.poll.return_value = None
        request = Mock()
        request.remaining.return_value = 0.0
        with patch.object(server, "_RequestSocket") as socket, patch.object(server, "os"):
            with server.Server._connect(instance, request) as conn:
                self.assertEqual(conn.sock.method_calls[:3], [
                    call.settimeout(0.01), call.connect(("127.0.0.1", 1234)), call.settimeout(0.25),
                ])
            socket.return_value.close.assert_called_once()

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
        for text in ("001", "-$12.50", "5％", "=SUM(A:B)", "INV-007", "A-B", ""):
            self.assertTrue(tr.skip_reason(text), text)
        for text in ("Balance", "Accounts receivable"):
            self.assertFalse(tr.skip_reason(text), text)
        source = "金额 -$1,234.00，编号 INV-007，2026/01/02"
        good = "Amount -$1,234.00, ID INV-007, 2026/01/02"
        self.assertFalse(tr.integrity_warning(source, good))
        for old, new in (("-", ""), ("$", ""), ("234", "243"), ("INV", "ABC"),
                         ("007", "7"), ("01/02", "02/01")):
            self.assertTrue(tr.integrity_warning(source, good.replace(old, new)))
        self.assertTrue(tr.integrity_warning("编号 ABC", "ID XYZ"))
        self.assertTrue(tr.integrity_warning("2025年02月01日", "2025 02 01"))
        self.assertFalse(tr.integrity_warning("编号 ABC", "ID ABC"))

    def test_reference_result(self):
        self.translate()
        for source, result in WARNINGS + (("100 -$200", "100 $200"),):
            with self.subTest(source=source), patch.object(self.service._server, "stream", return_value=[result]):
                translated = self.service.translate(source, "zh", "en")
                self.assertEqual(translated, result)
                checked = tr.check_result(source, translated)
                self.assertIsInstance(checked, tr.TranslationResult)
                self.assertEqual(checked.text, result)
                self.assertIn("建议核对", checked.warning)
        self.assertEqual(tr.check_result("hello", "你好"), tr.TranslationResult("你好"))
        for currency in "￥$€£¥":
            self.assertTrue(tr.integrity_warning(currency + " 100", "100"))
            self.assertFalse(tr.integrity_warning(currency + " 100", currency + "100"))
        for symbol in ("-", "+", "￥"):
            self.assertFalse(tr.integrity_warning(symbol + "\n100", "100"))
        self.assertFalse(tr.integrity_warning("100\n￥", "100"))

    def test_equivalent_fields(self):
        for zh, en in COPYABLE + (
            ("没有确定按钮", "No OK button"),
            ("未找到常见问题", "No FAQ found"),
            ("不含增值税", "No VAT included"),
            ("无需显卡", "No GPU required"),
            ("2025年02月01日生效", "Effective Feb. 1st, 2025"),
            ("2025年9月2日", "2nd Sept. 2025"),
            ("2025年9月3日", "Sep 3rd 2025"),
            ("2025年4月4日", "Apr 4th, 2025"),
            ("说明（见附件）", "Notes (see attachment)"),
            ("日期为2025年02月01日", "Dated February 1, 2025"),
            ("2025年2月1日", "2025-02-01"),
            ("2025年02月01日", "1 February 2025"),
            ("2025年02月01日", "2025/02/01"),
            ("2025/02/01", "2025-02-01"),
            ("金额￥１００，税率５０％", "Amount ¥100, tax 50%"),
            ("（＄１００）", "($100)"),
            ("＋５０，−１２，﹣３", "+50, -12, -3"),
            ("点击确定继续", "Click OK to continue"),
            ("在美国使用人工智能助手", "Use the AI assistant in the US"),
            ("警告，合计", "WARNING: TOTAL"),
            ("24 小时，6 位，3 天，2 倍", "24-hour, 6-digit, 3-day, 2x"),
            ("第 2.1 节，订单号 12345", "Section 2.1 - Order #12345"),
            ("A 至 10", "A - 10"),
            ("金额 - 100.00", "Amount -100.00"),
            ("金额 + 50", "Amount + 50"),
            ("编号 123-ABC", "ID 123-ABC"),
        ):
            with self.subTest(en=en):
                self.assertFalse(tr.integrity_warning(zh, en))
                self.assertFalse(tr.integrity_warning(en, zh))

    def test_changed_fields(self):
        self.assertIn("金额符号", tr.check_result("Cost $100", "费用 ¥100").warning)
        for source, result in (
            ("￥100", "¥101"), ("-$12.50", "$12.50"), ("50％", "50"),
            ("($100)", "$100"), ("(100)", "100"), ("00120", "120"),
            ("INV-007", "INV-008"), ("A123", "B123"),
            ("2025年02月01日", "January 2, 2025"),
        ):
            self.assertTrue(tr.integrity_warning(source, result), source)

    def test_preserve_identifiers(self):
        for source, result in (
            ("2025-02-01-ABC", "2025-02-01-XYZ"),
            ("2025-02-01-XYZ", "2025-02-01"),
            ("2025-02-01/ABC", "2025-02-01/DEF"),
            ("2025-02-01.pdf", "2025-02-01.exe"),
            ("1234-05-0678", "1234-5-0678"),
            ("1234-56-7890", "1234/56/78 90"),
            ("0100-02-03", "0100/2/3"),
            ("2025-02-0123", "2025-2-0123"),
            ("2025-02/01", "2025/2/1"),
            ("2025-13-01", "2025/13/1"),
            ("2025-02-29", "2025/2/29"),
            ("02/01", "01/02"),
            ("No. ABC", "No. XYZ"), ("No: ABC", "No: XYZ"),
            ("No# 123", "No# 124"), ("No 123", "No 124"),
        ):
            with self.subTest(source=source):
                self.assertTrue(tr.integrity_warning(source, result))

    def test_no_prefix(self):
        for text in ("No data available", "No change", "No action required", "Yes or no"):
            with self.subTest(text=text):
                self.assertEqual(tr.skip_reason(text), "")
        for text in ("No. AB-12", "No. ABC", "No: ABC", "No# ABC", "No 123"):
            self.assertTrue(tr.skip_reason(text), text)

    def test_skip_digits(self):
        for text in TRANSLATABLE + ("二〇二五年\n五月一日", "人民币\n壹佰元整"):
            self.assertEqual(tr.skip_reason(text), "", text)
        for text in SKIPPED + ("100元", "-$12.50", "INV-007", "数量１２", "第①条", "壹圆伍角贰分"):
            with self.subTest(text=text):
                self.assertTrue(tr.skip_reason(text))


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
    def test_cancel_real_startup_lock(self):
        from translation import windows
        cancel = Event()
        name = f"GridStruct-test-{os.getpid()}"

        def compete():
            with windows.startup_lock(name, cancel.is_set):
                self.fail("不应取得启动锁")

        with ThreadPoolExecutor(1) as pool, windows.startup_lock(name):
            waiting = pool.submit(compete)
            time.sleep(.1)
            cancel.set()
            with self.assertRaises(tr.TranslationCancelled):
                waiting.result(timeout=.3)

    def test_busy_is_not_missing(self):
        import _winapi
        import ctypes as c
        from translation import windows

        busy = c.WinError(_winapi.ERROR_PIPE_BUSY)
        timeout = c.WinError(_winapi.ERROR_SEM_TIMEOUT)
        with (
            patch.object(_winapi, "CreateFile", side_effect=[busy, busy, 42]),
            patch.object(_winapi, "WaitNamedPipe", side_effect=[timeout, None]) as wait,
            patch.object(_winapi, "SetNamedPipeHandleState"),
            patch.object(windows, "_check_pipe"),
            patch("multiprocessing.connection.PipeConnection") as pipe,
        ):
            self.assertIs(windows.connect("test"), pipe.return_value)
            self.assertEqual(wait.call_count, 2)
            pipe.assert_called_once_with(42)

    def test_peer_port_mask(self):
        import ctypes as c
        import socket
        from translation import windows

        sock = Mock()
        sock.getpeername.return_value = ("127.0.0.1", 1234)
        sock.getsockname.return_value = ("127.0.0.1", 5678)
        loopback = int.from_bytes(socket.inet_aton("127.0.0.1"), "little")
        rows = (c.c_uint32 * 7)(1, 5, loopback, 0xabcd0000 | socket.htons(1234),
                               loopback, 0x56780000 | socket.htons(5678), 42)

        def table(buffer, size, *args):
            if buffer is None:
                c.cast(size, c.POINTER(c.c_uint32))[0] = c.sizeof(rows)
                return 122
            c.memmove(buffer, rows, c.sizeof(rows))
            return 0

        with patch.object(windows, "_tcp_table", table):
            windows.check_peer(sock, 42)
            with self.assertRaises(tr.TranslationError):
                windows.check_peer(sock, 43)

    def test_secret_handle_and_exited_process(self):
        from translation import windows
        with TemporaryDirectory() as folder, patch.object(
                windows.msvcrt, "open_osfhandle", side_effect=OSError):
            key = Path(folder) / "key"
            with self.assertRaises(OSError):
                windows.write_secret(key, "test")
            key.unlink()  # 独占句柄泄漏时 Windows 会拒绝删除。
        process = windows._Process()
        process.returncode = 0
        with patch.object(windows, "_generate_ctrl") as send:
            process.terminate()
            send.assert_not_called()

    def test_last_disconnect(self):
        self.check_exit(kill=False)

    def test_job_on_host_crash(self):
        self.check_exit(kill=True)

    def test_release_from_unused_client(self):
        self.check_exit(kill=False, release=True)

    def check_exit(self, *, kill, release=False):
        import _winapi
        from translation import host
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            data = root / "user-data"
            manifest = sample(data)
            command = [sys._base_executable, str(Path(__file__).resolve()), "--test-host",
                       str(root), manifest]
            stack.enter_context(patch.object(host, "_root", return_value=root))
            launch = stack.enter_context(patch.object(host, "_host_command", return_value=command))
            a, b = tr.TranslationClient(), tr.TranslationClient()
            stack.callback(a.shutdown)
            stack.callback(b.shutdown)
            if release:
                b.release()
                launch.assert_not_called()
            else:
                barrier = Barrier(2)

                def connect(client):
                    barrier.wait(timeout=5)
                    client._pipe = host._connect()

                with ThreadPoolExecutor(2) as pool:
                    list(pool.map(connect, (a, b)))
            self.assertEqual(a.translate("hello", "en", "zh"), "译文")
            launch.assert_called_once()
            pid = (data / "server.pid").read_text()
            server = _winapi.OpenProcess(0x100000, False, int(pid))
            stack.callback(_winapi.CloseHandle, server)
            owner = _winapi.OpenProcess(0x100001, False, int((root / "host.pid").read_text()))
            stack.callback(_winapi.CloseHandle, owner)
            if release:
                with self.assertRaisesRegex(tr.TranslationError, "正在安装或使用"):
                    tr.uninstall_package(data)
                b.release()
                self.assertIsNone(b._pipe)
                tr.uninstall_package(data)
                a.shutdown()
                self.assertEqual(_winapi.WaitForSingleObject(owner, 5000), 0)
                self.assertEqual(_winapi.WaitForSingleObject(server, 3000), 0)
                return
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
