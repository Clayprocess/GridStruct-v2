"""后台表格分析服务与窗口入口。"""

from collections import deque
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QStandardPaths, QThread, Signal, Slot
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QApplication, QFileDialog

from ocr import OCREngine
from ui import show_message, show_toast
from .analysis import AnalysisResume, analyze
from .dialog import TableDialog
from .pages import FILE_SUFFIXES, OPEN_FILTER, FilePage, ImagePage, collect_pages
from .pdf_text import read_pdf_text
from .session import AnalysisYielded, STAGES
from .slanet import SlanetPlus


@dataclass
class _Request:
    image: QImage
    results: object
    dialog: object = field(repr=False)
    page: int = 0
    tokens: object = None   # 改框后重新分析：整页文字框已有，不再 OCR
    regions: object = None  # 用户框选的区域；None 时自动找表
    state: object = field(default=None, repr=False)
    pdf_source: tuple | None = field(default=None, repr=False)
    foreground: bool = False
    skip_fallback: bool = False
    resume: object = field(default=None, init=False, repr=False)
    cancel_event: Event = field(default_factory=Event, init=False, repr=False)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    @cancelled.setter
    def cancelled(self, value: bool) -> None:
        if value:
            self.cancel_event.set()
        else:
            self.cancel_event.clear()


class _Worker(QObject):
    stage = Signal(object, str)
    recognized = Signal(object, object)
    finished = Signal(object, object, str)
    yielded = Signal(object)

    def __init__(self, fg_pending: Event | None = None):
        super().__init__()
        self._fg_pending = fg_pending

    @Slot(object)
    def run(self, request):
        if request.cancelled:
            self.finished.emit(request, None, "")
            return
        should_yield = lambda: not request.foreground and (
            (self._fg_pending is not None and self._fg_pending.is_set())
            or OCREngine.foreground_waiting())
        try:
            def stage_changed(stage):
                self.stage.emit(request, stage)

            def got_results(results):
                if not request.cancelled:
                    request.results = results
                    request.pdf_source = None
                    self.recognized.emit(request, results)

            if request.pdf_source is not None:
                request.results = read_pdf_text(
                    *request.pdf_source, request.image, on_stage=stage_changed,
                    cancelled=request.cancel_event, foreground=request.foreground,
                    should_yield=should_yield,
                )
                if request.cancelled:
                    self.finished.emit(request, None, "")
                    return
                request.pdf_source = None
            extra = {"skip_fallback": True} if request.skip_fallback else {}
            result = analyze(
                request.image, request.results, on_stage=stage_changed,
                tokens=request.tokens, regions=request.regions,
                on_results=got_results,
                cancelled=request.cancel_event, foreground=request.foreground,
                should_yield=should_yield, resume=request.resume,
                **extra,
            )
        except AnalysisYielded as exc:
            request.resume = exc.resume
            self.yielded.emit(request)
        except Exception as exc:
            logging.exception("表格识别失败")
            message = ("缺少识别组件，请重新解压完整安装包后重试。" if isinstance(exc, FileNotFoundError)
                       else "请重试。若反复出现，请重启程序。")
            self.finished.emit(request, None, message)
        else:
            self.finished.emit(request, result, "")


