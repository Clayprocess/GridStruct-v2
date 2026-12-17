"""托盘划词入口。阻塞的第三方 UIA 调用由独立进程承载，主线程只轮询结果。"""

from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
import os
import sys
from threading import Event
from time import monotonic

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, Slot
from PySide6.QtWidgets import QWidget

from styles import tokens as T
from tray import parse_hotkey
from ui import ask_confirmation, show_message, show_toast

from . import clipboard, uia
from .badge import SelectionBadge
from .card import SelectionCard, _anchor
from .gesture import Monitor, spans_lines


class _SelectionMonitor(Monitor):
    def input(self, event, point, time):
        if self.controller.copy_job:
            # 鼠标点击可能是退出操作。保留首个点击的消息时间，按键始终算打断。
            click = event in ("down", "up")
            self.controller.interrupt((time or clipboard._last_input()) if click else None)
        elif self is self.controller.monitor:
            super().input(event, point, time)
        elif self is self.controller.copy_guard:
            self.controller.interrupt()


class SelectionController(QObject):
    def __init__(self, app, available=lambda: True):
        super().__init__(app)
        self.available = available
        self.monitor = None
        self.badge = None
        self._badge_hint = "划词翻译"
        self._hotkey_vk = None
        self.points = None
        self.clipboard = False
        self.copy_window = None
        self.copy_job = None
        self.copy_guard = None
        self.copy_input = Event()
        self._pending_ack = None
        self._quit_after_copy = False
        self._recovering = False
        self._hint_until = 0
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.copy_timer = QTimer(self, interval=10)
        self.copy_timer.timeout.connect(self._check_copy)
        self.card = None
        self.worker = None
        self.waiting_ready = False
        self.timer = QTimer(self, interval=10)
        self.timer.timeout.connect(self._poll)
        self.reaper = QTimer(self, interval=10)
        self.reaper.timeout.connect(self._reap)
        app.aboutToQuit.connect(self.shutdown)

    def configure(self, auto, fallback):
        if (bool(self.monitor), self.clipboard) == (auto, fallback):
            return
        self.dismiss()
        if auto and not self.monitor:
            self._stop_guard()
            monitor = _SelectionMonitor(self)
            if monitor.start():
                self.monitor = monitor
            else:
                monitor.deleteLater()
                return "未能开启划词翻译图标，请稍后重试。"
        elif self.monitor and not auto:
            if not self.monitor.stop():
                return "未能关闭划词翻译图标，请重启程序后再试。"
            self.monitor = None
        self.clipboard = fallback

    @Slot(str, str)
    def update_hotkey(self, name, shortcut):
        if name == "selection":
            self._hotkey_vk = parse_hotkey(shortcut)[1] if shortcut else None
            self._badge_hint = f"划词翻译 ({shortcut})" if shortcut else "划词翻译"
            if self.badge:
                self.badge.setToolTip(self._badge_hint)

    def over_badge(self, point):
        _, rect = _anchor((*point, 1, 1))
        return self.badge.geometry().contains(rect.center())

    def interrupt(self, click_time=None):
        if self.badge and self.badge.selection:
            self.badge.dismiss()
        if self.timer.isActive() and (self.points or self.manual):
            self._cancel_request()
        if self.copy_job:
            if not self.copy_input.is_set() or click_time is None:
                self._click_time = click_time
            self.copy_input.set()
            self.cancel_copy.set()

    def _start_guard(self):
        if self.monitor or self.copy_guard:
            return True
        guard = _SelectionMonitor(self)
        if not guard.start():
            guard.deleteLater()
            return False
        self.copy_guard = guard
        return True

    def _stop_guard(self):
        if self.copy_guard:
            self.copy_guard.stop()
            self.copy_guard = None

    def probe(self, hwnd, points):
        if self.monitor and self.available() and uia.foreground() == hwnd:
            self.trigger(points)

    def prepare(self):
        # 托盘启动时预建一条私有管道，空闲时子进程阻塞等待，不获取焦点或选区。
        if self.worker:
            return
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        self.worker = context.Process(target=uia.serve, args=(child,), daemon=True)
        try:
            self.worker.start()
            self.waiting_ready = True
        except OSError:
            self.pipe.close()
            self.worker = None
        finally:
            child.close()

    def trigger(self, points=None, *, hotkey=False):
        if self.copy_job or self._recovering:
            return
        if self.timer.isActive() and not (hotkey and self.points):
            return
        # 兼容不支持 MOD_NOREPEAT 的系统。焦点在卡内时不能用它的选区覆盖原始任务。
        if self.card and self.card.isVisible() and self.card.isActiveWindow():
            return
        if not points:
            self.dismiss()
        self.hwnd = uia.foreground()
        self.points = points
        self.manual = hotkey and points is None
        self.renderer = uia.web_focus(self.hwnd) if hotkey or points else None
        self.startup_focus = self.renderer
        self.allow_copy = (self.manual or points is not None) and self.clipboard
        if self.manual and (not self.worker or self.waiting_ready or self.renderer):
            # 未启用自动圆标时也要监听启动期间的输入，不能对后来切换的控件复制。
            if not self._start_guard():
                self._hint("无法确认取词期间的输入，请稍后重试。")
                return
            if not self.renderer:
                self.startup_focus = uia.focused_window(self.hwnd)
        monitor = self.monitor or self.copy_guard
        if hotkey and monitor:
            monitor.expect_hotkey(self._hotkey_vk)
        self.prepare()
        if not self.worker:
            self._stop_guard()
            self._hint("取词服务未能启动，请稍后重试。")
            return
        self.timer.start()
        if self.waiting_ready:
            self.deadline = monotonic() + 2.5
        else:
            self._request()

    def _request(self):
        # 跨段可能逐个读取多个 UIA 范围，快捷键和普通双击保持原有响应时限。
        timeout = .28 if not self.points else .90 if spans_lines(self.points) else .48
        if self.renderer:
            # 与截图吸附的 WebView2 查询同限，等待首次建树时仍可由新输入打断。
            timeout = 1.5
        self.deadline = monotonic() + timeout
        try:
            self.pipe.send((self.hwnd, self.deadline, dict(
                points=self.points, clipboard=self.allow_copy, app_pid=os.getpid(), renderer=self.renderer)))
        except OSError:
            self._reader_failed()

    def _reader_failed(self):
        self._retire()
        self._hint("取词服务暂未响应，请稍后重试。")

    def _poll(self):
        if not self.timer.isActive():
            return
        watch_focus = self.renderer or self.waiting_ready and self.manual
        if self.hwnd != uia.foreground() or watch_focus and uia.focused_window(self.hwnd) != self.startup_focus:
            self._cancel_request()
            return
        if self.reaper.isActive():
            if monotonic() >= self.deadline:
                self._cancel_request()
                self._hint("取词服务暂未响应，请稍后重试。")
            return
        try:
            expired = monotonic() >= self.deadline
            if not self.pipe.poll():
                if expired:
                    self._reader_failed()
                return
            result = self.pipe.recv()
        except (OSError, EOFError):
            self._reader_failed()
            return
        if result == "ready":
            self.waiting_ready = False
            self._request()
            return
        self.timer.stop()
        if isinstance(result, uia.CopyTarget):
            if expired or not self.allow_copy or not self.clipboard or result.hwnd != self.hwnd:
                result = None
        self._present(result)
        if not self.copy_job:
            self._stop_guard()

    def _copy(self, result):
        self.copy_input.clear()
        self._pending_ack = None
        if not self._start_guard():
            self._present(None)
            return
        if not self.copy_window:
            self.copy_window = QWidget()
        self.cancel_copy = Event()
        self.parent().installEventFilter(self)
        self.copy_job = self.executor.submit(clipboard.copy_selection, result,
                                             int(self.copy_window.winId()), self.cancel_copy.is_set,
                                             self._recheck, self._input_pending)
        self.copy_timer.start()

    def eventFilter(self, obj, event):
        # 退出前让 GUI 继续消费输入和处理备份。aboutToQuit 已无法再交互。
        if event.type() == QEvent.Quit and obj is self.parent():
            self._quit_after_copy = True
            self.cancel_copy.set()
            return True
        return False

    def _input_pending(self, locked_at=None):
        if locked_at is None:
            return self.copy_input.is_set()
        settled = Event()
        deadline = monotonic() + .35

        def check_queue():
            if sys.platform == "win32":
                import ctypes
                # Qt 的排队调用可能先于原生 WM_INPUT。高位 QS_RAWINPUT 表示仍有未处理输入。
                if ctypes.windll.user32.GetQueueStatus(0x0400) & (0x0400 << 16):
                    if monotonic() < deadline:
                        QTimer.singleShot(1, self, check_queue)
                    return
            settled.set()

        QTimer.singleShot(0, self, check_queue)
        # 退出时 GUI 也在等待工作线程。超时不能充当输入已处理的证明。
        if not settled.wait(.35):
            self._pending_ack = settled
            return True
        if not self.copy_input.is_set():
            return False
        # DWORD 毫秒计数会回绕，只有明确晚于首锁的点击才可忽略。
        if self._click_time is None:
            return True
        elapsed = (self._click_time - locked_at) & 0xffffffff
        return not 0 < elapsed < 0x80000000

    def _recheck(self, target):
        # 复制期间只有后台线程使用此管道。超时后整条管道作废，迟到结果不能串到下次取词。
        deadline = monotonic() + .8
        try:
            self.pipe.send((target.hwnd, deadline, dict(
                points=None, clipboard=True, app_pid=os.getpid())))
            if not self.pipe.poll(.8):
                raise clipboard.RecheckFailed
            return self.pipe.recv() == target and monotonic() < deadline
        except (EOFError, OSError) as exc:
            raise clipboard.RecheckFailed from exc

    def _check_copy(self):
        if self.hwnd != uia.foreground() or not self.available():
            self.cancel_copy.set()
        if self.copy_job.done():
            self.copy_timer.stop()
            self._stop_guard()
            job, self.copy_job = self.copy_job, None
            try:
                result = job.result()
                if isinstance(result, clipboard.Recovery):
                    self._recover(result)
                elif not self.cancel_copy.is_set():
                    self._present(result)
            except clipboard.RecheckFailed:
                self._reader_failed()
            finally:
                self.parent().removeEventFilter(self)
                if self._quit_after_copy:
                    self.parent().quit()

    def _recover(self, recovery):
        self._recovering = True
        try:
            while True:
                if recovery.changed:
                    show_message(None, "剪贴板已有新内容", "为避免覆盖剪贴板中的新内容，已停止自动还原。")
                    return
                if not recovery.sequence:
                    detail = "暂时无法核对剪贴板内容。请重试检查，检查成功后将再次确认还原。"
                elif recovery.uncertain:
                    detail = "无法确认当前内容是否来自刚才的取词。还原会覆盖当前剪贴板，请先保存需要的内容。"
                else:
                    detail = "剪贴板可能被占用。请在剪贴板内容未变化时重试还原。"
                if not ask_confirmation(
                        None, "剪贴板未能还原", detail + "放弃后将无法恢复之前的内容。",
                        confirm_text="还原原内容" if recovery.sequence else "重试检查", cancel_text="放弃备份"):
                    return
                if recovery.retry(confirmed=True):
                    return
        finally:
            recovery.release()
            self._recovering = False

    def _hint(self, message):
        if (self.manual and self.available() and self.hwnd == uia.foreground()
                and monotonic() >= self._hint_until):
            self._hint_until = monotonic() + T.TOAST_MS / 1000
            show_toast(message)

    def _present(self, result):
        if not self.available() or self.hwnd != uia.foreground():
            return
        if result is clipboard.CLIPBOARD_UNAVAILABLE:
            self._hint("无法打开剪贴板，请稍后重试。")
            return
        if not result:
            self._hint("未读到选中文字，请重新选择后再试。" if self.clipboard else
                       "未读到选中文字，可在设置中开启「兼容更多应用的取词模式」。")
            return
        if not self.points:
            if isinstance(result, uia.CopyTarget):
                self._copy(result)
            else:
                self._show(result)
        elif self.monitor:
            if not self.badge:
                self.badge = SelectionBadge(self._translate)
                self.badge.setToolTip(self._badge_hint)
            self.badge.present(result, self.points[-1])

    def _translate(self):
        result = self.badge.selection
        self.badge.dismiss(immediate=True)
        if result and self.available() and self.hwnd == uia.foreground():
            # 自动探测只保留目标，用户点击不抢焦点的圆标后才复查并发送复制。
            self.points = None
            self.manual = True
            self._present(result)

    def _cancel_request(self):
        # 握手前尚未发出查询，取消时可复用正在启动的进程。
        if self.waiting_ready:
            self.timer.stop()
            self._stop_guard()
        else:
            self._retire()

    def _retire(self):
        self.timer.stop()
        self._stop_guard()
        self._close_reader()
        # 按 Alt 可能刚打断自动探测。随后的热键沿用启动握手和焦点保护，等旧进程退出。
        self.waiting_ready = True
        self.reaper.start()

    def _reap(self):
        # 不在 GUI 线程 join 等待，确认上一个进程已退出才补位。
        if not self.worker.is_alive():
            self.reaper.stop()
            self.worker.close()
            self.worker = None
            self.prepare()
            if not self.worker and self.timer.isActive():
                self._cancel_request()
                self._hint("取词服务未能启动，请稍后重试。")

    def _close_reader(self):
        self.pipe.close()
        if self.worker.is_alive():
            self.worker.kill()

    def _show(self, result):
        if self.card is None:
            self.card = SelectionCard()
        self.card.present(result)

    @Slot()
    def dismiss(self):
        if self.monitor:
            self.monitor.reset()
        if self.copy_job:
            self.cancel_copy.set()
        if self.timer.isActive():
            self._cancel_request()
        visible = self.badge and self.badge.isVisible()
        if visible:
            self.badge.dismiss(immediate=True)
        if self.card and self.card.isVisible():
            self.card.close()
            visible = True
        # Windows 的桌面合成晚于 QWidget 隐藏。等合成器提交后再冻结桌面。
        if visible and sys.platform == "win32":
            import ctypes
            ctypes.windll.dwmapi.DwmFlush()

    @Slot()
    def shutdown(self):
        self.parent().removeEventFilter(self)
        self.timer.stop()
        self.dismiss()
        if self.monitor:
            self.monitor.stop()
            self.monitor = None
        self.copy_timer.stop()
        self.executor.shutdown(wait=True)
        if self.copy_job and not self.copy_job.exception():
            result = self.copy_job.result()
            if isinstance(result, clipboard.Recovery):
                # aboutToQuit 不能再开模态事件循环，最后一次写回仍需核对所有者和序号。
                try:
                    if self._pending_ack:
                        # 只派发本控制器积压的输入及回执。未收到回执或有新输入均禁止写回。
                        QCoreApplication.sendPostedEvents(self, QEvent.MetaCall)
                        result.uncertain = not self._pending_ack.is_set() or self.copy_input.is_set()
                    result.retry()
                finally:
                    result.release()
        self._stop_guard()
        self.copy_job = None
        if self.copy_window:
            self.copy_window.deleteLater()
            self.copy_window = None
        if self.worker:
            if not self.reaper.isActive():
                self._close_reader()
            self.reaper.stop()
            self.worker.join(.1)
            if not self.worker.is_alive():
                self.worker.close()
                self.worker = None
