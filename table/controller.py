"""后台表格分析服务与窗口入口。"""

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, QThread, Signal, Slot
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QApplication, QFileDialog

from ui import show_message, show_toast
from .analysis import analyze
from .dialog import TableDialog
from .pages import FILE_SUFFIXES, OPEN_FILTER, FilePage, ImagePage, collect_pages
from .pdf_text import read_pdf_text


@dataclass
class _Request:
    image: QImage
    results: object
    dialog: object = field(repr=False)
    page: int = 0
    tokens: object = None   # 改框后重新分析：整页文字框已有，不再 OCR
    regions: object = None  # 用户框选的区域；None 时自动找表
    cancelled: bool = False
    state: object = field(default=None, repr=False)
    pdf_source: tuple | None = field(default=None, repr=False)


class _Worker(QObject):
    stage = Signal(object, str)
    recognized = Signal(object, object)
    finished = Signal(object, object, str)

    @Slot(object)
    def run(self, request):
        if request.cancelled:
            return
        try:
            def stage_changed(stage):
                self.stage.emit(request, stage)

            if request.pdf_source is not None:
                request.results = read_pdf_text(*request.pdf_source, request.image, on_stage=stage_changed)
            result = analyze(request.image, request.results, on_stage=stage_changed,
                             tokens=request.tokens, regions=request.regions,
                             on_results=lambda results: self.recognized.emit(request, results))
        except Exception as exc:
            logging.exception("表格识别失败")
            message = ("缺少识别组件，请重新解压完整安装包后重试。" if isinstance(exc, FileNotFoundError)
                       else "请重试。若反复出现，请重启程序。")
            self.finished.emit(request, None, message)
        else:
            self.finished.emit(request, result, "")


class _Service(QObject):
    """单线程串行：OCR 与 SLANet 会话都不并发调用。"""
    requested = Signal(object)

    def __init__(self, app):
        super().__init__(app)
        self._thread = QThread(self)
        self._worker = _Worker()
        self._worker.moveToThread(self._thread)
        self.requested.connect(self._worker.run)
        self._worker.stage.connect(self._stage)
        self._worker.recognized.connect(self._recognized)
        self._worker.finished.connect(self._finished)
        self._thread.finished.connect(self._worker.deleteLater)
        app.aboutToQuit.connect(self.shutdown)
        # 离屏复核只驱动 processEvents，不进 exec 也就没有 aboutToQuit。
        app.destroyed.connect(self.shutdown)
        self._thread.start()

    @Slot(object, str)
    def _stage(self, request, stage):
        if not request.cancelled:
            request.dialog.set_stage(stage, request.page)

    @Slot(object, object)
    def _recognized(self, request, results):
        if request.cancelled:
            return
        # 结构失败也保留首次识别的真实结果，重试和模式切换都不必再跑 OCR。
        request.dialog.apply_text_results(results, request.page, request.image)

    @Slot(object, object, str)
    def _finished(self, request, result, error):
        if request.cancelled:
            return
        if error:
            request.dialog.show_error(error, request.page)
        else:
            request.dialog.apply_analysis(*result, page=request.page)
        _submit_next(request.dialog)

    def shutdown(self):
        # ONNX 同步调用不能强杀；退出时等它释放模型。
        self._thread.quit()
        self._thread.wait()


_service = None
_documents = set()  # 空窗口和已完成识别的窗口也要持有到关闭，托盘和独立入口都不保留返回值。
_active = {}  # 窗口 -> 正在分析的请求；关窗时作废


def _submit_next(dialog):
    """多页逐页送去分析，一次只占一页图像的内存。"""
    global _service
    index = dialog.take_next_page()
    if index is None:
        _active.pop(dialog, None)
        return
    page = dialog.pages[index]
    try:
        image = page.render().copy()
    except ValueError as exc:
        dialog.show_error(str(exc), index)
        _submit_next(dialog)
        return
    tokens, regions = dialog.page_request(index)
    if page.results is not None or tokens is not None:
        dialog.set_stage("structure", index)
    request = _Request(image, page.results, dialog, index, tokens=tokens, regions=regions, state=dialog._states[index])
    if isinstance(page, FilePage) and page.results is None and tokens is None:
        request.pdf_source = page.pdf_source()
    _active[dialog] = request
    if _service is None:
        _service = _Service(QApplication.instance())
    _service.requested.emit(request)


def _connect_analysis(dialog):
    def closed():
        request = _active.pop(dialog, None)
        if request is not None:
            request.cancelled = True

    def submit():
        request = _active.get(dialog)
        if request is not None:
            # 当前任务的页已被替换，旧图的文字和结构回调都不能进入新页。
            if dialog._states[request.page] is request.state and request.state.queued:
                return
            request.cancelled = True
        _submit_next(dialog)

    dialog.finished.connect(closed)
    dialog.destroyed.connect(closed)
    dialog.analysisRequested.connect(submit)


def _open(pages, *, text_document=None):
    dialog = TableDialog(pages, text_document=text_document, initial_mode="table")
    _connect_analysis(dialog)
    if dialog._file_document:
        _documents.add(dialog)
        dialog.destroyed.connect(lambda: _documents.remove(dialog))
        dialog.filesRequested.connect(lambda paths: _open_files(dialog, paths))
        if not pages:
            dialog.pasteRequested.connect(lambda: _paste_document(dialog))
            dialog.recent.opened.connect(lambda path: _open_recent(dialog, path))
            dialog.recent.cleared.connect(lambda: _save_recent(dialog.space.settings, []))
            dialog.set_recent_paths(_recent(dialog.space.settings))
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    if pages:
        _submit_next(dialog)
    return dialog


def open_text_workbench(document, pixmap=None, parent=None):
    """复用已有文字文档构造共享窗口；由调用方显示，首次显示后才分析结构。"""
    image = document.image if pixmap is None else pixmap.toImage()
    pages = [] if image.isNull() else [ImagePage(image.copy(), document.raw_results)]
    dialog = TableDialog(pages, parent, text_document=document)
    _connect_analysis(dialog)
    return dialog


def open_table(image, results=None, *, text_document=None):
    """image 为 QImage/QPixmap；results 为同图已有的 OCR 结果，可省一次识别。

    text_document 复用同图已有的全文草稿；结构分析始终使用 results 的原始证据。
    窗口独立于截图/贴图存在：截图会话结束后表格仍可继续校对。
    """
    image = image.toImage() if isinstance(image, QPixmap) else image
    if results is None and text_document is not None:
        results = text_document.raw_results
    return _open([ImagePage(image.copy(), results)], text_document=text_document)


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
    _load_files(dialog, paths, current=dialog if not dialog.pages else None)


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
        if not dialog.pages:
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