class _Service(QObject):
    """单线程两级优先队列：前台任务先于后台多页分析，阶段边界主动让路。"""
    requested = Signal(object)
    _dispatch = Signal(object)

    def __init__(self, app):
        super().__init__(app)
        self._thread = QThread(self)
        self._fg_pending = Event()
        self._fg_queue = deque()
        self._bg_queue = deque()
        self.active = None
        self._worker = _Worker(self._fg_pending)
        self._worker.moveToThread(self._thread)
        self.requested.connect(self._enqueue)
        self._dispatch.connect(self._worker.run)
        self._worker.stage.connect(self._stage)
        self._worker.recognized.connect(self._recognized)
        self._worker.finished.connect(self._worker_finished)
        self._worker.yielded.connect(self._yielded)
        self._thread.finished.connect(self._worker.deleteLater)
        app.aboutToQuit.connect(self.shutdown)
        # 离屏复核只驱动 processEvents，不进 exec 也就没有 aboutToQuit。
        app.destroyed.connect(self.shutdown)
        self._thread.start()

    def _sync_fg_flag(self):
        if self._fg_queue:
            self._fg_pending.set()
        else:
            self._fg_pending.clear()

    def _has_dialog_request(self, dialog) -> bool:
        if self.active is not None and self.active.dialog is dialog and not self.active.cancelled:
            return True
        return any(req.dialog is dialog and not req.cancelled
                   for queue in (self._fg_queue, self._bg_queue) for req in queue)

    def has_page_request(self, dialog, page: int) -> bool:
        if (self.active is not None and self.active.dialog is dialog
                and self.active.page == page and not self.active.cancelled):
            return True
        return any(req.dialog is dialog and req.page == page and not req.cancelled
                   for queue in (self._fg_queue, self._bg_queue) for req in queue)

    def promote(self, dialog, page: int) -> bool:
        """若目标页已在后台队列或运行中，直接升为前台并触发在途后台页让路。"""
        if self.active is not None and self.active.dialog is dialog and self.active.page == page:
            self.active.foreground = True
            return True
        for request in list(self._bg_queue):
            if request.dialog is dialog and request.page == page and not request.cancelled:
                self._bg_queue.remove(request)
                request.foreground = True
                self._fg_queue.append(request)
                self._sync_fg_flag()
                return True
        return False

    def drop_stale_queued(self, dialog, keep_page: int) -> None:
        """快速连翻页时只保留最新当前页为前台；移除同一工作台其他非改框的待执行页。"""
        if (self.active is not None and self.active.dialog is dialog
                and self.active.page != keep_page and self.active.regions is None):
            self.active.foreground = False
        for queue in (self._fg_queue, self._bg_queue):
            for request in list(queue):
                if (request.dialog is dialog and request.page != keep_page
                        and request.regions is None):
                    queue.remove(request)
                    request.cancelled = True
                    request.resume = None
                    if request.page < len(dialog.session.states) and dialog.session.states[request.page] is request.state:
                        request.state.queued = False
        self._sync_fg_flag()

    def cancel_dialog(self, dialog, *, stale_only: bool = False):
        for req in (self.active, *self._fg_queue, *self._bg_queue):
            if req is None or req.dialog is not dialog or req.cancelled:
                continue
            if stale_only:
                states = dialog.session.states
                if req.page < len(states) and states[req.page] is req.state and req.state.queued:
                    continue
            req.cancelled = True
            if req is not self.active:
                req.resume = None

    @Slot(object)
    def _enqueue(self, request):
        (self._fg_queue if request.foreground else self._bg_queue).append(request)
        self._sync_fg_flag()
        self._pump()

    def _pump(self):
        if self.active is not None:
            return
        while self._fg_queue or self._bg_queue:
            queue = self._fg_queue if self._fg_queue else self._bg_queue
            request = queue.popleft()
            self._sync_fg_flag()
            if request.cancelled:
                continue
            self.active = request
            self._dispatch.emit(request)
            return

    @Slot(object, str)
    def _stage(self, request, stage):
        if not request.cancelled:
            request.dialog.set_stage(stage, request.page)

    @Slot(object, object)
    def _recognized(self, request, results):
        if request.cancelled:
            return
        # 结构失败也保留首次识别的真实结果，重试和模式切换都不必再跑 OCR。
        if request.dialog.apply_text_results(results, request.page, request.image) is False:
            # 补识期间已开始改字，新框不再属于编辑器的证据。只用原框重排，不重跑 OCR。
            request.cancelled = True
            _submit_page(request.dialog, request.page, foreground=True)

    @Slot(object)
    def _yielded(self, request):
        self.active = None
        if request.cancelled:
            request.resume = None
        else:
            self._bg_queue.appendleft(request)
        self._pump()

    @Slot(object, object, str)
    def _worker_finished(self, request, result, error):
        self.active = None
        request.resume = None
        self._finished(request, result, error)
        self._pump()

    @Slot(object, object, str)
    def _finished(self, request, result, error):
        if _active.get(request.dialog) is request:
            _active.pop(request.dialog, None)
        if not request.cancelled:
            if error:
                request.dialog.show_error(error, request.page)
            else:
                # 空页无文字证据，不记为延迟 fallback（避免无谓补跑及彩章快照恢复多出请求）。
                deferred = (request.skip_fallback and request.regions is None
                            and not result[1] and bool(result[0]))
                states = request.dialog.session.states
                same_state = request.page < len(states) and states[request.page] is request.state
                if same_state:
                    request.state.engine_id = OCREngine().engine_id
                    if result[1]:
                        request.state.model_id = SlanetPlus().model_id
                extra = {"fallback_deferred": True} if (same_state and deferred) else {}
                request.dialog.apply_analysis(*result, page=request.page, page_height=request.image.height(), **extra)
                if same_state and deferred and getattr(request.dialog, "mode", None) == "table":
                    request.state.queued = True
                    request.dialog.set_stage("structure", request.page)
                    _submit_page(request.dialog, request.page, foreground=request.page == request.dialog.session.index)
                    return
            if self is None or not self._has_dialog_request(request.dialog):
                _submit_next(request.dialog)

    def shutdown(self):
        # ONNX 同步调用不能强杀；退出时等它释放模型。
        self._thread.quit()
        self._thread.wait()


