"""只读翻译快照。每进程共用一个客户端，窗口只消费本次任务的信号。"""

import csv
from io import StringIO
from threading import Event
from time import monotonic

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QThread, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from styles import tokens as T
from .dialogs import BaseDialog
from .icons import tinted_icon
from .theme import subscribe_theme


def translation_installed():
    from translation import TranslationError, is_installed
    try:
        return is_installed(), ""
    except (OSError, TranslationError) as exc:
        return False, str(exc)


class _Session(QObject):
    packageChanged = Signal()

    def __init__(self, app):
        super().__init__(app)
        from translation import TranslationClient
        self.client = TranslationClient()
        self.package_action = ""
        self.package_message = ""
        self.package_success = True
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.preload = QThreadPool(self)
        self.warming = None
        self.active = None
        self.idle = QTimer(self, singleShot=True, interval=300_000)
        self.idle.setTimerType(Qt.PreciseTimer)
        self.idle.timeout.connect(self.client.shutdown)
        app.aboutToQuit.connect(self.shutdown)

    def warmup(self, ocr_busy):
        if not self.active and not self.warming:
            self.warming = _Warmup(ocr_busy)
            self.warming.start()

    def submit(self, task):
        if self.active:
            if self.active.action:
                task.finished.emit("正在管理离线包，请稍后重试。", False)
                return
            if (isinstance(self.active, _Translate) and isinstance(task, _Translate)
                    and not self.active.cancel.is_set()):
                task.finished.emit("另一窗口正在翻译，请先取消或稍后重试。", False)
                return
            if self.active is not self.warming:
                self.active.cancel.set()
        if task.action and self.warming:
            self.warming.cancel.set()
        self.idle.stop()
        self.active = task
        task.setParent(self)
        task.finished.connect(self._finished)
        if task.action:
            self.package_action = task.action
            task.progress.connect(self._package_progress)
            messages = {"import": "正在准备导入…", "download": "正在连接下载源…", "discard": "正在清除下载缓存…"}
            self._package_progress(messages.get(task.action, "正在释放翻译内存…"))
        if task is self.warming:
            self.preload.start(task.execute)
        elif task.action and self.warming:
            # 包管理需等预热归还租约；前台翻译交给共享服务等待并复用模型。
            self.pool.start(lambda: self._after_warmup(task))
        else:
            self.pool.start(task.execute)

    def _after_warmup(self, task):
        self.preload.waitForDone()
        task.execute()

    @Slot(str)
    def _package_progress(self, message):
        self.package_message = message
        self.package_success = None
        self.packageChanged.emit()

    @Slot(str, bool)
    def _finished(self, message, success):
        task = self.sender()
        if task is self.warming:
            self.warming = None
        if task is self.active:
            self.active = None
            if task.action:
                self.package_message = message
                self.package_success = success
                self.packageChanged.emit()
        if not self.active and not self.warming:
            self.idle.start()
        task.deleteLater()

    @Slot()
    def shutdown(self):
        self.idle.stop()
        if self.active:
            self.active.cancel.set()
        if self.warming:
            self.warming.cancel.set()
        if self.preload.waitForDone(250) and self.pool.waitForDone(500):
            self.client.shutdown()
        else:
            self.pool.start(self.client.shutdown)


class TranslationTask(QObject):
    action = ""
    progress = Signal(str)
    finished = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.cancel = Event()

    @staticmethod
    def session():
        app = QApplication.instance()
        return app.findChild(_Session) or _Session(app)

    def start(self):
        session = self.session()
        self.client = session.client
        session.submit(self)

    def execute(self):
        from translation import TranslationError
        try:
            message = self.run()
        except TranslationError as exc:
            self.finished.emit(str(exc), False)
        else:
            self.finished.emit(message, True)


