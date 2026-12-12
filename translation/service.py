"""同步工作线程接口。增量仅供预览，只有正常返回值可复制。"""

from contextlib import ExitStack
from http.client import HTTPException
import re
import socket
from threading import Condition, Event, Thread, current_thread
from time import monotonic

from . import package
from .integrity import integrity_warning
from .package import TranslationCancelled, TranslationError
from .server import Server


def prompt_for(text, source, target):
    if (source, target) not in (("en", "zh"), ("zh", "en")):
        raise TranslationError("仅支持中译英或英译中。")
    if not isinstance(text, str) or not text.strip():
        raise TranslationError("没有可翻译的文字。")
    if len(text) > 3000:
        raise TranslationError("文字超过 3000 字，请选择较短片段。")
    language = "英语" if target == "en" else "中文"
    prompt = f"将以下文本翻译为{language}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
    if len(prompt.encode("utf-8")) > 3800:
        raise TranslationError("文字超过模型上下文预算，请选择较短片段。")
    # PR1 固定模板在单轮、无 system 消息时的渲染结果。
    return f"<｜hy_begin▁of▁sentence｜><｜hy_User｜>{prompt}<｜hy_Assistant｜>"


class _Request:
    def __init__(self, cancel, timeout):
        self.owner = current_thread()
        self.cancel = cancel
        self.deadline = monotonic() + timeout
        self.progress_deadline = self.deadline
        self.stage = "总时长"
        self.release = Event()
        self.done = Event()
        self.connection = None

    def failure(self):
        if self.release.is_set() or self.cancel is not None and self.cancel.is_set():
            return TranslationCancelled("已取消翻译。")
        now = monotonic()
        if now >= self.deadline:
            return TranslationError("本机翻译总时长超时。")
        if now >= self.progress_deadline:
            return TranslationError(f"本机翻译{self.stage}超时。")

    def check(self):
        if error := self.failure():
            raise error

    def interrupt_io(self):
        # HTTPResponse 持有 makefile，单独 close HTTPConnection 无法唤醒阻塞读取。
        while not self.done.wait(0.025):
            if self.failure():
                stream = self.connection
                if stream is not None:
                    try:
                        stream.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        return  # 请求线程已关闭这个连接。
                return


class TranslationService:
    """host 独占一个服务。回调在调用线程同步执行，应只转交只读事件。"""

    def __init__(self, data_dir=None, *, idle_seconds=300, timeout=300,
                 first_timeout=90, stall_timeout=30):
        self.data_dir = data_dir
        self.idle_seconds = idle_seconds
        self.timeout = timeout
        self.first_timeout = first_timeout
        self.stall_timeout = stall_timeout
        self._state = Condition()
        self._active = None
        self._server = None
        self._resources = ExitStack()
        self._idle_until = 0

    def _drop(self):
        try:
            self._resources.close()
        finally:
            self._server = None

    def _monitor(self, server):
        # 空闲时子进程也可能崩溃，不能等下次使用才归还租约。
        with self._state:
            while self._server is server:
                if self._active:
                    self._state.wait()
                    continue
                left = self._idle_until - monotonic()
                if left <= 0 or server.process.poll() is not None:
                    self._drop()
                    return
                self._state.wait(min(left, 0.25))

    def release(self):
        with self._state:
            request = self._active
            if request:
                request.release.set()
                if request.owner is not current_thread():
                    self._state.wait_for(lambda: self._active is not request)
            else:
                self._drop()
                self._state.notify_all()

    shutdown = release

    def _start(self, request, on_stage):
        on_stage("verifying")
        request.check()
        metadata = self._resources.enter_context(package.use_install(self.data_dir, request.check))
        request.check()
        on_stage("loading")
        request.check()
        server = Server(metadata, self._resources)
        server.ready(request)
        self._server = server
        Thread(target=self._monitor, args=(server,), daemon=True).start()

    def translate(self, text, source, target, cancel=None, *, on_delta=None, on_stage=None):
        request = _Request(cancel, self.timeout)
        with self._state:
            if self._active:
                raise TranslationError("翻译服务正忙，请稍后重试。")
            self._active = request
        on_stage = on_stage or (lambda stage: None)
        watchdog = Thread(target=request.interrupt_io, daemon=True)
        watchdog.start()
        generating = False
        try:
            request.check()
            prompt = prompt_for(text, source, target)
            if self._server and self._server.process.poll() is not None:
                self._drop()
            if not self._server:
                self._start(request, on_stage)
            request.check()
            on_stage("translating")
            request.check()
            request.stage = "首字"
            request.progress_deadline = monotonic() + self.first_timeout
            generating = True
            result = ""
            for delta in self._server.stream(prompt, request):
                request.check()
                result += delta
                if re.search(r"</?think\b", result, re.I):
                    raise TranslationError("译文包含思考块，已禁止复制。")
                request.stage = "生成停滞"
                request.progress_deadline = monotonic() + self.stall_timeout
                if on_delta:
                    on_delta(delta)
            generating = False
            request.check()
            result = result.strip()
            if not result:
                raise TranslationError("模型未生成译文。")
            if warning := integrity_warning(text, result):
                raise TranslationError(warning)
            request.check()
            return result
        except (OSError, HTTPException, ValueError) as exc:
            request.check()
            raise TranslationError("本机翻译连接中断或响应无效，请重试。") from exc
        except TranslationError:
            request.check()
            raise
        finally:
            request.done.set()
            watchdog.join()
            # 断流后核实推理已停可能需要几百毫秒，此时新请求仍要立即报忙。
            reusable = self._server and self._server.process.poll() is None
            if reusable and generating and not request.release.is_set():
                reusable = self._server.stopped()
            with self._state:
                try:
                    if not reusable or request.release.is_set():
                        self._drop()
                    self._idle_until = monotonic() + self.idle_seconds
                finally:
                    self._active = None
                    self._state.notify_all()