_service = None
_documents = set()  # 空窗口和已完成识别的窗口也要持有到关闭，托盘和独立入口都不保留返回值。
_active = {}  # 窗口 -> 正在分析或最近提交的请求；关窗时作废


def _submit_page(dialog, index, *, foreground: bool, recover_capture=False):
    global _service
    page = dialog.pages[index]
    try:
        image = page.render().copy()
    except ValueError as exc:
        dialog.show_error(str(exc), index)
        _submit_next(dialog)
        return
    tokens, regions = dialog.page_request(index)
    state = dialog.session.states[index]
    skip_fallback = getattr(dialog, "mode", None) == "text" and regions is None and not state.fallback_deferred
    if page.results is not None or tokens is not None:
        dialog.set_stage("structure", index)
    request = _Request(
        image, page.results, dialog, index, tokens=tokens, regions=regions,
        state=state, foreground=foreground, skip_fallback=skip_fallback,
    )
    if recover_capture and dialog.can_replace_capture():
        # 快捷识别只做到整页取框；从分析器的窄格补识断点接力，沿用取消和让路机制。
        request.resume = AnalysisResume(results=tuple(page.results), recover_pending=True)
    if isinstance(page, FilePage) and page.results is None and tokens is None:
        request.pdf_source = page.pdf_source()
    _active[dialog] = request
    if _service is None:
        _service = _Service(QApplication.instance())
    _service.requested.emit(request)


def _submit_next(dialog):
    """多页逐页送去分析，一次只占一页图像的内存。"""
    index = dialog.take_next_page()
    if index is None and getattr(dialog, "mode", None) == "table":
        order = [*range(dialog.session.index, len(dialog.session.states)), *range(dialog.session.index)]
        index = next(
            (i for i in order
             if dialog.session.states[i].fallback_deferred
             and not dialog.session.states[i].error
             and dialog.session.states[i].regions is None
             and not (isinstance(_service, _Service) and _service.has_page_request(dialog, i))),
            None,
        )
        if index is not None:
            dialog.session.states[index].queued = True
            dialog.set_stage("structure", index)
    if index is None:
        _active.pop(dialog, None)
        return
    foreground = index == dialog.session.index or dialog.session.states[index].regions is not None
    _submit_page(dialog, index, foreground=foreground)