class _Warmup(TranslationTask):
    def __init__(self, ocr_busy):
        super().__init__()
        self.ocr_busy = ocr_busy

    def is_set(self):
        return self.cancel.is_set() or self.ocr_busy()

    def run(self):
        thread = QThread.currentThread()
        thread.setPriority(QThread.LowPriority)
        try:
            if not self.is_set():
                self.client.warmup(self)
        finally:
            thread.setPriority(QThread.NormalPriority)
        return ""


class _Translate(TranslationTask):
    updated = Signal(int, str, str, bool)

    def __init__(self, texts, direction, table):
        super().__init__()
        self.texts, self.direction, self.table = texts, direction, table

    def run(self):
        from translation import TranslationCancelled, TranslationError, integrity_warning, skip_reason
        warnings = []
        for index, text in enumerate(self.texts):
            if self.cancel.is_set():
                raise TranslationCancelled("已取消翻译。")
            prefix = f"第 {index + 1}/{len(self.texts)} 格 · " if self.table else ""
            if self.table and (reason := skip_reason(text)):
                self.updated.emit(index, text, "跳过 · " + reason, False)
                continue
            self.progress.emit(prefix + "正在翻译…")
            try:
                result = self._translate(index, text, prefix)
            except TranslationError as exc:
                raise TranslationError(prefix + str(exc)) from exc
            warning = integrity_warning(text, result)
            self.updated.emit(index, result, warning or "已翻译", bool(warning))
            if warning:
                warnings.append(warning)
        if warnings:
            raise TranslationError((f"{len(warnings)} 格有风险 · " if self.table else "") + warnings[0])
        return "翻译完成"

    def _translate(self, index, text, prefix):
        from translation import TranslationError, detect_direction, integrity_warning
        direction = self.direction or detect_direction(text)
        stages = {"verifying": "正在校验扩展包…", "loading": "正在加载模型…", "translating": "正在翻译…"}
        preview = ""
        last = 0

        def delta(chunk):
            nonlocal preview, last
            preview += chunk
            now = monotonic()
            if now - last >= .05:
                self.updated.emit(index, preview, "翻译中…", False)
                last = now

        try:
            return self.client.translate(
                text, *direction, self.cancel, on_delta=delta,
                on_stage=lambda stage: self.progress.emit(prefix + stages[stage]))
        except TranslationError as exc:
            # 真正的 host 已在返回前拦截风险译文，利用完整增量标记该格，继续检查其余格。
            if preview and integrity_warning(text, preview.strip()) == str(exc):
                return preview.strip()
            raise


class _Comparison(QTableWidget):
    def __init__(self, cells):
        super().__init__(len(cells), 4)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionMode(QTableWidget.NoSelection)
        self.setHorizontalHeaderLabels(["位置", "原文", "译文", "核对"])
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        for i, (_, _, label, text) in enumerate(cells):
            for column, value in enumerate((label, text, "", "")):
                self.setItem(i, column, QTableWidgetItem(value))

    def keyPressEvent(self, event):
        # Qt 在无选区时仍可能复制 currentIndex。
        if not event.matches(QKeySequence.Copy):
            super().keyPressEvent(event)


