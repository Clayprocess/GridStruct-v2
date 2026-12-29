"""截图画布与浮动工具配置，输出与识别通过模块公开接口调用。"""

import ctypes
import sys

from PySide6.QtWidgets import (
    QPlainTextEdit, QTextEdit,
    QWidget, QVBoxLayout, QApplication, QGraphicsTextItem, QDialog, QLineEdit, QAbstractSpinBox, QComboBox, QAbstractButton, QToolButton,
)
from PySide6.QtGui import QPixmap, QKeySequence, QPainter, QColor
from PySide6.QtCore import Qt, QPoint, QRect, QSize, Signal, QTimer, QEvent

from .canvas import AnnotationCanvas, redo_shortcut
from .toolbar import FloatPanel, shortcut_action, shortcut_tool
from .options import ToolOptions
from .privacy import apply_redactions, matching_boxes
from .ocr_card import copy_capture, prepare_capture
from ui import AppButton, AppDropdown, TranslationPreview, ask_confirmation, floating_window_type, MessageDialog, show_toast
from ui.motion import animation
from settings import get_settings
from styles import tokens as T
from export import save_image
from ocr import OCRController, OCRDocument, add_text_layer


# 开着的标注窗口：托盘退出前逐个按 Esc 的规则确认。
_open_windows = []
_FRAME = 1
_REVIEW_NOTICE = "点击遮罩可单独取消 · 输出前请核对遗漏"


def confirm_discard_all():
    """托盘退出前调用；任何一个标注窗口取消，就不退出。"""
    return all(window.confirm_discard("退出 GridStruct-V2") for window in list(_open_windows))


def _confirm_exit(parent, lost, question, confirm_text):
    """有未保存的标注或已修改的识别文字时确认；勾选“不再提醒”后直接通过，可在设置里恢复。"""
    settings = get_settings()
    if not settings.value("capture/confirm_exit", False, type=bool):
        return True
    dialog = MessageDialog(parent, question, f"确认{question}？\n{lost}将丢失。",
                           confirm_text=confirm_text, cancel_text="取消", checkbox_text="不再提醒", destructive=True)
    accepted = dialog.exec() == QDialog.Accepted
    if accepted and dialog.checkbox.isChecked():
        settings.setValue("capture/confirm_exit", False)
    dialog.deleteLater()
    return accepted


