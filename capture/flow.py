# 截图流程编排：截图 -> 框选 -> 工具条 -> 复制/确认。
# P0-A 垂直切片拥有者。标注工具的具体实现后续挂到 FloatPanel.toolSelected 上。

from collections import deque
from enum import Enum, auto
import logging

from PySide6.QtCore import QObject, QRect, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication

from .qrcode import QRActions, scan_qr
from .screen import ScreenManager, capture_virtual_desktop
from .overlay import ScreenShotWindow
from annotate import AnnotationWindow, FloatPanel
from ui import show_message, show_toast


class Phase(Enum):
    """一次截图会话所处的阶段；只在 ScreenshotFlow 里切换，同一时刻只有一个。"""
    IDLE = auto()              # 没有会话，热键/托盘可以开始新截图
    SELECTING = auto()         # 遮罩上框选，工具条预建
    ANNOTATING = auto()        # 标注窗口打开（普通截图或长截图结果）
    LONGSHOT_PENDING = auto()  # 已决定做长截图：等选区确认，或等旧标注窗口从桌面消失
    LONGSHOT = auto()          # 长截图会话（框选或控制条）在跑


class ScreenshotFlow(QObject):
    """一次截图会话：截图 -> 框选 -> 标注 -> 复制/保存。start() 后全程信号驱动。"""

    beforeCapture = Signal()

    @property
    def idle(self):
        return self._phase is Phase.IDLE

    def __init__(self, app: QApplication, theme_mode: str = "light", *, hotkeys=None):
        super().__init__(app)
        self._app = app
        self._mode = theme_mode
        self._win: ScreenShotWindow | None = None
        self._ann: AnnotationWindow | None = None
        self._shot = None
        self._last_region = None
        self._history = deque(maxlen=10)
        ScreenManager.instance().changed.connect(self._clear_history)
        self._panel = None
        self._longshot = None
        self._qr_revision = 0
        self._qr_actions = None
        self._hotkeys = hotkeys
        self._longshot_escape = None
        self._phase = Phase.IDLE
        self._pending_longshot_region = QRect()
        self._pending_longshot_pixels = None
        self._longshot_timer = QTimer(self)
        self._longshot_timer.setSingleShot(True)
        self._longshot_timer.setInterval(100)
        self._longshot_timer.timeout.connect(self.start_pending_longshot)

    @Slot()
    def _clear_history(self):
        self._history.clear()

    def _blocked_by_modal(self):
        if self._app.activeModalWidget() is None:
            return False
        show_toast("请先关闭当前窗口后再截图")
        return True

    def start(self):
        if self._blocked_by_modal():
            return
        if self._phase is not Phase.IDLE:
            return  # 已有会话在跑
        self.beforeCapture.emit()
        try:
            self._shot = capture_virtual_desktop()
        except (RuntimeError, OSError) as exc:
            logging.exception("截图失败")
            show_message(None, "无法截图", "无法读取屏幕，请检查显示设置后重试。" if isinstance(exc, OSError) else str(exc))
            return
        self._win = ScreenShotWindow(self._shot, keep_open=True, last_region=self._last_region, history=self._history,
                                     hotkeys=self._hotkeys)
        self._win.regionSelected.connect(self._on_region)
        self._win.selectionChanged.connect(self._on_selection)
        self._win.actionRequested.connect(self._trigger_action)
        self._win.cancelled.connect(self._cleanup)
        self._phase = Phase.SELECTING
        self._win.show()
        # 遮罩先显示，下一轮就预排版，快速框选也不必在松手时等首轮样式计算。
        QTimer.singleShot(0, self, self._prepare_panel)

    def _prepare_panel(self):
        if self._phase is not Phase.SELECTING or self._panel is not None:
            return
        self._panel = FloatPanel(self._app.property("theme_mode") or self._mode,
                                 record=bool(getattr(self._app, "record_flow", None)))
        self._win.route_keyboard(self._panel)
        self._panel.toolSelected.connect(self._select_tool)
        self._panel.actionTriggered.connect(self._trigger_action)
        # 提前建好原生窗口，第一次显示时不再付这笔开销。
        self._panel.winId()
        self._panel.ensurePolished()
        self._panel.adjustSize()

    def _on_selection(self, rect):
        self._clear_qr()
        self._prepare_panel()
        if rect.width() < 4 or rect.height() < 4 or self._win.dragging():
            self._panel.hide()
            return
        self._panel.set_longshot_visible(not self._win.browsing_history)
        self._panel.set_undo_enabled(self._win.can_undo_trim())
        # 标注窗口在选区外还有一像素描边，交接前后用同一个外框锚定主条。
        self._panel.set_position_near(rect.adjusted(-1, -1, 1, 1))
        self._panel.show()

        self._qr_region = rect
        revision = self._qr_revision
        QTimer.singleShot(100, self, lambda: self._scan_qr(revision, rect))

    def _clear_qr(self):
        self._qr_revision += 1
        if self._qr_actions is not None:
            self._qr_actions.hide()
            self._qr_actions.deleteLater()
            self._qr_actions = None

    def _scan_qr(self, revision, rect):
        if revision != self._qr_revision:
            return
        image = self._win.capture.crop(rect, self._win.selection_pixels).toImage()
        scan_qr(image, self._show_qr, revision)

    @Slot(int, str, QRect)
    def _show_qr(self, revision, text, bounds):
        if revision == self._qr_revision and text:
            crop = self._win.capture.pixel_bounds(self._qr_region, self._win.selection_pixels)
            anchor = ScreenManager.instance().physical_rect_to_logical(bounds.translated(crop.topLeft()))
            self._qr_actions = QRActions(self._panel, text, avoid_panel=True)
            self._qr_actions.place(self._qr_region if anchor.isEmpty() else anchor)
            self._qr_actions.finished.connect(self._cleanup)
            self._qr_actions.show()

    def _select_tool(self, tool):
        if self._win.confirm():
            self._ann.select_tool(tool)

    def _trigger_action(self, action):
        if action == "undo":
            self._win.undo_trim()
            return
        if action == "escape":
            if self._ann is not None:
                self._ann.trigger_action(action)
            else:
                # 标注创建失败时仍可退出已经冻结的遮罩。
                self._cleanup()
            return
        if action.startswith("tool:"):
            self._select_tool(action[5:])
            return
        if action == "cancel":
            # 与 Esc 一致：框选阶段直接退出，不先转成标注窗口再问。
            self._win.close()
            return
        if action == "record":
            self._win.record()
            return
        if action == "longshot":
            if self._win.browsing_history:
                return
            # confirm() 同步发出 regionSelected，_on_region 按这个阶段改走长截图。
            self._phase = Phase.LONGSHOT_PENDING
            if not self._win.confirm():
                self._phase = Phase.SELECTING
            return
        if self._win.confirm():
            self._ann.trigger_action(action)

    def start_longshot(self, region=None):
        """托盘、工具条和热键共享同一个长截图会话。"""
        if region is not None:
            # 标注窗口里点“长截图”（已按 Esc 的规则确认过）。
            if self._phase is not Phase.ANNOTATING:
                return
            self._pending_longshot_pixels = self._win.selection_pixels if self._win else self._longshot.region_pixels
            self._cleanup()
            self._phase = Phase.LONGSHOT_PENDING
            self._pending_longshot_region = QRect(region)
            # 等桌面合成器移除旧标注窗口后，长截图才能取得干净的首帧。
            self._longshot_timer.start()
            return
        if self._blocked_by_modal():
            return
        if self._phase is Phase.SELECTING:
            self._trigger_action("longshot")
        elif self._phase is Phase.IDLE:
            self.beforeCapture.emit()
            self._phase = Phase.LONGSHOT
            self._get_longshot().start()
            self._settle_longshot()

    def start_pending_longshot(self):
        """延迟的用户启动入口；捕获异常在这一公开操作边界提示。"""
        self.beforeCapture.emit()
        try:
            capture = capture_virtual_desktop()
        except (RuntimeError, OSError) as exc:
            self._phase = Phase.IDLE
            logging.exception("长截图启动失败")
            show_message(None, "无法开始长截图", "无法读取屏幕，请检查显示设置后重试。" if isinstance(exc, OSError) else str(exc))
            return
        self._phase = Phase.LONGSHOT
        self._get_longshot().start_region(capture, self._pending_longshot_region, self._pending_longshot_pixels)
        self._settle_longshot()

    def _settle_longshot(self):
        # 长截图启动失败（截不到屏、控制条无法排除）时不会发 closed，按它的实际状态落定。
        if not self._longshot.is_active:
            self._phase = Phase.IDLE

    def _get_longshot(self):
        if self._longshot is None:
            from .longshot import LongShotFlow
            self._longshot = LongShotFlow(self._app, self._on_longshot_result)
            self._longshot.controlsShown.connect(self._register_longshot_escape)
            self._longshot.closed.connect(self._longshot_closed)
        return self._longshot

    def _register_longshot_escape(self):
        if self._hotkeys is None:
            return
        self._longshot_escape = self._hotkeys.register_escape(self._escape_longshot)
        if self._longshot_escape is None:
            show_toast("当前无法直接按 Esc 取消；请点击长截图控制条上的「取消」。")

    def _escape_longshot(self):
        # 全局热键会先于 Qt 弹出层收到 Esc，保留先收菜单/对话框、再退出会话的顺序。
        transient = self._app.activePopupWidget() or self._app.activeModalWidget()
        if transient is not None:
            transient.close()
        else:
            self._longshot.request_cancel()

    def _longshot_closed(self):
        if self._longshot_escape is not None:
            self._hotkeys.release(self._longshot_escape)
            self._longshot_escape = None
        # 交付结果时先关长截图再开标注窗口，_on_longshot_result 随后把阶段改成 ANNOTATING。
        if self._phase is Phase.LONGSHOT:
            self._phase = Phase.IDLE

    def _on_longshot_result(self, pixmap):
        mode = self._app.property("theme_mode") or self._mode
        region = self._longshot.region
        target_screen = ScreenManager.instance().screen_at(region.center())
        self._ann = AnnotationWindow(pixmap, region.topLeft(), mode, scrollable=True,
                                     capture_region=region, target_screen=target_screen)
        self._ann.finished.connect(self._on_finished)
        self._ann.cancelled.connect(self._cleanup)
        self._ann.longshotRequested.connect(self.start_longshot)
        self._phase = Phase.ANNOTATING
        self._ann.show()
        self._ann.raise_()
        self._ann.activateWindow()

    # ---------- 内部 ----------

    def _on_region(self, rect: QRect):
        self._clear_qr()
        capture = self._win.capture
        pixels = self._win.selection_pixels
        if self._phase is Phase.LONGSHOT_PENDING:
            self._cleanup()
            self._phase = Phase.LONGSHOT
            self._get_longshot().start_region(capture, rect, pixels)
            self._settle_longshot()
            return
        cropped = capture.crop(rect, pixels)
        # 仅保留本次运行确认的冻结桌面和坐标。取消框选、录屏和长截图不写入历史。
        self._last_region = QRect(rect), pixels
        self._history.append((capture, *self._last_region))
        crosses_screens = sum(frame.geometry.intersects(rect) for frame in capture.frames) > 1

        panel, self._panel = self._panel, None
        toolbar_pos = None
        if panel is not None:
            # 跨屏会重算视口，保留实际锚点。单屏沿用自动定位，OCR 展开时才能避开选区。
            if panel.isVisible():
                toolbar_pos = panel.main_position() if crosses_screens else panel.manual_position()
            panel.toolSelected.disconnect(self._select_tool)
            panel.actionTriggered.disconnect(self._trigger_action)
        self._shot = None

        # 标注窗口放在选区原位置
        position = rect.topLeft()
        mode = self._app.property("theme_mode") or self._mode
        # 选区可能跨屏，按交集最大的原生屏幕锁定窗口 owner，避免 Qt 继承另一屏的 DPI。
        target_frame = max(
            self._win.capture.frames,
            key=lambda frame: frame.geometry.intersected(rect).width()
            * frame.geometry.intersected(rect).height(),
            default=None,
        )
        target_screen = target_frame.screen if target_frame is not None else None
        display_dpr = (target_screen.devicePixelRatio()
                       if crosses_screens and target_screen is not None else None)
        self._win.freeze_background()
        # 跨屏导出保留各屏原生像素，单个标注视口不能再假定统一的屏幕 DPR。
        self._ann = AnnotationWindow(cropped, position, mode, scrollable=crosses_screens,
                                     capture_region=rect, toolbar_pos=toolbar_pos, toolbar=panel,
                                     target_screen=target_screen,
                                     display_dpr=display_dpr,
                                     longshot=not self._win.browsing_history,
                                     record=bool(getattr(self._app, "record_flow", None)))
        self._ann.recordRequested.connect(self._record_region)
        self._ann.finished.connect(self._on_finished)
        self._ann.cancelled.connect(self._cleanup)
        self._ann.longshotRequested.connect(self.start_longshot)
        self._phase = Phase.ANNOTATING
        self._ann.show()
        self._ann.raise_()
        self._ann.activateWindow()
        self._ann.ensure_toolbar_visible()

    def _record_region(self, region):
        pixels = self._win.selection_pixels
        self._cleanup()
        self._app.record_flow.start_region(region, pixels)

    def _on_finished(self, pixmap):
        QApplication.clipboard().setPixmap(pixmap)
        show_toast("已复制截图")
        self._cleanup()

    def cancel(self):
        self._longshot_timer.stop()
        self._cleanup()
        if self._longshot is not None:
            self._longshot.cancel()

    def _cleanup(self):
        self._clear_qr()
        # closeEvent 也会发出取消信号，先释放会话引用避免重入。
        annotation, self._ann = self._ann, None
        window, self._win = self._win, None
        panel, self._panel = self._panel, None
        self._shot = None
        if self._phase is not Phase.LONGSHOT:
            # 长截图在跑时这里只收掉截图会话残留的窗口，阶段等长截图 closed 再回到空闲。
            self._phase = Phase.IDLE
        if annotation is not None:
            annotation.close()
        if window is not None:
            window.close()
        if panel is not None:
            panel.close()
            panel.deleteLater()