class TranslationPreview(BaseDialog):
    @staticmethod
    def dismiss(owner):
        for panel in owner.findChildren(TranslationPreview):
            if panel.isVisible():
                panel.close()
                return True
        return False

    @classmethod
    def from_editor(cls, owner, editor, selected=""):
        cursor = editor.textCursor()
        source = cursor.selectedText().replace("\u2029", "\n") or selected or editor.toPlainText()
        panel = cls(owner, text=source)
        editor.document_model.changed.connect(panel.close)
        panel.show()

    def __init__(self, owner, *, text="", cells=(), extent=None):
        self.dismiss(owner)
        super().__init__(owner)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("离线翻译 · 只读预览")
        self.resize(*T.TRANSLATION_SIZE)
        owner.installEventFilter(self)
        self.cells = cells
        self.extent = extent
        self._settings_dialog = None
        self.task = None
        self.risks = set()
        self.texts = tuple(cell[3] for cell in cells) if cells else (text,)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_4, T.SPACE_4, T.SPACE_4, T.SPACE_4)
        layout.setSpacing(T.SPACE_3)
        header = QHBoxLayout()
        title = QLabel("表格对照" if cells else "文字对照")
        title.setProperty("class", "grouptitle")
        header.addWidget(title)
        header.addStretch()
        self.direction = QComboBox()
        self.direction.setAccessibleName("翻译方向")
        self.direction.addItem("自动判断（中 ↔ 英）")
        self.direction.addItem("英 → 中", ("en", "zh"))
        self.direction.addItem("中 → 英", ("zh", "en"))
        header.addWidget(self.direction)
        layout.addLayout(header)
        if cells:
            self.output = _Comparison(cells)
            layout.addWidget(self.output, 1)
        else:
            row = QHBoxLayout()
            for label in ("原文", "译文"):
                column = QVBoxLayout()
                column.addWidget(QLabel(label))
                view = QPlainTextEdit()
                view.setReadOnly(True)
                view.setTextInteractionFlags(Qt.NoTextInteraction)
                view.setContextMenuPolicy(Qt.NoContextMenu)
                view.setAccessibleName(label)
                view.setTabChangesFocus(True)
                column.addWidget(view)
                row.addLayout(column)
                if label == "原文":
                    view.setPlainText(text)
                else:
                    self.output = view
            layout.addLayout(row, 1)
        self.status = QLabel()
        self.error = QLabel()
        self.error.setProperty("class", "error")
        for label in (self.status, self.error):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        note = QLabel("数字一致不代表否定与术语完全正确，请人工核对。")
        note.setProperty("class", "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        self.settings = QPushButton("设置 → 文字识别")
        self.settings.clicked.connect(self._settings)
        actions.addWidget(self.settings)
        actions.addStretch()
        self.retry = QPushButton("重新翻译")
        self.retry.clicked.connect(self._start)
        self.cancel = QPushButton("取消翻译")
        self.cancel.clicked.connect(self._cancel)
        self.copy = QPushButton("复制译文（TSV）" if cells else "复制译文")
        self.copy.setProperty("class", "primary")
        self.copy.clicked.connect(self._copy)
        for button in (self.retry, self.cancel, self.copy):
            actions.addWidget(button)
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        subscribe_theme(self._theme)
        self._session = TranslationTask.session()
        self._session.packageChanged.connect(self._package_changed)
        self.direction.currentIndexChanged.connect(self._start)
        self._start()

    def showEvent(self, event):
        super().showEvent(event)
        bounds = self.parentWidget().screen().availableGeometry()
        self.resize(self.size().boundedTo(bounds.size().shrunkBy(self.windowHandle().frameMargins())))
        frame = self.frameGeometry()
        frame.moveCenter(bounds.center())
        self.move(frame.topLeft())

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Hide and obj is self.parentWidget():
            self.close()
        return False

    def hideEvent(self, event):
        if self._settings_dialog is not None:
            for child in self._settings_dialog.findChildren(QDialog):
                if child.isVisible():
                    child.reject()
            self._settings_dialog.reject()
        self._cancel()
        super().hideEvent(event)

    @Slot(str)
    def _theme(self, mode):
        colors = T.THEMES[mode]
        icon = tinted_icon("copy", colors["primary_foreground"], icon=QIcon())
        self.copy.setIcon(tinted_icon("copy", colors["muted_foreground"], icon=icon, mode=QIcon.Disabled))
        self.copy.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        for index in self.risks:
            self.output.item(index, 3).setForeground(QColor(colors["error_text"]))

    def _settings(self):
        from settings import SettingsDialog
        dialog = SettingsDialog(self, apply_hotkeys=getattr(QApplication.instance(), "apply_hotkeys", None))
        dialog.show_translation()
        self._settings_dialog = dialog
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.finished.connect(self._settings_finished)
        dialog.open()

    @Slot()
    def _settings_finished(self):
        self._settings_dialog = None
        if self.isVisible() and not self.settings.isHidden():
            self._start()

    @Slot()
    def _package_changed(self):
        if not self.isVisible():
            return
        session = self._session
        if session.package_action in {"import", "download"}:
            if session.package_success is True:
                self._start()
            else:
                self._cancel()
                failed = session.package_success is False
                can_retry = failed and translation_installed()[0]
                self.settings.setVisible(not can_retry)
                self._state(session.package_message, error=failed)
        elif session.package_action == "uninstall" and session.package_success:
            self._start()

    def _cancel(self):
        if self.task:
            self.task.cancel.set()
            self.task = None
            self._state("已取消翻译")

    def _state(self, message, error=False):
        self.status.setText(message if not error else "")
        self.status.setVisible(not error)
        self.error.setText(message if error else "")
        self.error.setVisible(error)
        self.cancel.setVisible(bool(self.task))
        self.retry.setVisible(not self.task and self.settings.isHidden())
        self.copy.setEnabled(False)

    def _start(self):
        self._cancel()
        for index in self.risks:
            self.output.item(index, 3).setData(Qt.ForegroundRole, None)
        self.risks.clear()
        if self.cells:
            for i in range(len(self.cells)):
                self.output.item(i, 2).setText("")
                self.output.item(i, 3).setText("")
        else:
            self.output.clear()
        session = self._session
        if session.package_action in {"import", "download"} and session.package_success is None:
            self.settings.show()
            self._state(session.package_message)
            return
        installed, error = translation_installed()
        self.settings.setVisible(not installed)
        if not installed and session.package_action in {"import", "download"} and session.package_success is False:
            error = session.package_message
        if not installed:
            self._state(error or "未安装离线翻译扩展包，请在设置中下载或导入本地 ZIP。", bool(error))
            return
        self.task = _Translate(self.texts, self.direction.currentData(), bool(self.cells))
        self.task.updated.connect(self._update)
        self.task.progress.connect(self._progress)
        self.task.finished.connect(self._finished)
        self._state("正在准备翻译…")
        self.task.start()

    @Slot(str)
    def _progress(self, message):
        if self.sender() is self.task:
            self.status.setText(message)

    @Slot(int, str, str, bool)
    def _update(self, index, result, note, risk):
        if self.sender() is not self.task:
            return
        if self.cells:
            self.output.item(index, 2).setText(result)
            self.output.item(index, 3).setText(note)
            self.output.scrollToItem(self.output.item(index, 2))
            if risk:
                self.risks.add(index)
                self._theme(QApplication.instance().property("theme_mode"))
        else:
            scroll = self.output.verticalScrollBar()
            top, follow = scroll.value(), scroll.value() == scroll.maximum()
            self.output.setPlainText(result)
            scroll.setValue(scroll.maximum() if follow else top)

    @Slot(str, bool)
    def _finished(self, message, success):
        if self.sender() is not self.task:
            return
        cancelled = self.task.cancel.is_set()
        self.task = None
        self._state("已取消翻译" if cancelled else message, not success and not cancelled)
        self.copy.setEnabled(success and not cancelled and not self.risks)

    def _copy(self):
        if self.cells:
            rows, columns, *_ = zip(*self.cells)
            top, left = min(rows), min(columns)
            bottom, right = self.extent or (max(rows) + 1, max(columns) + 1)
            grid = [[""] * (right - left) for _ in range(top, bottom)]
            for index, (r, c, _, _) in enumerate(self.cells):
                grid[r - top][c - left] = self.output.item(index, 2).text()
            stream = StringIO(newline="")
            csv.writer(stream, delimiter="\t", lineterminator="\r\n").writerows(grid)
            text = stream.getvalue()
        else:
            text = self.output.toPlainText()
        QApplication.clipboard().setText(text)
        self.status.setText("已复制译文")
