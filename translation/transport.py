"""仅用于离线包的 HTTPS 传输。单次下载会话内复用共享 SSLContext 与干净的 206 长连接。"""

from base64 import b64encode
from concurrent.futures import Future, wait
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import errno
from http.client import BadStatusLine, HTTPSConnection, HTTPResponse, RemoteDisconnected
import io
import select
import socket
import ssl
from threading import Lock, Thread
from time import monotonic
from urllib import request
from urllib.parse import unquote, urlsplit

from .package import TranslationCancelled, TranslationError

_HEADER_TIMEOUT = 20
_SESSION = ContextVar("_transport_session", default=None)


def check(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消下载。")


def mark_reusable(response):
    """仅在调用方完成 206 校验并读尽正文后标记，允许归还当前长连接。"""
    response._reusable = True


def _close_pair(channel, connection):
    try:
        connection.close()
    finally:
        channel.close()


class Session:
    """单次传输内复用一个系统证书库 SSLContext 与按主机分组的 HTTP/1.1 长连接池。"""

    def __init__(self):
        self.context = ssl.create_default_context()
        self._lock = Lock()
        self._idle = {}
        self._closed = False
        self._token = None

    def acquire(self, host):
        with self._lock:
            pool = self._idle.get(host)
            if pool:
                return pool.pop()
        return None

    def release(self, host, channel, connection):
        with self._lock:
            if self._closed or connection.sock is None:
                close = True
            else:
                self._idle.setdefault(host, []).append((channel, connection))
                close = False
        if close:
            _close_pair(channel, connection)

    @contextmanager
    def bind(self):
        token = _SESSION.set(self)
        try:
            yield self
        finally:
            _SESSION.reset(token)

    def close(self):
        with self._lock:
            self._closed = True
            pairs = [pair for pool in self._idle.values() for pair in pool]
            self._idle.clear()
        for channel, connection in pairs:
            _close_pair(channel, connection)

    def __enter__(self):
        self._token = _SESSION.set(self)
        return self

    def __exit__(self, *args):
        _SESSION.reset(self._token)
        self._token = None
        self.close()


def _resolve(host, cancel, context=None):
    proxies = request.getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    endpoint = host, 443
    tunnel = None
    if proxy and not request.proxy_bypass(host):
        parsed = urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if parsed.scheme != "http":
            raise TranslationError("当前代理不支持直接下载，请改用「导入本地 ZIP」。") from ValueError("不支持 HTTPS 或其他非 HTTP 代理。")
        if not parsed.hostname:
            raise TranslationError("代理地址无效，请检查系统代理设置。")
        endpoint = parsed.hostname, parsed.port or 80
        tunnel = f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
        if parsed.username is not None:
            credentials = unquote(parsed.username) + ":" + unquote(parsed.password or "")
            tunnel += "Proxy-Authorization: Basic " + b64encode(credentials.encode()).decode() + "\r\n"
        tunnel = (tunnel + "\r\n").encode("ascii")
    check(cancel)
    addresses = socket.getaddrinfo(*endpoint, type=socket.SOCK_STREAM)
    check(cancel)
    return addresses, tunnel, context if context is not None else ssl.create_default_context()


class _Channel:
    """在 HTTP 缓冲层下轮询，短暂停顿不会丢失已读的半行或分块头。"""

    def __init__(self, deadline, timeout, cancel):
        self.deadline = deadline
        self.timeout = timeout
        self.cancel = cancel
        self.body = False
        self.sock = None

    def interval(self):
        check(self.cancel)
        left = self.deadline - monotonic()
        if left <= 0:
            raise TimeoutError
        return min(.05, left)

    def resolve(self, host, context=None):
        # 系统解析没有可移植的取消接口。后台只解析，永远不持锁、不建连、不操作缓存。
        result = Future()

        def run():
            try:
                result.set_result(_resolve(host, self.cancel, context))
            except Exception as exc:
                result.set_exception(exc)

        Thread(target=run, daemon=True).start()
        while not result.done():
            wait([result], timeout=self.interval())
        self.interval()
        return result.result()

    def wait(self, writing):
        while True:
            read, write, error = select.select([] if writing else [self.sock],
                                                [self.sock] if writing else [], [self.sock],
                                                self.interval())
            if read or write or error:
                self.interval()
                return

    def connect(self, addresses):
        pending = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR}
        if hasattr(errno, "WSAEWOULDBLOCK"):
            pending.add(errno.WSAEWOULDBLOCK)
        failure = OSError("无法连接下载源")
        for family, kind, proto, _, addr in addresses:
            self.interval()
            try:
                with ExitStack() as attempt:
                    self.sock = attempt.enter_context(socket.socket(family, kind, proto))
                    self.sock.setblocking(False)
                    status = self.sock.connect_ex(addr)
                    if status in pending:
                        self.wait(True)
                        status = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if not status:
                        attempt.pop_all()
                        return
                    failure = OSError(status, "无法连接下载源")
            except OSError as exc:
                failure = exc
        raise failure

    def perform(self, operation, writing=False):
        while True:
            self.interval()
            try:
                return operation()
            except ssl.SSLWantReadError:
                self.wait(False)
            except ssl.SSLWantWriteError:
                self.wait(True)
            except BlockingIOError:
                self.wait(writing)

    def sendall(self, data):
        while data:
            sent = self.perform(lambda: self.sock.send(data), writing=True)
            if not sent:
                raise ConnectionError
            data = data[sent:]

    def makefile(self, mode):
        raw = self.sock.makefile(mode, buffering=0)

        def readinto(buffer):
            if self.body:
                self.deadline = monotonic() + self.timeout
            return self.perform(lambda: self.sock.recv_into(buffer))

        raw.readinto = readinto
        return io.BufferedReader(raw)

    def close(self):
        # HTTP/1.0 或 Connection: close 响应在 getresponse() 时即会调用 close()，
        # 此时 socket 仍由 makefile 的 _io_refs 保活供后续读取，不能把 self.sock 置空。
        if self.sock is not None:
            self.sock.close()