class AnnotationWindow(QWidget):
    finished = Signal(QPixmap)
    cancelled = Signal()
    longshotRequested = Signal(QRect)
    recordRequested = Signal(QRect)

    def __init__(self, pixmap: QPixmap, pos: QPoint, theme_mode: str = "light", *,
                 scrollable: bool = False, capture_region: QRect | None = None,
                 toolbar_pos: QPoint | None = None, toolbar: FloatPanel | None = None,
                 target_screen=None,
                 display_dpr: float | None = None,
                 longshot: bool = True, record: bool = False):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | floating_window_type())
        self._mode = theme_mode
        self._capture_position = QPoint(pos)
        self._target_screen = target_screen
        # 长图和跨屏原生拼图的像素尺寸不代表原桌面采集视口，必须保留确认时的逻辑矩形。
        self._capture_region = QRect(capture_region) if capture_region is not None else QRect(pos, pixmap.deviceIndependentSize().toSize())
        self._fade = animation(self, b"windowOpacity", T.MOTION_FAST)
        self._scrollable = scrollable
        self.setWindowTitle("GridStruct-V2 截图标注")
        self._ended = False
        self._text_layer = None
        self._ocr_selected_text = ""
        self.setAttribute(Qt.WA_DeleteOnClose)
        # 必须在首个 show 前锁定选区所属屏幕，Windows PerMonitorV2 才会用正确 DPR 建立 HWND。
        self.winId()
        if target_screen is not None and callable(getattr(target_screen, "geometry", None)):
            self.windowHandle().setScreen(target_screen)
        if display_dpr is not None:
            # DesktopCapture.crop 的跨屏合成图以原生像素拼接，按 owner 屏 DPR 恢复逻辑尺寸。
            pixmap.setDevicePixelRatio(display_dpr)
        self._canvas = AnnotationCanvas(pixmap)
        if scrollable:
            self._canvas.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self._canvas.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self._canvas.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(_FRAME, _FRAME, _FRAME, _FRAME)
        layout.setSpacing(0)
        layout.addWidget(self._canvas)
        # 外框独占窗口边距；画布仍落在原截图坐标，边缘表格线不被描边覆盖。
        self.resize(pixmap.deviceIndependentSize().toSize() + QSize(2 * _FRAME, 2 * _FRAME))
        self.move(pos - QPoint(_FRAME, _FRAME))

        self._toolbar = toolbar or FloatPanel(mode=theme_mode, parent=self, record=record)
        if toolbar is not None:
            # 重设原生父窗口会先隐藏工具条；沿用当前窗口直到标注结束。
            self.destroyed.connect(toolbar.deleteLater)
            toolbar.set_undo_hint()
            toolbar.set_undo_enabled(False)
            toolbar.clear_selection()
        # 显示前就沿用框选主条的位置，二级面板单独布局。
        self._toolbar.set_manual_position(toolbar_pos)
        self._toolbar.set_longshot_visible(longshot)
        self._options = ToolOptions(self._canvas)
        self._toolbar.set_options_widget(self._options)
        if scrollable:
            # 连通信号前量取最宽的文字栏和带形状切换的矩形栏，避免预排版写入工具偏好。
            available = self.screen().availableGeometry()
            self._canvas.set_tool_by_id("text")
            # 文字背景和描边开启后会多出色块，预排时计入可能的折行。
            for swatch in self._options.findChildren(QToolButton, "Swatch"):
                swatch.show()
            text_height = self._toolbar.expanded_height(available)
            self._canvas.set_tool_by_id("rect")
            self._expanded_height = max(text_height, self._toolbar.expanded_height(available))
            self._canvas.clear_tool()
        self._toolbar.toolSelected.connect(self._on_tool)
        self._toolbar.actionTriggered.connect(self._on_action)
        self._canvas.toolChanged.connect(self._tool_changed)
        self._canvas.optionsChanged.connect(self._options_changed)
        # 同一后台服务串行执行。打码始终识别原图，不能覆盖复核草稿、自动复制全文或打开文字层。
        self._privacy = OCRController(self)
        self._pending_redactions = []
        self._smart_review = None
        self._privacy.cancelled.connect(self._pending_redactions.clear)
        self._privacy.stateChanged.connect(self._sync_scan)
        self._privacy.recognized.connect(self._redact)
        self._privacy.failed.connect(self._privacy_failed)
        self._canvas.matchRequested.connect(self._request_redaction)
        self._ocr = OCRController(self, layer_first=True, copy_document=copy_capture)
        self._ocr.recognized.connect(self._show_text_layer)
        self._ocr.statusChanged.connect(self._show_ocr_status)
        self._canvas._undo.indexChanged.connect(self._image_changed)
        self._canvas._undo.canUndoChanged.connect(self._toolbar.set_undo_enabled)
        self._options.set_tool("")
        self._position_toolbar()
        self._toolbar.show()
        QApplication.instance().installEventFilter(self)
        _open_windows.append(self)
        self.windowHandle().screenChanged.connect(self._screen_changed)
        if scrollable:
            # 等窗口布局完成后再定位，避免 QGraphicsView 首次显示时自动居中。
            QTimer.singleShot(0, self, self._scroll_to_start)

    def stack_above(self, background):
        # 旧调用方仍可使用此入口，但窗口之间不建立跨屏 owner 关系。
        self.winId()
        self.raise_()
        self.ensure_toolbar_visible()

    def ensure_toolbar_visible(self):
        """交接前后都显式恢复复用工具条，避免原生窗口链改变可见性。"""
        if self._toolbar is None:
            return
        self._toolbar.winId()
        if not self._toolbar.isVisible():
            self._toolbar.show()
        self._toolbar.raise_()
        if sys.platform == "win32":
            # 激活画布会把同属 TOPMOST 带的独立工具条压到后面，必须在 Win32 层重排。
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            hwnd_toolbar = int(self._toolbar.winId())
            hwnd_annotation = int(self.winId())
            user32.SetWindowPos(wintypes.HWND(hwnd_annotation), wintypes.HWND(-1), 0, 0, 0, 0, flags)
            user32.SetWindowPos(wintypes.HWND(hwnd_toolbar), wintypes.HWND(-1), 0, 0, 0, 0, flags)

    def _screen_changed(self, screen):
        self._target_screen = screen
        QTimer.singleShot(0, self._sync_screen_geometry)

    def _sync_screen_geometry(self):
        if self._ended or not self.isVisible():
            return
        if self._scrollable:
            self._position_toolbar()
        else:
            self.resize(self._canvas.sceneRect().size().toSize() + QSize(2 * _FRAME, 2 * _FRAME))
            self.move(self._capture_position - QPoint(_FRAME, _FRAME))
        self.ensure_toolbar_visible()

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.ScreenChangeInternal, QEvent.DevicePixelRatioChange,
                            QEvent.WindowActivate):
            QTimer.singleShot(0, self._sync_screen_geometry)
        return result

    def _tool_changed(self, tool_id):
        self._privacy.cancel()
        if tool_id:
            self._toolbar.mark_tool(tool_id)
            self._focus_canvas()
        else:
            self._toolbar.clear_selection()

    def showEvent(self, event):
        super().showEvent(event)
        self.ensure_toolbar_visible()
        self._fade.stop()
        self.setWindowOpacity(0)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor(T.IMAGE_EDGE_COLOR))

    def _options_changed(self, tool_id):
        # 清工具、挂文字层和识别状态在同轮依次到达，状态到齐时同步提交；单独收起则帧末提交。
        if tool_id:
            self._position_toolbar()
        else:
            self._toolbar.schedule_position()

    def _position_toolbar(self):
        if self._scrollable:
            available = self.screen().availableGeometry()
            # 只限制视口，保留 scene 与 DPR；工具配置展开时也给浮条留足位置。
            reserved = self._toolbar.scroll_height(self._expanded_height)
            height_limit = available.height() - reserved - T.SPACE_2
            rect = self._canvas.sceneRect()
            width = min(round(rect.width()) + self._canvas.verticalScrollBar().sizeHint().width(),
                        available.width())
            height = min(round(rect.height()) + self._canvas.horizontalScrollBar().sizeHint().height(),
                         height_limit)
            x = max(available.left(), min(self.x() + _FRAME, available.right() - width + 1))
            y = max(available.top(), min(self.y() + _FRAME, available.top() + height_limit - height))
            self.setGeometry(x - _FRAME, y - _FRAME, width + 2 * _FRAME, height + 2 * _FRAME)
            anchor = self.geometry()
        else:
            # 分数缩放下，裁图像素换回逻辑尺寸可能差一格，足以让主条翻到选区另一侧。
            anchor = self._capture_region.adjusted(-_FRAME, -_FRAME, _FRAME, _FRAME)
        self._toolbar.set_position_near(anchor)

    def _scroll_to_start(self):
        self._canvas.horizontalScrollBar().setValue(self._canvas.horizontalScrollBar().minimum())
        self._canvas.verticalScrollBar().setValue(self._canvas.verticalScrollBar().minimum())

    def select_tool(self, tool_id):
        self._toolbar.set_tool(tool_id)

    def trigger_action(self, action):
        self._on_action(action)

    def _on_tool(self, tool_id):
        # 重选工具会触发 toolChanged 并取消当前识别。
        if tool_id == self._canvas.tool_id == "smart" and self._privacy.running:
            self._options.show()
            return
        if self._text_layer is not None:
            self._remove_text_layer()
            self._show_ocr_status("已切换到标注", True)
        self._canvas.set_tool_by_id(tool_id)
        if tool_id in ("same", "smart"):
            self._ocr.cancel()
            self._toolbar._collapse_ocr()
        if tool_id == "smart":
            if self._smart_review is None:
                self._request_redaction(None)
            else:
                self._options.show()
                self._privacy_notice(self._smart_review)

    def _sync_scan(self):
        if self._canvas.tool_id == "smart":
            scanning = self._privacy.running
            self._toolbar.mark_tool("smart" if scanning or self._smart_review else "", scanning=scanning)

    def _privacy_notice(self, text):
        self._options.notice.setText(text)
        self._position_toolbar()

    def _request_redaction(self, selection):
        # 连续框选共享同一张原图的识别任务。重启 OCR 会取消前一个请求。
        self._pending_redactions.append(selection)
        if self._privacy.running:
            self._privacy_notice(f"正在本地识别 {len(self._pending_redactions)} 处选区 · 切换工具取消")
            return
        image = self._canvas.scene_background()
        if self._privacy.document is not None:
            self._redact(self._privacy.document)
        elif self._ocr.document and self._privacy.adopt_document(self._ocr.document, image):
            return
        else:
            self._privacy_notice("正在本地识别 · 切换工具取消")
            self._privacy.start(image, automatic=True, prepare=prepare_capture)

    def _privacy_failed(self, error):
        self._pending_redactions.clear()
        self._privacy_notice("本地识别失败 · 请重试或手动打码")

    def _redact(self, document):
        if not isinstance(document, OCRDocument):
            return  # OCRController.start 会先通知清除旧结果。
        rows = document.raw_results
        tables = document.capture.tables if document.capture else ()
        dpr = self._canvas.scene_background().devicePixelRatio()
        count = missed = 0
        # 每次松手对应一步历史，识别是否命中缓存不影响撤销粒度。
        for selection in self._pending_redactions:
            boxes = matching_boxes(rows, selection, dpr, tables, margin=2)
            if boxes:
                count += apply_redactions(self._canvas, boxes)
            else:
                missed += 1
        # 同类打码也会生成 OCR 文档，只有整图匹配过才能直接复核，避免重新盖上用户撤掉的遮罩。
        smart = None in self._pending_redactions
        self._pending_redactions.clear()
        if smart and missed:
            notice = "未检测到敏感信息，可手动打码"
        elif missed:
            notice = f"有 {missed} 处未找到匹配文字 · 请重试或手动打码"
        elif count:
            notice = "已打码 · 点击遮罩可单独取消，请核对遗漏"
        else:
            notice = "匹配内容已打码 · 请核对遗漏"
        if smart:
            self._smart_review = notice if missed else _REVIEW_NOTICE
        self._privacy_notice(notice)

    def _remove_text_layer(self):
        self._ocr_selected_text = ""
        self._toolbar.set_copy_text_selected(False)
        if self._text_layer is not None:
            self._canvas.scene().removeItem(self._text_layer)
            self._text_layer.deleteLater()
            self._text_layer = None
        # 文字层没了就不能再和截图互相定位，卡片里的全文照旧可改、可复制。
        self._toolbar.set_ocr_document(self._toolbar.ocr_document, False)

    def _ocr_edited(self):
        document = self._toolbar.ocr_document
        return document is not None and document.draft is not None

    def _image_changed(self):
        # 脱敏只识别原图，遮罩样式变化不影响请求。切换工具和主动取消仍由各自入口处理。
        if not self._privacy.running and self._canvas.options_tool_id in ("smart", "same"):
            self._privacy_notice(_REVIEW_NOTICE)
        if not self._ocr.running and self._ocr_edited():
            # 改过的文字是用户自己核对出来的，标注后仍留着可复制；识别结果只对应标注前的截图，
            # 不再定位，贴图、表格识别也不会复用它（它们按图像版本核对）。
            self._remove_text_layer()
            self._show_ocr_status("截图已修改，文字与原图不再联动，仍可直接编辑和复制。", True)
        elif self._ocr.running or self._ocr.document is not None:
            self._ocr.invalidate("截图内容已更改，请重新识别文字。")

    def _show_text_layer(self, results):
        TranslationPreview.dismiss(self)
        # 拖动/文字编辑尚未写入撤销栈时，像素也可能已经改变。
        if isinstance(results, OCRDocument) and not results.matches(self._render()):
            self._ocr.invalidate("截图内容已更改，请重新识别文字。")
            return
        self._remove_text_layer()
        if results:
            # 只有挂载可选文字时进入选择模式；结果失效不能打断连续标注。
            self._canvas.clear_tool()
            self._text_layer = add_text_layer(self._canvas.scene(), results, self._mode,
                                              on_show_results=self._open_ocr_results)
            self._text_layer.selectionChanged.connect(self._select_ocr_text)
        self._toolbar.set_ocr_document(results if isinstance(results, OCRDocument) else None,
                                       self._text_layer is not None)

    def _open_ocr_results(self):
        # 同表格识别：复核窗口接手这张图，截图会话随即结束，桌面不再被截图窗口锁住。
        self._ocr.show_results()
        self.close()

    def _select_ocr_text(self, _item, text):
        self._ocr_selected_text = text
        self._toolbar.set_copy_text_selected(bool(text))

    def _show_ocr_status(self, message, has_results):
        if self._canvas.tool_id in ("smart", "same"):
            return
        self._toolbar.set_ocr_status(message, has_results, self._ocr.state)
        self._position_toolbar()

    def _render(self):
        # 可选中文字只辅助复制，不覆盖原图中的像素。
        if self._text_layer is not None:
            self._text_layer.hide()
        pixmap = self._canvas.render_to_pixmap()
        if self._text_layer is not None:
            self._text_layer.show()
        return pixmap

    def _on_action(self, action):
        if self._privacy.running:
            if action in ("confirm", "copy", "save", "pin", "table"):
                self._privacy_notice("正在本地识别 · 请待打码完成后再输出")
                return
            if action in ("undo", "redo"):
                self._privacy.cancel()
                self._privacy_notice("已取消本次打码")
                return
        if action == "undo":
            self._canvas.undo()
            self._focus_canvas()
        elif action == "redo":
            self._canvas.redo()
            self._focus_canvas()
        elif action == "confirm" and self._ocr_selected_text:
            # 完成原图选字时不能再发图片输出信号，否则会覆盖刚复制的文字。
            QApplication.clipboard().setText(self._ocr_selected_text)
            show_toast("已复制选中文字")
            self.close()
        elif action in ("confirm", "copy"):
            self._finish()
        elif action == "save":
            pixmap = self._render()
            solid = any(item.style.mosaic_mode == "solid" for item in self._canvas.redactions())
            if save_image(pixmap, self, png_only=solid):
                # 已保存的标注退出时不会丢，不必再确认；之后再改又会变回未保存。
                self._canvas._undo.setClean()
            self._focus_canvas()
        elif action == "ocr":
            if self._canvas.tool_id in ("same", "smart"):
                self._canvas.clear_tool()
            if self._toolbar.expand_ocr():
                return
            if self._ocr_edited() and not ask_confirmation(
                    self, "重新识别", "重新识别会覆盖当前结果和修改。",
                    confirm_text="重新识别", destructive=True):
                return
            TranslationPreview.dismiss(self)
            self._ocr.start(self._render(), prepare=prepare_capture)
        elif action == "ocr_translate":
            self._toolbar.show_translation(self._ocr_selected_text)
        elif action == "ocr_results":
            self._open_ocr_results()
        elif action == "ocr_copy":
            # 结束截图时不再发图片输出信号，避免覆盖刚复制的全文。
            copy_capture(self._toolbar.ocr_document)
            show_toast("已复制全文")
            self.close()
        elif action == "ocr_cancel":
            self._ocr.cancel()
        elif action == "table":
            # 表格窗口接手这张图继续校对，同贴图一样结束截图会话；同图已有或进行中 OCR 时直接复用/接力。
            from table import open_table
            pixmap = self._render()
            document = self._ocr.document
            if document is not None and document.matches(pixmap):
                open_table(pixmap, document.raw_results, text_document=document)
            elif (pending_ocr := self._ocr.detach_pending(pixmap)) is not None:
                open_table(pixmap, None, pending_ocr=pending_ocr)
            else:
                open_table(pixmap, None)
            self.close()
        elif action == "record":
            if self.confirm_discard("改为录制区域", "丢弃并开始录制"):
                self.recordRequested.emit(QRect(self._capture_region))
        elif action == "longshot" and self._toolbar._overflow["longshot"].isVisible():
            # 改做长截图会关掉当前截图，和 Esc 同一条确认规则。
            if self.confirm_discard("改做长截图", "丢弃并开始长截图"):
                self.longshotRequested.emit(QRect(self._capture_region))
        elif action == "pin":
            from pin import show_pin
            pixmap = self._render()
            document = self._ocr.document
            if document is not None and not document.matches(pixmap):
                self._ocr.invalidate("截图已修改，贴图后需重新识别文字。")
                document = None
            show_pin(pixmap, self._capture_position, document=document)
            self.close()
        elif action in ("cancel", "escape"):
            if action == "escape" and TranslationPreview.dismiss(self):
                return
            # 同 PixPin：Esc 在任何状态下都是关闭截图；正在输入的文字、折线先提交，再按有无未保存标注决定是否确认。
            self._request_cancel()

    def _finish(self):
        self._canvas.finish_editing()
        self._ended = True
        self.finished.emit(self._render())
        self.close()

    def _focus_canvas(self):
        self._canvas.restore_focus()

    def _request_cancel(self):
        if self.confirm_discard():
            self.close()

    def confirm_discard(self, question="退出截图", confirm_text="丢弃并退出"):
        """用户主动丢弃这张截图（Esc、工具条关闭/取消、托盘退出、改做长截图或录制）先经过这里：
        有未复制/保存的标注或已修改的识别文字时确认，没有就直接通过。
        复制、贴图、转表格等已把内容交出去的出口直接 close()，不经过这里。"""
        self._canvas.finish_editing()
        annotated, edited = not self._canvas._undo.isClean(), self._ocr_edited()
        if not (annotated or edited):
            return True
        lost = "、".join(text for text, show in (("已修改的识别文字", edited), ("未保存的标注", annotated)) if show)
        return _confirm_exit(self, lost, question, confirm_text)

    def eventFilter(self, obj, event):
        if event.type() not in (QEvent.ShortcutOverride, QEvent.KeyPress) or not isinstance(obj, QWidget):
            return False
        if obj.window() not in (self, self._toolbar):
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        if event.type() == QEvent.ShortcutOverride:
            # 译文也绑定了 Esc，词典展开时优先交给下方的按键处理。
            if event.key() == Qt.Key_Escape and self._toolbar.word_popup.isVisible():
                event.accept()
                return True
            return False
        if self._toolbar.word_popup.dismiss() and event.key() == Qt.Key_Escape:
            return True
        if event.key() == Qt.Key_Escape:
            # 文字框和面板控件都会先吃掉 Esc，统一在这里截下。
            self._on_action("escape")
            event.accept()
            return True
        # 图元未处理的键会从画布继续冒泡到窗口，整条路径都归文字编辑器。
        text = self._canvas.scene().focusItem()
        if (obj.window() is self and isinstance(text, QGraphicsTextItem)
                and text.textInteractionFlags() & Qt.TextEditable):
            # 仅 Ctrl+回车走下方的整图确认，小键盘回车会附带 KeypadModifier。
            if (event.key() not in (Qt.Key_Return, Qt.Key_Enter)
                    or event.modifiers() & ~Qt.KeypadModifier != Qt.ControlModifier):
                return False
        if event.key() == Qt.Key_F8 and self._toolbar.ocr_document is not None:
            self._toolbar.expand_ocr()
            self._toolbar.ocr_editor.next_pending()
            event.accept()
            return True
        if obj.window() is self._toolbar:
            # 按钮未处理的按键会沿父级冒泡，接收事件的卡片不一定是实际焦点。
            focus = self._toolbar.focusWidget()
            if any(panel.isVisible() and (panel.isAncestorOf(focus) or panel.isAncestorOf(obj) or obj is panel)
                   for panel in self._toolbar.findChildren(TranslationPreview)):
                return False
        # 未处理的按键会冒泡到父控件，判断实际焦点才能让输入框独占这些按键。
        editors = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
        if isinstance(obj, editors) or isinstance(obj.window().focusWidget(), editors):
            return False
        if event.matches(QKeySequence.Copy) and not isinstance(obj, (QComboBox, AppDropdown)):
            if self._ocr_selected_text:
                # 原图选字时 Ctrl+C 只复制文字、留在截图里，可以接着选下一段。
                QApplication.clipboard().setText(self._ocr_selected_text)
                show_toast("已复制选中文字")
            else:
                self._on_action("copy")
            event.accept()
            return True
        if isinstance(obj, QComboBox) and obj.isEditable():
            return False
        action = shortcut_action(event)
        if event.key() == Qt.Key_R and event.modifiers() == Qt.ShiftModifier and "record" in self._toolbar._buttons:
            action = "record"
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if isinstance(obj, (AppDropdown, AppButton)):
                return False
            # 数值框提交后 Enter 还会冒泡到工具条，不能因此结束截图。
            if obj.window() is self._toolbar and not isinstance(obj, QAbstractButton):
                return False
            action = "confirm"
        if action:
            if not event.isAutoRepeat():
                self._on_action(action)
            return True
        # 面板控件会先消化字母和撤销，工具命令必须在 QWidget 的局部编辑之前分发。
        tool = shortcut_tool(event, self._canvas.tool_id)
        if tool:
            if not event.isAutoRepeat() and tool != self._canvas.tool_id:
                self.select_tool(tool)
        elif event.matches(QKeySequence.Undo):
            self._on_action("undo")
        elif event.matches(QKeySequence.SelectAll):
            self._canvas.select_all_marks()
            self._focus_canvas()
        elif redo_shortcut(event):
            self._on_action("redo")
        else:
            return False
        event.accept()
        return True

    def closeEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        if self in _open_windows:
            _open_windows.remove(self)
        self._ocr.cancel()
        self._canvas.clear_tool()
        self._toolbar.close()
        if not self._ended:
            self._ended = True
            self.cancelled.emit()
        super().closeEvent(event)
