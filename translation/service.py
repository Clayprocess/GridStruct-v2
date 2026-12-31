"""同步工作线程接口。只向客户端发送可展示的增量。"""

from contextlib import ExitStack
from http.client import HTTPException
import re
from threading import Condition, Event, Lock, Thread, current_thread
from time import monotonic

from . import package
from .package import TranslationCancelled, TranslationError
from .server import Server, _stop

_THINK_RE = re.compile(r"</?think\b", re.I)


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
        raise TranslationError("选中内容过长，请分段翻译。") from ValueError("文字超过模型上下文预算，请选择较短片段。")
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

    def check(self):
        if self.release.is_set() or self.cancel is not None and self.cancel.is_set():
            raise TranslationCancelled("已取消翻译。")
        now = monotonic()
        if now >= self.deadline:
            raise TranslationError("离线翻译响应超时，请重试。") from ValueError("本机翻译总时长超时。")
        if now >= self.progress_deadline:
            raise TranslationError("离线翻译响应超时，请重试。") from ValueError(f"本机翻译{self.stage}超时。")

    def remaining(self):
        self.check()
        return max(0, min(self.deadline, self.progress_deadline) - monotonic())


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
        self._admission = Lock()
        self._releasing = 0
        self._generation = 0
        self._active = None
        self._foreground = None
        self._server = None
        self._watch_done = None
        self._resources = ExitStack()
        self._idle_until = 0

    def _drop(self):
        server, watch_done = self._server, self._watch_done
        self._watch_done = None
        try:
            # 先停止子进程并等退出监听结束，避免关闭 Windows 进程句柄时与 wait() 并发。
            if server is not None and watch_done is not None:
                _stop(server.process)
                watch_done.wait()
        finally:
            try:
                self._resources.close()
            finally:
                self._server = None

    def _watch_exit(self, server, exited):
        # 阻塞等待子进程退出，替代 250ms 轮询；空闲期间崩溃可立即唤醒释放安装锁。
        try:
            server.process.wait()
        finally:
            exited.set()
        with self._state:
            if self._server is server:
                self._state.notify_all()

    def _monitor(self, server):
        with self._state:
            while self._server is server:
                if self._active or self._foreground:
                    self._state.wait()
                    continue
                left = self._idle_until - monotonic()
                if left <= 0 or server.process.poll() is not None:
                    self._drop()
                    return
                self._state.wait(left)

    def release(self):
        # 清理子进程时会长时间占用状态锁，入场检查不能在这把锁外排队等到释放结束。
        with self._admission:
            self._releasing += 1
            self._generation += 1
        try:
            with self._state:
                if self._foreground:
                    self._foreground.release.set()
                if self._active:
                    self._active.release.set()
                    if self._active.owner is current_thread():
                        raise TranslationCancelled("已取消翻译。")
                # 预热可能已经退出，等待中的前台还没重新取得锁、归还名额。
                if self._active or self._foreground:
                    self._state.notify_all()
                    self._state.wait_for(lambda: self._active is None and self._foreground is None)
                self._drop()
                self._state.notify_all()
        finally:
            with self._admission:
                self._releasing -= 1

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
        exited = Event()
        with self._state:
            self._server = server
            self._watch_done = exited
        Thread(target=self._watch_exit, args=(server, exited), daemon=True).start()
        Thread(target=self._monitor, args=(server,), daemon=True).start()
        return server

    def translate(self, text, source, target, cancel=None, *, on_delta=None, on_stage=None):
        return self._run(cancel, (text, source, target), on_delta, on_stage)

    def warmup(self, cancel=None):
        self._run(cancel)

    def _run(self, cancel, translation=None, on_delta=None, on_stage=None):
        with self._admission:
            generation = self._generation
            releasing = self._releasing
        request = _Request(cancel, self.timeout)
        if releasing:
            if translation:
                raise TranslationError("翻译服务正忙，请稍后重试。")
            return
        with self._state:
            # 请求在两次取锁之间也可能跨过整个释放过程。
            with self._admission:
                blocked = generation != self._generation
            if translation:
                if blocked or self._foreground:
                    raise TranslationError("翻译服务正忙，请稍后重试。")
                # 等预热期间即占用唯一前台名额，取消等待不能回收预热持有的资源。
                self._foreground = request
                try:
                    while self._active:
                        self._state.wait(min(.05, request.remaining()))
                    request.check()
                    self._active = request
                finally:
                    if self._active is not request:
                        self._foreground = None
                        self._state.notify_all()
            elif blocked or self._active or self._foreground:
                return
            else:
                self._active = request
            server = self._server
        on_stage = on_stage or (lambda stage: None)
        generating = False
        try:
            request.check()
            if translation:
                text, source, target = translation
                prompt = prompt_for(text, source, target)
            if server and server.process.poll() is not None:
                with self._state:
                    self._drop()
                    server = None
            if not server:
                server = self._start(request, on_stage)
            request.check()
            if not translation:
                return
            on_stage("translating")
            request.check()
            request.stage = "首字"
            request.progress_deadline = monotonic() + self.first_timeout
            generating = True
            sent = 0
            result = ""
            for delta in server.stream(prompt, request):
                request.check()
                # 一次请求对应一段。首尾空白与完稿同样去掉，避免选中的文字在收尾时移位。
                piece = delta if result else delta.lstrip()
                tail = result[-16:]
                result += piece
                if piece and ("<" in piece or "<" in tail) and _THINK_RE.search(tail + piece):
                    raise TranslationError("翻译结果异常，已自动停止，请重试。") from ValueError("模型返回了思考块，翻译已停止。")
                request.stage = "生成停滞"
                request.progress_deadline = monotonic() + self.stall_timeout
                if on_delta:
                    # 标签可能按字符拆包。留住末尾尚未判明的前缀，普通小于号在下一包补发。
                    end = len(result)
                    start = result.rfind("<", sent)
                    if start >= 0:
                        suffix = result[start:].lower()
                        if "<think>".startswith(suffix) or "</think>".startswith(suffix):
                            end = start
                    # 末尾空白仍留在 result 中，等下个非空白字符到来才能确定它属于正文。
                    chunk = result[sent:end].rstrip()
                    if chunk:
                        on_delta(chunk)
                        sent += len(chunk)
            generating = False
            request.check()
            result = result.rstrip()
            if on_delta and sent < len(result):
                on_delta(result[sent:])
            if not result:
                raise TranslationError("未能生成译文，请重试。") from ValueError("模型未生成译文。")
            request.check()
            return result
        except (OSError, HTTPException, ValueError) as exc:
            request.check()
            if server is None:
                raise TranslationError("离线翻译启动失败，请在设置中重新导入离线翻译包。") from exc
            raise TranslationError("离线翻译服务连接中断，请重试。") from exc
        except TranslationError:
            request.check()
            raise
        finally:
            # 断流后核实推理已停可能需要几百毫秒，此时新请求仍要立即报忙。
            reusable = server and server.process.poll() is None
            if reusable and generating and not request.release.is_set():
                reusable = server.stopped()
            with self._state:
                try:
                    if not reusable or request.release.is_set():
                        self._drop()
                    self._idle_until = monotonic() + self.idle_seconds
                finally:
                    self._active = None
                    if translation:
                        self._foreground = None
                    self._state.notify_all()
