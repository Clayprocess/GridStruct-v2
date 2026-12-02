"""文字快照的独立翻译窗口；后台任务不持有或修改 OCR 文档。"""

from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRect, QRunnable, QSize, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QPushButton,
    QPlainTextEdit, QToolButton, QVBoxLayout,
)

from styles import tokens as T
from ui import BaseDialog, show_toast, tinted_icon
from .service import MAX_INPUT_CHARS, TranslationCancelled, TranslationError, TranslationService


class _TaskSignals(QObject):
    finished = Signal(str, str)


class _Task(QRunnable):
    def __init__(self, operation, cancel):
        super().__init__()
        self.signals = _TaskSignals()
        self.operation, self.cancel = operation, cancel

    def run(self):
        try:
            value = self.operation()
        except TranslationCancelled:
            self.signals.finished.emit("cancelled", "已取消，原文保持不变")
        except TranslationError as error:
            self.signals.finished.emit("error", str(error))
        except Exception:
            # 后台边界必须交回失败状态；不把可能含原文的异常或运行时输出写进日志。
            self.signals.finished.emit("error", "操作失败，请重试或重新导入经校验的离线模型包。")
        else:
            if self.cancel.is_set():
                self.signals.finished.emit("cancelled", "已取消，原文保持不变")
            else:
                self.signals.finished.emit("success", value)


