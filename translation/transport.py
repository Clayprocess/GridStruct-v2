"""仅用于离线包的 HTTPS 传输。每次重定向重新选择代理，连接不复用。"""

from base64 import b64encode
from concurrent.futures import Future, wait
from contextlib import ExitStack, contextmanager
import errno
from http.client import HTTPSConnection, HTTPResponse
import io
import select
import socket
import ssl
from threading import Thread
from time import monotonic
from urllib import request
from urllib.parse import unquote, urlsplit

from .package import TranslationCancelled, TranslationError

_HEADER_TIMEOUT = 20


def check(cancel):
    if cancel and cancel():
        raise TranslationCancelled("已取消下载。")


def _resolve(host, cancel):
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
    context = ssl.create_default_context()
    return addresses, tunnel, context


class _Channel:
    """在 HTTP 缓冲层下轮询，短暂停顿不会丢失已读的半行或分块头。"""

    def __init__(self, deadline, timeout, cancel):
        self.deadline = deadline
        self.timeout = timeout
        self.cancel = cancel
        self.body = False

    def interval(self):
        check(self.cancel)
        left = self.deadline - monotonic()
        if left <= 0:
            raise TimeoutError
        return min(.05, left)

    def resolve(self, host):
        # 系统解析没有可移植的取消接口。后台只解析，永远不持锁、不建连、不操作缓存。
        result = Future()

        def run():
            try:
                result.set_result(_resolve(host, self.cancel))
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
        self.sock.close()


def _tls(context, sock, host):
    return context.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)


@contextmanager
def get(target, headers, deadline, timeout, cancel):
    host = target.hostname
    channel = _Channel(deadline, timeout, cancel)
    addresses, tunnel, context = channel.resolve(host)
    with ExitStack() as stack:
        channel.connect(addresses)
        stack.callback(channel.close)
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
        stack.callback(connection.close)
        path = target.path or "/"
        if target.query:
            path += "?" + target.query
        connection.request("GET", path, headers=headers)
        # 握手和代理扫描各自计时；响应头不能靠逐字节发送无限延长，正文则按单次读取计时。
        channel.deadline = monotonic() + _HEADER_TIMEOUT
        with connection.getresponse() as response:
            channel.interval()
            channel.body = True
            yield response
