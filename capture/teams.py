"""Teams 的跨进程无障碍调用可能永不返回。只隔离这类窗口，避免占满吸附线程名额。"""

from multiprocessing import get_context
import sys
from time import monotonic

_CANCEL_GRACE_S = 0.1
_STARTUP_TIMEOUT_S = 5.0


def _load_accessibility():
    # 生产子进程走无 Qt 的纯 Win32/COM 模块；仅当测试已加载并打桩 capture.snap 时沿用之。
    snap = sys.modules.get("capture.snap")
    if snap is not None:
        return snap._Accessibility
    from ._accessibility import _Accessibility
    return _Accessibility


def _restore_rects(value):
    from ._accessibility import _Rect
    if isinstance(value, _Rect):
        from PySide6.QtCore import QRect
        return QRect(*value.getRect())
    if isinstance(value, list):
        if value and isinstance(value[0], _Rect):
            from PySide6.QtCore import QRect
            return [QRect(*r.getRect()) if isinstance(r, _Rect) else r for r in value]
        return value
    if isinstance(value, tuple):
        if value and isinstance(value[0], _Rect):
            from PySide6.QtCore import QRect
            return tuple(QRect(*r.getRect()) if isinstance(r, _Rect) else r for r in value)
        return value
    return value


def _serve(pipe):
    from dpi import initialize_dpi_awareness
    initialize_dpi_awareness()
    accessibility_cls = _load_accessibility()

    provider = accessibility_cls()
    provider.interrupted = pipe.poll
    try:
        with pipe:
            pipe.send((0, "ready"))
            while True:
                req_id, action, args = pipe.recv()
                if action == "cancel":
                    continue
                if action == "warm":
                    pipe.send((req_id, provider.warm(*args)))
                elif action == "hit":
                    rects = provider.hit_path(*args)
                    pipe.send((req_id, (rects, provider.control, provider.weak,
                                        provider.siblings, provider.has_parents)))
                else:
                    def first_parent(rects, _req_id=req_id):
                        pipe.send((_req_id, (rects, True)))

                    pipe.send((req_id, (provider.ancestors(pipe.poll, first_parent), False)))
    except (EOFError, OSError):
        # 对端退出或 COM 失效。下一次请求会从新进程重建无障碍树。
        return
    finally:
        provider.close()


class TeamsProbe:
    """由吸附线程独占管道；Qt 线程只发停止通知，不等待进程退出。"""

    cells = ()
    one_off = True  # 启动进程和 WebView2 建树可能超过慢窗口阈值，另有硬超时。

    def __init__(self, stopped, *, hard_stop=None):
        self._stopped = stopped
        self._hard_stop = hard_stop
        self._process = None
        self._ready = False
        self._req_id = 0

    def _start(self):
        context = get_context("spawn")
        self._pipe, child = context.Pipe()
        process = context.Process(target=_serve, args=(child,), daemon=True)
        try:
            process.start()
            self._process = process
            self._ready = False
        except OSError:
            self._pipe.close()
            raise
        finally:
            child.close()

    def _wait_ready(self, is_stopped, is_hard_stop):
        # Windows 首次 spawn 子进程的时间不计入单次查询 1.5s 超时，但随时响应停止/切换。
        deadline = monotonic() + _STARTUP_TIMEOUT_S
        while not self._ready:
            if is_hard_stop() or is_stopped() or monotonic() >= deadline:
                return False
            if self._pipe.poll(.005):
                reply_id, payload = self._pipe.recv()
                if reply_id == 0 and payload == "ready":
                    self._ready = True
        return True

    def warm(self, hwnd, cursor):
        self._query("warm", hwnd, cursor)

    def hit_path(self, hwnd, x, y):
        result = self._query("hit", hwnd, x, y)
        rects, control, self.weak, siblings, self.has_parents = result or ([], None, False, (), False)
        self.control = _restore_rects(control)
        self.siblings = _restore_rects(siblings)
        return _restore_rects(rects)

    def ancestors(self, interrupted, first_parent=None):
        # 回退到 MSAA 时仍可滚轮选父级。补链沿用点命中的截止时间。
        if self._process is not None and not interrupted():
            return self._query("ancestors", first_parent=first_parent, stopped=interrupted)

    def _query(self, action, *args, first_parent=None, stopped=None):
        is_stopped = (lambda: self._stopped() or stopped()) if stopped else self._stopped
        is_hard_stop = self._hard_stop or (lambda: False)
        if self._process is None:
            self._start()
        try:
            if not self._ready and not self._wait_ready(is_stopped, is_hard_stop):
                self.close(force=True)
                return None
            if action != "ancestors":
                self._deadline = monotonic() + 1.5
            self._req_id += 1
            req_id = self._req_id
            self._pipe.send((req_id, action, args))
            while not is_stopped() and not is_hard_stop() and monotonic() < self._deadline:
                if self._pipe.poll(.005):
                    reply_id, result = self._pipe.recv()
                    if reply_id != req_id:
                        continue
                    if action != "ancestors":
                        return result
                    rects, more = result
                    if not more:
                        return _restore_rects(rects)
                    if first_parent:
                        first_parent(_restore_rects(rects))
            # 会话退出或跨应用切换时不再等待宽限，立即强杀挂起子进程。
            if is_stopped() and not is_hard_stop():
                # 仅同窗口/同会话的移动取消先发协作取消并给短宽限排空过期回包以复用暖进程。
                self._pipe.send((req_id, "cancel", ()))
                grace = min(self._deadline, monotonic() + _CANCEL_GRACE_S)
                while not is_hard_stop() and monotonic() < grace:
                    remaining = grace - monotonic()
                    if remaining <= 0:
                        break
                    if self._pipe.poll(min(.005, remaining)):
                        reply_id, result = self._pipe.recv()
                        if reply_id != req_id:
                            continue
                        if action != "ancestors" or not result[1]:
                            return None
        except (EOFError, OSError) as error:
            print(f"[GridStruct-V2] Teams 无障碍查询进程已退出：{error}", flush=True)
        self.close(force=True)

    def close(self, *, force=False):
        if self._process is not None:
            self._pipe.close()
            if not force:
                self._process.join(.05)
            if self._process.is_alive():
                self._process.kill()
                self._process.join()
            self._process.close()
            self._process = None
            self._ready = False