class TranslationDialog(BaseDialog):
    def __init__(self, text, parent=None, *, selection=False, service=None, compact=False, source_label=None):
        super().__init__(parent)
        self.setWindowTitle("离线翻译")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._compact = compact
        if compact:
            self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            self.resize(360, 260)
            self.setMinimumSize(320, 240)
        else:
            self.resize(720, 640)
            self.setMinimumSize(520, 500)
        self._service = service if service is not None else TranslationService()
        self._worker = None
        self._cancel_event = None
        self._closed = False
        self._operation = ""
        self._text = text
        self._valid_input = bool(text.strip()) and len(text) <= MAX_INPUT_CHARS

        layout = QVBoxLayout(self)
        margin = T.SPACE_3 if compact else T.SPACE_4
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(T.SPACE_1 if compact else T.SPACE_3)
        title = QLabel("离线翻译" if compact else "中英离线翻译")
        title.setProperty("class", "title")
        title_row = QHBoxLayout()
        title_row.addWidget(title, 1)
        layout.addLayout(title_row)
        note = QLabel("文字仅在本机处理；译文单独查看和复制，不改动识别原文或编辑草稿。")
        note.setWordWrap(True)
        note.setProperty("class", "muted")
        if not compact:
            layout.addWidget(note)
        row = QHBoxLayout()
        self._source_label = QLabel(source_label if source_label is not None
                                   else f"本次{'选中文字' if selection else '全文'} · {len(text)} 字")
        self._source_label.setWordWrap(True)
        self._source_label.setVisible(not compact)
        row.addWidget(self._source_label, 1)
        self._direction = QComboBox()
        self._direction.setAccessibleName("翻译方向")
        self._direction.addItem("中文 → 英文", "en")
        self._direction.addItem("英文 → 中文", "zh")
        self._direction.setCurrentIndex(0 if any("\u3400" <= char <= "\u9fff" for char in text) else 1)
        if compact:
            title_row.addWidget(self._direction)
            self._close = QToolButton()
            self._close.setProperty("class", "ghost")
            self._close.setToolTip("关闭译文 (Esc)")
            self._close.setAccessibleName("关闭译文")
            mode = QApplication.instance().property("theme_mode") or "light"
            self._close.setIcon(tinted_icon("x", T.THEMES[mode]["foreground"], 16))
            self._close.setIconSize(QSize(16, 16))
            self._close.clicked.connect(self.close)
            title_row.addWidget(self._close)
        else:
            row.addWidget(self._direction)
        layout.addLayout(row)
        self._source = QPlainTextEdit()
        self._source.setAccessibleName("本次翻译的原文快照")
        self._source.setReadOnly(True)
        self._source.setPlainText(text)
        if compact:
            self._source.setFixedHeight(48)
            # 卡片旁已经显示原图选区；快照仍保留，但不重复占用译文空间。
            self._source.hide()
        layout.addWidget(self._source, 1)
        result_row = QHBoxLayout()
        if not compact:
            result_row.addWidget(QLabel("译文"), 1)
        self._copy = QPushButton("复制译文")
        self._copy.setProperty("class", "outline")
        self._copy.setEnabled(False)
        self._copy.clicked.connect(self._copy_result)
        if not compact:
            result_row.addWidget(self._copy)
        layout.addLayout(result_row)
        self._result = QPlainTextEdit()
        self._result.setAccessibleName("翻译结果")
        self._result.setReadOnly(True)
        self._result.setPlaceholderText("选择方向后点击“翻译”。译文请结合原文核对。")
        layout.addWidget(self._result, 1)
        self._status = QLabel()
        self._status.setWordWrap(True)
        if compact:
            self._status.setProperty("class", "muted")
        self._status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self._status)
        actions = QHBoxLayout()
        self._import = QPushButton("导入模型" if compact else "导入离线模型包")
        self._import.setProperty("class", "outline")
        self._import.setEnabled(self._service.enabled)
        self._import.clicked.connect(self._choose_package)
        actions.addWidget(self._import)
        actions.addStretch()
        self._cancel = QPushButton("取消")
        self._cancel.setProperty("class", "outline")
        self._cancel.setEnabled(False)
        self._cancel.clicked.connect(self._cancel_operation)
        actions.addWidget(self._cancel)
        self._translate = QPushButton("翻译")
        self._translate.setProperty("class", "primary")
        self._translate.setEnabled(self._valid_input and self._service.enabled)
        self._translate.clicked.connect(self._start_translation)
        actions.addWidget(self._translate)
        if compact:
            self._cancel.hide()
            self._copy.hide()
            actions.addWidget(self._copy)
        layout.addLayout(actions)
        self._direction.currentIndexChanged.connect(self._direction_changed)
        self._show_ready_status()
        QApplication.instance().aboutToQuit.connect(self._cancel_operation)

    def _show_ready_status(self):
        if not self._service.enabled:
            self._status.setText("离线翻译尚未通过质量验收，当前版本暂不开放。")
        elif not self._text.strip():
            self._status.setText("没有可翻译的文字。请返回识别结果选择文字。")
        elif len(self._text) > MAX_INPUT_CHARS:
            self._status.setText(f"本次文字超过 {MAX_INPUT_CHARS} 字，请返回识别结果选择较短的片段。")
        else:
            try:
                self._status.setText(self._service.status())
            except TranslationError as error:
                self._status.setText(str(error))

    def _direction_changed(self):
        self._result.clear()
        self._copy.setEnabled(False)
        self._show_ready_status()
        if self._compact:
            self._copy.hide()
            self._translate.show()

    def _start_translation(self):
        if self._worker is not None or not self._valid_input or not self._service.enabled:
            return
        self._result.clear()
        self._copy.setEnabled(False)
        cancel = Event()
        operation = partial(self._service.translate, self._text, self._direction.currentData(), cancel)
        self._start(operation, cancel, "translate", "正在本机校验模型并翻译…可随时取消")

    def _choose_package(self):
        if self._worker is not None or not self._service.enabled:
            return
        filename, _filter = QFileDialog.getOpenFileName(self, "导入离线翻译模型包", "", "离线模型包 (*.zip)")
        if filename:
            cancel = Event()
            self._start(partial(self._service.install, Path(filename), cancel), cancel,
                        "install", "正在校验并安装模型包…可随时取消")

    def _start(self, operation, cancel, kind, message):
        self._cancel_event = cancel
        self._operation = kind
        self._worker = _Task(operation, cancel)
        self._worker.signals.finished.connect(self._finished)
        # 识别窗口销毁子窗口时不一定发 closeEvent，也要取消独立运行的任务。
        self.destroyed.connect(lambda _obj=None: cancel.set())
        self._direction.setEnabled(False)
        self._translate.setEnabled(False)
        self._import.setEnabled(False)
        self._cancel.setEnabled(True)
        if self._compact:
            self._import.hide()
            self._translate.hide()
            self._copy.hide()
            self._cancel.show()
        self._status.setText(message)
        QThreadPool.globalInstance().start(self._worker)

    def _cancel_operation(self):
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel.setEnabled(False)
            self._status.setText("正在取消…原文保持不变")

    @Slot(str, str)
    def _finished(self, state, value):
        # 关闭或取消与 queued signal 可能同帧发生，取消后的结果不能重新显示。
        if self._closed:
            return
        if self._cancel_event.is_set():
            state, value = "cancelled", "已取消，原文保持不变"
        self._worker = None
        self._cancel_event = None
        self._direction.setEnabled(True)
        self._translate.setEnabled(self._valid_input and self._service.enabled)
        self._import.setEnabled(self._service.enabled)
        self._cancel.setEnabled(False)
        if self._compact:
            translated = state == "success" and self._operation == "translate"
            self._cancel.hide()
            self._import.setVisible(state == "error")
            self._translate.setVisible(not translated)
            self._copy.setVisible(translated)
        if state == "success" and self._operation == "translate":
            self._result.setPlainText(value)
            self._copy.setEnabled(bool(value.strip()))
            self._status.setText("翻译完成 · 请核对编号、金额、否定词及术语")
        else:
            self._status.setText(value)

    def _copy_result(self):
        QApplication.clipboard().setText(self._result.toPlainText())
        show_toast("已复制译文")

    def done(self, result):
        self._closed = True
        if self._cancel_event is not None:
            self._cancel_event.set()
        super().done(result)

    def closeEvent(self, event):
        self._closed = True
        if self._cancel_event is not None:
            self._cancel_event.set()
        super().closeEvent(event)