def _connect_workbench(dialog, *, pending_ocr=None):
    # 快捷识别不旋转截图。工作台纠偏后必须重新取框，不能接回原坐标的结果。
    if pending_ocr is not None and dialog.pages[0].correction:
        pending_ocr[1].cancelled.set()
        pending_ocr = None
    # 只接力首次交来的截图证据，不能在结构失败重试、改框或换图后再次替换来源。
    capture_state = (dialog.session.states[0] if len(dialog.pages) == 1 and isinstance(dialog.pages[0], ImagePage)
                     and dialog.pages[0].results else None)
    relay = pending_ocr
    relay_state = dialog.session.states[0] if relay is not None and dialog.session.states else None
    if relay is not None and (relay_state is None or relay[1].cancelled.is_set()):
        relay = None
        relay_state = None

    def disconnect_relay():
        nonlocal relay, relay_state
        if relay is None:
            return None
        service, req = relay
        relay = None
        relay_state = None
        service.stage.disconnect(on_relay_stage)
        service.finished.disconnect(on_relay_finished)
        return req

    def cancel_relay():
        req = disconnect_relay()
        if req is not None:
            req.cancelled.set()

    def on_relay_stage(req, stage):
        if relay is None or req is not relay[1]:
            return
        if not dialog.session.states or dialog.session.states[0] is not relay_state or req.cancelled.is_set():
            cancel_relay()
            return
        if stage in STAGES:
            dialog.set_stage(stage, 0)

    def on_relay_finished(req, results, error):
        if relay is None or req is not relay[1]:
            return
        state = relay_state
        disconnect_relay()
        if not dialog.pages or not dialog.session.states or dialog.session.states[0] is not state:
            return
        state.queued = False
        if req.cancelled.is_set():
            dialog.show_error("已取消识别，可重试此页。", 0)
            return
        if error:
            dialog.show_error(error, 0)
            return
        dialog.apply_text_results(results, 0, dialog.pages[0].render())
        if not state.analyzed and not state.queued:
            state.queued = True
            _submit_page(dialog, 0, foreground=True, recover_capture=True)

    if relay is not None:
        relay_state.queued = True
        relay[0].stage.connect(on_relay_stage)
        relay[0].finished.connect(on_relay_finished)

    def closed():
        cancel_relay()
        request = _active.pop(dialog, None)
        if request is not None:
            request.cancelled = True
        if isinstance(_service, _Service):
            _service.cancel_dialog(dialog)

    def submit():
        nonlocal capture_state
        if relay is not None and (not dialog.session.states or dialog.session.states[0] is not relay_state):
            cancel_relay()
        if isinstance(_service, _Service):
            _service.cancel_dialog(dialog, stale_only=True)
        else:
            request = _active.get(dialog)
            if request is not None:
                if dialog.session.states[request.page] is not request.state or not request.state.queued:
                    request.cancelled = True
        index = dialog.session.index
        if not 0 <= index < len(dialog.session.states):
            return
        state = dialog.session.states[index]
        need_fallback = (state.fallback_deferred and not state.error
                         and getattr(dialog, "mode", None) == "table" and state.regions is None)
        # 当前页尚未分析、有改框重算或需按需补跑兜底结构时，作为前台请求优先插队或原地升级。
        # 先确认目标页确实可升格或需新提交，再清理同窗旧待执行页，避免切到失败页时断链停排。
        if (not state.analyzed and not state.error) or state.regions is not None or need_fallback:
            if relay is not None and index == 0 and state is relay_state:
                return
            if need_fallback:
                state.queued = True
                if isinstance(_service, _Service) and _service.has_page_request(dialog, index):
                    _service.promote(dialog, index)
                    return
                dialog.set_stage("structure", index)
                _submit_page(dialog, index, foreground=True)
                return
            if state.queued:
                if isinstance(_service, _Service) and _service.promote(dialog, index):
                    _service.drop_stale_queued(dialog, index)
                return
            if isinstance(_service, _Service):
                _service.drop_stale_queued(dialog, index)
            if state.regions is None:
                taken = dialog.take_next_page()
                if taken is not None:
                    recover = capture_state is state
                    capture_state = None
                    _submit_page(dialog, taken, foreground=True, recover_capture=recover)
                    return
            state.queued = True
            _submit_page(dialog, index, foreground=True)
            return
        if isinstance(_service, _Service) and _service._has_dialog_request(dialog):
            return
        request = _active.get(dialog)
        if request is not None and not request.cancelled and dialog.session.states[request.page] is request.state and request.state.queued:
            return
        _submit_next(dialog)

    dialog.finished.connect(closed)
    dialog.destroyed.connect(closed)
    dialog.analysisRequested.connect(submit)
    dialog.filesRequested.connect(lambda paths: _open_files(dialog, paths))


def _open(pages, *, text_document=None, pending_ocr=None, initial_mode="text"):
    dialog = TableDialog(pages, text_document=text_document, initial_mode=initial_mode)
    _connect_workbench(dialog, pending_ocr=pending_ocr)
    _documents.add(dialog)
    dialog.destroyed.connect(lambda: _documents.remove(dialog))
    if not pages:
        dialog.pasteRequested.connect(lambda: _paste_document(dialog))
        dialog.recent.opened.connect(lambda path: _open_recent(dialog, path))
        dialog.recent.cleared.connect(lambda: _save_recent(dialog.space.settings, []))
        dialog.set_recent_paths(_recent(dialog.space.settings))
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


