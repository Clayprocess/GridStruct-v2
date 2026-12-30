"""Teams 的跨进程无障碍调用可能永不返回。只隔离这类窗口，避免占满吸附线程名额。"""

from multiprocessing import get_context
from time import monotonic


def _serve(pipe):
    from dpi import initialize_dpi_awareness
    initialize_dpi_awareness()
    from .snap import _Accessibility

    def first_parent(rects):
        pipe.send((rects, True))

    provider = _Accessibility()
    try:
        with pipe:
            while True:
                action, args = pipe.recv()
                if action == "warm":
                    pipe.send(provider.warm(*args))
                elif action == "hit":
                    rects = provider.hit_path(*args)
                    pipe.send((rects, provider.control, provider.weak, provider.siblings, provider.has_parents))
                else:
                    pipe.send((provider.ancestors(pipe.poll, first_parent), False))
    except (EOFError, OSError):
        # 对端退出或 COM 失效。下一次请求会从新进程重建无障碍树。
        return
    finally:
        provider.close()


class TeamsProbe:
    """由吸附线程独占管道；Qt 线程只发停止通知，不等待进程退出。"""

    cells = ()
    one_off = True  # 启动进程和 WebView2 建树可能超过慢窗口阈值，另有硬超时。

    def __init__(self, stopped):
        self._stopped = stopped
        self._process = None

    def _start(self):
        context = get_context("spawn")
        self._pipe, child = context.Pipe()
        process = context.Process(target=_serve, args=(child,), daemon=True)
        try:
            process.start()
            self._process = process
        except OSError:
            self._pipe.close()
            raise
        finally:
            child.close()

    def warm(self, hwnd, cursor):
        self._query("warm", hwnd, cursor)

    def hit_path(self, hwnd, x, y):
        result = self._query("hit", hwnd, x, y)
        rects, self.control, self.weak, self.siblings, self.has_parents = result or ([], None, False, (), False)
        return rects

    def ancestors(self, interrupted, first_parent=None):
        # 回退到 MSAA 时仍可滚轮选父级。补链沿用点命中的截止时间。
        if self._process is not None and not interrupted():
            return self._query("ancestors", first_parent=first_parent)

    def _query(self, action, *args, first_parent=None):
        if self._process is None:
            self._start()
        if action != "ancestors":
            self._deadline = monotonic() + 1.5
        try:
            self._pipe.send((action, args))
            while not self._stopped() and monotonic() < self._deadline:
                if self._pipe.poll(.025):
                    result = self._pipe.recv()
                    if action != "ancestors":
                        return result
                    rects, more = result
                    if not more:
                        return rects
                    if first_parent:
                        first_parent(rects)
        except (EOFError, OSError) as error:
            print(f"[GridStruct-V2] Teams 无障碍查询进程已退出：{error}", flush=True)
        self.close()

    def close(self):
        if self._process is not None:
            self._pipe.close()
            self._process.join(.05)
            if self._process.is_alive():
                self._process.kill()
                self._process.join()
            self._process.close()
            self._process = None