def _card_geometry(anchor, size, available):
    """先试原文四侧；屏幕不足时才选择遮挡原文最少的位置。"""
    width, height = min(size.width(), available.width()), min(size.height(), available.height())

    def fit(x, y):
        return QRect(max(available.left(), min(x, available.right() - width + 1)),
                     max(available.top(), min(y, available.bottom() - height + 1)), width, height)

    positions = ((anchor.left(), anchor.bottom() + 9),
                 (anchor.right() + 9, anchor.top()),
                 (anchor.left() - width - 8, anchor.top()),
                 (anchor.left(), anchor.top() - height - 8))
    candidates = [fit(x, y) for x, y in positions]
    for candidate in candidates:
        if not candidate.intersects(anchor):
            return candidate
    return min(candidates, key=lambda candidate: candidate.intersected(anchor).width()
               * candidate.intersected(anchor).height())


class TranslationCard(TranslationDialog):
    """原地截图的轻量译文卡，沿用详情窗口的任务与取消生命周期。"""

    def __init__(self, text, parent=None, *, service=None):
        super().__init__(text, parent, selection=True, service=service, compact=True)

    def show_near(self, anchor_global):
        screen = QApplication.screenAt(anchor_global.center()) or self.screen()
        self.ensurePolished()
        self.layout().activate()
        size = self.size().expandedTo(self.minimumSizeHint())
        self.setGeometry(_card_geometry(anchor_global, size, screen.availableGeometry()))
        self.show()

    def paintEvent(self, event):
        super().paintEvent(event)
        # 无系统标题框的卡片仍须和原桌面的同色内容分开；颜色沿用主题 tokens。
        mode = QApplication.instance().property("theme_mode") or "light"
        painter = QPainter(self)
        painter.setPen(QPen(QColor(T.THEMES[mode]["border"]), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
