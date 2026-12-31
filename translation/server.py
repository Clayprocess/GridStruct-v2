"""固定 b12927 的本机 HTTP 边界。每次启动独立密钥、端口和模型别名。"""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import tempfile
import time

from .package import TranslationError, _Diagnostic

_LOOPBACK = "127.0.0.1"


def _command(metadata, port, key_file, alias):
    threads = max(1, min(4, (os.cpu_count() or 4) // 2))
    return [
        str(metadata.executable), "-m", str(metadata.model),
        "--offline", "--host", _LOOPBACK, "--port", str(port), "-np", "1",
        "--no-webui", "--no-slots", "--no-cache-prompt", "--cache-ram", "0",
        "--log-disable", "--metrics", "--api-key-file", str(key_file), "--alias", alias,
        "--override-kv", f"tokenizer.ggml.eos_token_id=int:{metadata.eos_token_id}",
        "--device", "none", "--no-op-offload", "--no-kv-offload", "--fit", "off",
        "-ngl", "0", "--no-context-shift", "-c", "8192", "-n", "4096", "-t", str(threads),
    ]


def _launch(command, directory, resources):
    if os.name == "nt":
        from .windows import launch
        return launch(command, directory, resources)
    # 非 Windows 仅供合成子进程回归。
    return subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=0.8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class _RequestSocket(socket.socket):
    """在 HTTPResponse 的缓冲区下方轮询，覆盖响应头、分块长度和不完整的行。"""

    def __init__(self, request):
        super().__init__()
        self.request = request

    def recv_into(self, buffer, nbytes=0, flags=0):
        while True:
            remaining = self.request.remaining()
            readable, _, _ = select.select([self], [], [], min(remaining, 0.01))
            if readable:
                return super().recv_into(buffer, nbytes, flags)


def _open(port, process, request):
    # http.client 不处理代理或重定向。禁止验明身份后透明重连。
    conn = HTTPConnection(_LOOPBACK, port, timeout=0.3)
    conn.auto_open = False
    try:
        if request:
            conn.sock = _RequestSocket(request)
            conn.sock.settimeout(max(0.01, min(request.remaining(), 0.25)))
            conn.sock.connect((_LOOPBACK, port))
            conn.sock.settimeout(0.25)
            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            request.check()
        else:
            conn.connect()
        if os.name == "nt":
            from .windows import check_peer
            check_peer(conn.sock, process.pid)
        if process.poll() is not None:
            raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("本机翻译进程已退出。")
    except BaseException:
        conn.close()
        raise
    return conn


def _drain_eof(response):
    # HTTP/1.1 分块流在 stop 事件后还有终止块 0\r\n\r\n，排空尾部空白后才能安全复用连接。
    remaining = 64
    while not response.isclosed() and remaining > 0:
        chunk = response.read(remaining)
        if not chunk:
            break
        if chunk.strip():
            return False
        remaining -= len(chunk)
    return response.isclosed()


def _lines(response):
    pending = bytearray()
    while block := response.read1(8192):
        parts = block.split(b"\n")
        pending.extend(parts[0])
        if len(parts) > 1:
            yield bytes(pending)
            yield from parts[1:-1]
            pending = bytearray(parts[-1])
    # 无换行的末尾不算完整 SSE 事件。


class Server:
    def __init__(self, metadata, resources):
        with socket.socket() as sock:
            sock.bind((_LOOPBACK, 0))
            self.port = sock.getsockname()[1]
        self.alias = secrets.token_hex(16)
        key = secrets.token_urlsafe(32)
        self.headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        folder = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        self.key_file = folder / "key"
        if os.name == "nt":
            from .windows import write_secret
            write_secret(self.key_file, key)
        else:
            with os.fdopen(os.open(self.key_file, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as f:
                f.write(key)
        command = _command(metadata, self.port, self.key_file, self.alias)
        self.process = _launch(command, metadata.executable.parent, resources)
        self._conn = None
        self._conn_alias = None
        resources.callback(self._close_conn)
        resources.callback(_stop, self.process)

    def _close_conn(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self._conn_alias = None

    @contextmanager
    def _connect(self, request):
        conn = _open(self.port, self.process, request)
        try:
            yield conn
        finally:
            conn.close()

    def _reuse_conn(self, request):
        conn = self._conn
        if conn is None or conn.sock is None or self._conn_alias != self.alias:
            self._close_conn()
            return None
        if self.process.poll() is not None:
            self._close_conn()
            raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("本机翻译进程已退出。")
        # 空闲持久连接若已收到服务端 FIN 或意外残留字节，须丢弃后重连并重新校验身份。
        if select.select([conn.sock], [], [], 0)[0]:
            self._close_conn()
            return None
        conn.sock.request = request
        return conn

    def _identified(self, conn):
        conn.request("GET", "/props", headers=self.headers)
        with conn.getresponse() as response:
            if response.status == 503:
                return False
            props = json.loads(response.read()) if response.status == 200 else None
            if not isinstance(props, dict) or props.get("model_alias") != self.alias:
                raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("本机翻译进程身份不符。")
            return True

    def ready(self, request):
        while self.process.poll() is None:
            request.check()
            try:
                with self._connect(request) as conn:
                    if self._identified(conn):
                        self.key_file.unlink()
                        return
            except (ConnectionRefusedError, TimeoutError):
                # 模型加载前有一段尚未 bind 的时间。
                request.check()
            time.sleep(0.05)
        raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from _Diagnostic("翻译运行时启动失败，请检查本机兼容性。")

    def stream(self, prompt, request):
        data = json.dumps({
            "prompt": prompt, "stream": True, "cache_prompt": False, "n_predict": 4096,
            "temperature": 0.7, "top_p": 0.6, "top_k": 20, "min_p": 0,
            "repeat_penalty": 1.05, "repeat_last_n": 8192, "seed": 42,
        }).encode()
        conn = self._reuse_conn(request)
        reused = conn is not None
        keep = False
        try:
            while True:
                if conn is None:
                    conn = _open(self.port, self.process, request)
                    self._conn = conn
                    self._conn_alias = None
                    if not self._identified(conn):
                        raise TranslationError("离线翻译服务启动失败，请重试。若反复出现，请重启程序。") from _Diagnostic("本机翻译进程尚未就绪。")
                    self._conn_alias = self.alias
                request.check()
                try:
                    conn.request("POST", "/completion", data, self.headers)
                    response = conn.getresponse()
                except (OSError, HTTPException):
                    self._close_conn()
                    conn = None
                    if reused and self.process.poll() is None:
                        reused = False
                        request.check()
                        continue
                    raise
                break
            with response:
                if response.status != 200:
                    raise TranslationError("离线翻译服务连接中断，请重试。") from _Diagnostic("本机翻译请求失败。")
                for line in _lines(response):
                    request.check()
                    if not line.strip():
                        continue
                    if not line.startswith(b"data:"):
                        break
                    event = json.loads(line[5:])
                    if (not isinstance(event, dict) or type(event.get("stop")) is not bool
                            or not isinstance(event.get("content"), str) or event.get("error")
                            or event.get("truncated") or event.get("reasoning_content")):
                        break
                    if event["content"]:
                        yield event["content"]
                    if event["stop"]:
                        if event.get("stop_type") == "eos" and event.get("truncated") is False:
                            keep = (not response.will_close and _drain_eof(response)
                                    and conn.sock is not None)
                            return
                        break
            raise TranslationError("译文截断或未完整生成，请重试。")
        finally:
            if not keep:
                self._close_conn()

    def stopped(self):
        # 禁用 slots，仅读取无原文的聚合计数。无法确认停止就回收实例。
        end = time.monotonic() + 0.6
        try:
            while time.monotonic() < end:
                with self._connect(None) as conn:
                    conn.request("GET", "/metrics", headers=self.headers)
                    with conn.getresponse() as response:
                        if response.status != 200:
                            return False
                        lines = response.read().splitlines()
                        if (b"llamacpp:requests_processing 0" in lines
                                and b"llamacpp:requests_deferred 0" in lines):
                            return True
                time.sleep(0.01)
        except (OSError, HTTPException, TranslationError):
            return False
        return False