def _tls(context, sock, host):
    return context.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)


def _open(host, deadline, timeout, cancel, session):
    channel = _Channel(deadline, timeout, cancel)
    addresses, tunnel, context = channel.resolve(host, session.context if session is not None else None)
    try:
        channel.connect(addresses)
        if tunnel:
            channel.sendall(tunnel)
            with HTTPResponse(channel, method="CONNECT") as response:
                response.begin()
                if response.status == 407:
                    raise TranslationError("代理需要身份认证，请检查系统代理设置或改用「导入本地 ZIP」。")
                if 500 <= response.status < 600:
                    raise ConnectionError(f"无法建立代理隧道（HTTP {response.status}）。")
                if response.status != 200:
                    raise TranslationError("无法通过代理下载，请检查代理设置或改用「导入本地 ZIP」。") from ValueError(f"无法建立代理隧道（HTTP {response.status}）。")
        channel.sock = _tls(context, channel.sock, host)
        channel.perform(channel.sock.do_handshake)
        connection = HTTPSConnection(host, context=context)
        connection.auto_open = False
        connection.sock = channel
        return channel, connection
    except BaseException:
        channel.close()
        raise


@contextmanager
def get(target, headers, deadline, timeout, cancel):
    host = target.hostname
    session = _SESSION.get()
    path = target.path or "/"
    if target.query:
        path += "?" + target.query
    req_headers = {**headers, "Connection": "keep-alive"} if session is not None else headers

    channel = connection = response = None
    pooled = False
    try:
        for attempt in range(2):
            reused = False
            pair = session.acquire(host) if (session is not None and attempt == 0) else None
            if pair is not None:
                channel, connection = pair
                channel.deadline = deadline
                channel.timeout = timeout
                channel.cancel = cancel
                channel.body = False
                reused = True
            else:
                channel, connection = _open(host, deadline, timeout, cancel, session)
            try:
                connection.request("GET", path, headers=req_headers)
                # 握手和代理扫描各自计时；响应头不能靠逐字节发送无限延长，正文则按单次读取计时。
                channel.deadline = monotonic() + _HEADER_TIMEOUT
                response = connection.getresponse()
                channel.interval()
                channel.body = True
                break
            except (RemoteDisconnected, BadStatusLine, ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
                _close_pair(channel, connection)
                channel = connection = None
                if reused and attempt == 0:
                    check(cancel)
                    continue
                raise
            except BaseException:
                _close_pair(channel, connection)
                channel = connection = None
                raise

        reusable = False
        with response:
            yield response
            # 必须在退出 with 关闭 response 之前确认正文已读尽且调用方校验通过。
            reusable = (
                session is not None
                and getattr(response, "_reusable", False)
                and response.status == 206
                and response.isclosed()
                and response.length == 0
                and not response.will_close
                and not response.chunked
            )
        if reusable:
            session.release(host, channel, connection)
            pooled = True
    finally:
        if not pooled and connection is not None:
            _close_pair(channel, connection)
        elif not pooled and channel is not None:
            channel.close()