def open_text_workbench(document, pixmap=None, parent=None):
    """复用已有文字文档构造共享窗口；由调用方显示，首次显示后才分析结构。"""
    image = document.image if pixmap is None else pixmap.toImage()
    pages = [] if image.isNull() else [ImagePage(image.copy(), document.raw_results)]
    dialog = TableDialog(pages, parent, text_document=document, topmost_key="window/ocr_topmost")
    _connect_workbench(dialog)
    return dialog


def open_table(image, results=None, *, text_document=None, pending_ocr=None, initial_mode="text"):
    """image 为 QImage/QPixmap；results 为同图已有的 OCR 结果，可省一次识别。

    text_document 复用同图已有的全文草稿；结构分析始终使用 results 的原始证据。
    pending_ocr 为同图进行中的识别任务交接句柄，工作台接力其结果而不重复 OCR。
    窗口独立于截图/贴图存在：截图会话结束后表格仍可继续校对。
    """
    image = image.toImage() if isinstance(image, QPixmap) else image
    if results is None and text_document is not None:
        results = text_document.raw_results
    return _open([ImagePage(image.copy(), results)], text_document=text_document,
                 pending_ocr=pending_ocr, initial_mode=initial_mode)


def open_document(parent=None, paths=None):
    """托盘和独立入口默认打开空工作台，拖到 EXE 或命令行传入的文件直接识别。"""
    if not paths:
        return _open([])
    return _load_files(parent, paths)


def _open_files(dialog, paths):
    if not paths:
        from settings import get_settings
        directory = get_settings().value("document/open_dir", "") or QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        paths, _ = QFileDialog.getOpenFileNames(dialog, "识别文档", directory, OPEN_FILTER)
        if not paths:
            show_toast("已取消选择文件")
            return
    _load_files(dialog, paths, current=dialog if dialog.is_upload else None)


def _paste_document(dialog):
    clipboard = QApplication.clipboard()
    mime = clipboard.mimeData()
    if mime and mime.hasUrls():
        paths = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
        files = [str(path) for path in paths if path.suffix.lower() in FILE_SUFFIXES and path.is_file()]
        pages, problems = collect_pages(files, QApplication.instance())
        if pages:
            _show_files(pages, problems, dialog)
            return
    if mime and mime.hasImage():
        image = clipboard.image()
        if not image.isNull():
            dialog.load_document([ImagePage(image, label="剪贴板图片")])
            return
    show_toast("剪贴板中没有可识别的图片或 PDF")


def _recent(settings):
    return [Path(path) for path in settings.value("document/recent", [], type=list)]


def _save_recent(settings, paths):
    recent = list(dict.fromkeys(paths))[:5]
    settings.setValue("document/recent", [str(path) for path in recent])
    for dialog in _documents:
        if dialog.is_upload:
            dialog.set_recent_paths(recent)


def _open_recent(dialog, path):
    if not path.is_file():
        settings = dialog.space.settings
        _save_recent(settings, [item for item in _recent(settings) if item != path])
        show_toast("文件已移动或删除，已从最近记录移除")
        return
    _load_files(dialog, [str(path)], current=dialog)


def _load_files(parent, paths, *, current=None):
    pages, problems = collect_pages(paths, QApplication.instance())
    if not pages:
        show_message(parent, "无法识别文档", "\n".join(problems) or "所选文件里没有可识别的页面。")
        return None
    return _show_files(pages, problems, current)


def _show_files(pages, problems, current):
    if current is None:
        dialog = _open(pages)
    else:
        dialog = current
        dialog.load_document(pages)
    for pdf in {page.source for page in pages if isinstance(page.source, QPdfDocument)}:
        # PDF 句柄跟着窗口走，关窗即释放文件。
        pdf.setParent(dialog)
    settings = dialog.space.settings
    opened = [Path(os.path.abspath(page.path)) for page in pages if page.index == 0]
    settings.setValue("document/open_dir", str(opened[0].parent))
    _save_recent(settings, opened + _recent(settings))
    if problems:
        show_message(dialog, "部分文件已跳过", "\n".join(problems))
    return dialog
