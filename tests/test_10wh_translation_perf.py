"""10WH 离线翻译性能与边界回归：事件驱动 IPC、回环 Keep-Alive、流式滑窗正则与词表缓存。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from multiprocessing import Pipe
import os
from pathlib import Path
import sys
from threading import Event, Lock, Thread
import time
from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings

from settings import SettingsDialog, dialog
import translation as tr
from translation import glossary as glossary_mod
from translation import host, package, server


class _KeepAliveHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    def setup(self):
        super().setup()
        with self.server.lock:
            self.server.connections += 1

    def _reply(self, body: bytes):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_GET(self):
        assert self.headers["Authorization"] == self.server.auth
        if self.path == "/props":
            with self.server.lock:
                self.server.props_calls += 1
            self._reply(json.dumps({"model_alias": self.server.alias}).encode())
        elif self.path == "/metrics":
            busy = int(self.server.processing.is_set())
            self._reply(f"llamacpp:requests_processing {busy}\nllamacpp:requests_deferred 0\n".encode())
        else:
            self.send_error(404)

    def do_POST(self):
        assert self.path == "/completion" and self.headers["Authorization"] == self.server.auth
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        mode = body["prompt"].split("\n\n", 1)[1].split("<｜")[0]
        if mode == "stall":
            self.server.processing.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._chunk(b'data: {"content":"wait","stop":false}\n\n')
            try:
                self.connection.recv(1)
            except OSError:
                pass
            finally:
                self.server.processing.clear()
                self.close_connection = True
            return
        if mode == "drop_after":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._chunk(b'data: {"content":"ok","stop":true,"stop_type":"eos","truncated":false}\n\n')
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True
            return
        if mode == "abort_mid":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._chunk(b'data: {"content":"partial","stop":false}\n\n')
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self._chunk(b'data: {"content":"\xe8\xaf\x91\xe6\x96\x87","stop":true,"stop_type":"eos","truncated":false}\n\n')
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


class _InProcessDummy:
    def __init__(self, httpd: ThreadingHTTPServer):
        self.pid = os.getpid()
        self._httpd = httpd
        self._stopped = Event()

    def poll(self):
        return 0 if self._stopped.is_set() else None

    def terminate(self):
        self._stopped.set()
        self._httpd.shutdown()

    def wait(self, timeout=None):
        self._stopped.wait(timeout)
        return 0

    def kill(self):
        self.terminate()


def _prepare_package(data: Path) -> str:
    directory = data / "translation" / tr.PACKAGE_ID
    directory.mkdir(parents=True)
    files = {}
    for name in package._FILES:
        content = name.encode()
        (directory / name).write_bytes(content)
        files[name] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    manifest = json.dumps(dict(
        files=files, platform=tr.PLATFORM, schema=tr.SCHEMA,
        package_id=tr.PACKAGE_ID, abi=tr.ABI,
    )).encode()
    (directory / "package.json").write_bytes(manifest)
    return hashlib.sha256(manifest).hexdigest()


def _make_ipc_stack(tmp_path: Path):
    stack = ExitStack()
    manifest = _prepare_package(tmp_path)
    state = {}

    def fake_launch(command, directory, resources):
        port = int(command[command.index("--port") + 1])
        key = Path(command[command.index("--api-key-file") + 1]).read_text().strip()
        alias = command[command.index("--alias") + 1]
        httpd = ThreadingHTTPServer(("127.0.0.1", port), _KeepAliveHandler)
        httpd.auth = "Bearer " + key
        httpd.alias = alias
        httpd.processing = Event()
        httpd.lock = Lock()
        httpd.connections = 0
        httpd.props_calls = 0
        thread = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        resources.callback(httpd.server_close)
        resources.callback(thread.join, 3)
        resources.callback(httpd.shutdown)
        state["httpd"] = httpd
        return _InProcessDummy(httpd)

    stack.enter_context(patch.object(package, "MANIFEST_SHA256", manifest))
    stack.enter_context(patch.object(server, "_launch", fake_launch))
    stack.enter_context(patch.object(host, "_endpoint", return_value="perf-test"))
    service = tr.TranslationService(tmp_path)
    stack.callback(service.shutdown)
    client = tr.TranslationClient()
    client._pipe, remote = Pipe()
    worker = Thread(target=host._serve, args=(remote, service), daemon=True)
    worker.start()
    stack.callback(worker.join, 3)
    stack.callback(client.shutdown)
    assert host._receive(client._pipe) == ["", "hello", "perf-test"]
    return stack, client, service, state


def test_ipc_keepalive_100_cells_reuses_single_verified_connection(tmp_path):
    stack, client, service, state = _make_ipc_stack(tmp_path)
    with stack:
        assert client.translate("warmup", "en", "zh") == "译文"
        httpd = state["httpd"]
        with httpd.lock:
            httpd.connections = 0
            httpd.props_calls = 0

        start = time.perf_counter()
        for i in range(100):
            assert client.translate(f"Cell {i}", "en", "zh") == "译文"
        elapsed = time.perf_counter() - start

        # 基线因每格 pipe.poll(0.025) 耗时 >2.5s；事件驱动 + Keep-Alive 应无额外建连与 /props。
        assert httpd.connections == 0
        assert httpd.props_calls == 0
        assert elapsed < 1.5


def test_cancel_and_disconnect_force_reverify_and_recover(tmp_path, caplog):
    stack, client, service, state = _make_ipc_stack(tmp_path)
    with stack:
        assert client.translate("prime", "en", "zh") == "译文"
        httpd = state["httpd"]

        # 1) 取消在途流式翻译：快速响应并强制关闭持久连接，下一次请求须重新建连并校验 /props。
        with httpd.lock:
            httpd.connections = 0
            httpd.props_calls = 0
        cancel, started = Event(), Event()
        with ThreadPoolExecutor(1) as pool:
            fut = pool.submit(client.translate, "stall", "en", "zh", cancel, on_delta=lambda _: started.set())
            assert started.wait(5)
            t0 = time.perf_counter()
            cancel.set()
            with pytest.raises(tr.TranslationCancelled):
                fut.result(timeout=3)
            assert time.perf_counter() - t0 < 0.5
        assert service._server._conn is None
        with httpd.lock:
            httpd.props_calls = 0
        assert client.translate("after cancel", "en", "zh") == "译文"
        assert httpd.props_calls == 1

        # 2) 服务端关闭空闲持久连接：客户端自动重连并重新校验 /props。
        with httpd.lock:
            httpd.props_calls = 0
        assert client.translate("drop_after", "en", "zh") == "ok"
        assert client.translate("after drop", "en", "zh") == "译文"
        assert httpd.props_calls == 1

        # 3) 流式中断：抛出 TranslationError 并关闭连接，后续请求恢复并重新校验 /props。
        with httpd.lock:
            httpd.props_calls = 0
        with pytest.raises(tr.TranslationError):
            client.translate("abort_mid", "en", "zh")
        assert service._server._conn is None
        assert client.translate("after abort", "en", "zh") == "译文"
        assert httpd.props_calls == 1

        # 4) 即使存在复用连接，alias 变化也必须触发身份重校验并拒绝。
        with httpd.lock:
            httpd.props_calls = 0
        caplog.clear()
        service._server.alias = "tampered-alias"
        with pytest.raises(tr.TranslationError, match="连接中断"):
            client.translate("tampered", "en", "zh")
        assert httpd.props_calls == 1
        assert "本机翻译进程身份不符" in caplog.text


def test_streaming_think_window_handles_3000_tokens_and_split_tags(tmp_path):
    service = tr.TranslationService(tmp_path)

    class _DummyServer:
        process = type("P", (), {"poll": staticmethod(lambda: None)})()

        def __init__(self, chunks):
            self._chunks = chunks

        def stream(self, prompt, request):
            yield from self._chunks

        def stopped(self):
            return True

    try:
        tokens = [f"seg{i % 50} " for i in range(3000)]
        service._server = _DummyServer(tokens)
        deltas = []
        start = time.perf_counter()
        result = service.translate("hello", "en", "zh", on_delta=deltas.append)
        elapsed = time.perf_counter() - start
        assert result == "".join(tokens).rstrip()
        assert "".join(deltas) == result
        assert elapsed < 0.5

        # 普通词 <thinking> 不误杀，跨包拆分的 <think> 与 </THINK> 在长正文尾部仍准确拦截。
        service._server = _DummyServer(tokens + ["<thinking>ok"])
        assert service.translate("hello", "en", "zh").endswith("<thinking>ok")

        for tail in (["<th", "ink>leak"], ["</THI", "NK>"]):
            service._server = _DummyServer(tokens + tail)
            with pytest.raises(tr.TranslationError, match="翻译结果异常"):
                service.translate("hello", "en", "zh")
    finally:
        service._server = None


def test_monitor_sleeps_remaining_idle_without_polling(tmp_path):
    service = tr.TranslationService(tmp_path, idle_seconds=300)
    srv = type("S", (), {"process": type("P", (), {"poll": staticmethod(lambda: None)})()})()
    service._server = srv
    service._idle_until = time.monotonic() + 300

    waits = []
    original_wait = service._state.wait

    def record_wait(timeout=None):
        waits.append(timeout)
        return original_wait(timeout)

    service._state.wait = record_wait
    monitor = Thread(target=service._monitor, args=(srv,), daemon=True)
    monitor.start()
    time.sleep(0.35)
    with service._state:
        service._server = None
        service._state.notify_all()
    monitor.join(2)
    assert len(waits) == 1
    assert waits[0] > 100


def test_idle_subprocess_crash_releases_install_lease_immediately(tmp_path):
    from tools import check_translation_service as cts

    manifest = _prepare_package(tmp_path)
    original_cmd = server._command

    def command(*args):
        _, *flags = original_cmd(*args)
        return [sys._base_executable, str(Path(cts.__file__).resolve()), "--fake", *flags]

    with patch.object(package, "MANIFEST_SHA256", manifest), patch.object(server, "_command", command):
        service = tr.TranslationService(tmp_path, idle_seconds=300)
        try:
            assert service.translate("hello", "en", "zh") == "译文"
            child = service._server.process
            with pytest.raises(tr.TranslationError, match="正在安装或使用"):
                tr.uninstall_package(tmp_path)

            killed_at = time.monotonic()
            child.kill()
            deadline = killed_at + 0.5
            while service._server is not None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert service._server is None
            assert time.monotonic() - killed_at < 0.5
            tr.uninstall_package(tmp_path)
        finally:
            service.shutdown()


def test_large_glossary_cache_short_circuit_and_settings_refresh(qapp, tmp_path, monkeypatch):
    gdir = tmp_path / "translation" / "glossary"
    gdir.mkdir(parents=True)
    lines = ["source\ttarget"] + [f"Financial Term {i:05d}\t财务术语{i:05d}" for i in range(10_000)]
    (gdir / "big_10k.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    read_calls = 0
    original_read = glossary_mod._read_file

    def counting_read(path):
        nonlocal read_calls
        read_calls += 1
        return original_read(path)

    monkeypatch.setattr(glossary_mod, "_read_file", counting_read)

    cfg = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    cfg.setValue("translation/glossary_enabled", False)
    off = glossary_mod.load_glossary(settings=cfg, directory=gdir)
    assert not off.enabled and read_calls == 0

    cfg.setValue("translation/glossary_enabled", True)
    first = glossary_mod.load_glossary(settings=cfg, directory=gdir)
    assert first.total_entries == 10_000 and read_calls == 1
    for _ in range(10):
        page_glossary = glossary_mod.load_glossary(settings=cfg, directory=gdir)
        page_glossary.ensure_current()
        assert page_glossary.entries is first.entries
    assert read_calls == 1
    assert first.lookup("Financial Term 09999:") == "财务术语09999："

    # SettingsDialog._refresh_glossary 仅同步布尔状态，不调用 load_glossary 也不保留死属性。
    monkeypatch.setattr(dialog, "get_settings", lambda: cfg)
    with patch("translation.load_glossary", side_effect=AssertionError("设置刷新不应解析词表")):
        window = SettingsDialog()
        try:
            assert not hasattr(window, "_glossary")
            assert window._root.property("glossaryEnabled") is True
            cfg.setValue("translation/glossary_enabled", False)
            window._refresh_glossary()
            assert window._root.property("glossaryEnabled") is False
            assert not window._glossary_enabled.isChecked()
        finally:
            window.close()
            window.deleteLater()
