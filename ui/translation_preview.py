"""只读翻译快照。每进程共用一个客户端，窗口只消费本次任务的信号。"""

import csv
from io import StringIO
import logging
from os.path import commonprefix
from threading import Event

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QThread, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu,
    QPlainTextEdit, QTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout,
)

from styles import tokens as T
from .menu import menu_icon
from .icons import tinted_icon
from .theme import subscribe_theme


def translation_installed():
    from translation import TranslationError, is_installed
    try:
        return is_installed(), ""
    except OSError:
        logging.exception("无法读取离线翻译包")
        return False, "无法读取离线翻译包，请检查程序文件夹的读取权限。"
    except TranslationError as exc:
        exc.log_diagnostic("检查离线翻译包失败")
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
                task.finished.emit("正在管理离线翻译包，请稍后重试。", False)
                return
            if (isinstance(self.active, _Translate) and isinstance(task, _Translate)
                    and not self.active.cancel.is_set()):
                task.finished.emit("另一个窗口正在翻译，请稍候或先取消后再试。", False)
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

    @staticmethod
    def for_text(text, direction, parts):
        """划词长文分段调用同一客户端，方向判断、核对与取消仍按一份选区处理。"""
        return _Translate((text,), direction, False, parts=parts)

    def start(self):
        session = self.session()
        self.client = session.client
        session.submit(self)

    def execute(self):
        from translation import TranslationError
        try:
            message = self.run()
        except TranslationError as exc:
            exc.log_diagnostic("离线翻译任务失败")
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
    streamed = Signal(int, str)
    updated = Signal(int, str, str, bool)

    def __init__(self, texts, direction, table, *, parts=None):
        super().__init__()
        self.texts, self.direction, self.table = texts, direction, table
        self.parts = parts

    def run(self):
        from translation import TranslationCancelled, TranslationError, check_result, skip_reason
        warnings = 0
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
            checked = check_result(text, result)
            self.updated.emit(index, checked.text, checked.warning or "已翻译", bool(checked.warning))
            if checked.warning:
                if not self.table:
                    return checked.warning
                warnings += 1
        return f"已完成 · {warnings} 格待核对数字、金额符号、日期或编号" if warnings else "已完成"

    def _translate(self, index, text, prefix):
        from translation import detect_direction
        direction = self.direction or detect_direction(text)
        stages = {"verifying": "正在检查离线翻译包…", "loading": "正在启动离线翻译（首次较慢）…", "translating": "正在翻译…"}
        results = []
        for part in self.parts or (text,):
            # 模型会清除首尾空白。划词段间的原始分隔符只传给预览，不交给模型重写。
            leading = part[:len(part) - len(part.lstrip())] if self.parts else ""
            if leading:
                self.streamed.emit(index, leading)
                results.append(leading)
                part = part[len(leading):]
            if not part:
                continue
            body = part.rstrip() if self.parts else part
            results.append(self.client.translate(
                body, *direction, self.cancel, on_delta=lambda chunk: self.streamed.emit(index, chunk),
                on_stage=lambda stage: self.progress.emit(prefix + stages[stage])))
            if separator := part[len(body):]:
                self.streamed.emit(index, separator)
                results.append(separator)
        return "".join(results)


def _tsv(grid):
    stream = StringIO(newline="")
    csv.writer(stream, delimiter="\t", lineterminator="\r\n").writerows(grid)
    return stream.getvalue()


class _Comparison(QTableWidget):
    def __init__(self, cells, extent, spans):
        top, left = min(c[0] for c in cells), min(c[1] for c in cells)
        super().__init__(extent[0] - top, extent[1] - left)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalHeaderLabels([str(r + 1) for r in range(top, extent[0])])
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.entries = []
        for (r, c, label, text), (rows, columns) in zip(cells, spans):
            row, column = r - top, c - left
            self.setHorizontalHeaderItem(column, QTableWidgetItem(label.rstrip("0123456789")))
            item = QTableWidgetItem()
            item.setTextAlignment(Qt.AlignVCenter | (Qt.AlignRight if c else Qt.AlignLeft))
            self.setItem(row, column, item)
            self.entries.append(item)
            if rows > 1 or columns > 1:
                self.setSpan(row, column, rows, columns)

    def _selected_text(self):
        values = [item.text() for item in self.entries if item.isSelected()]
        if not any(value.strip() for value in values):
            return ""
        return values[0] if len(values) == 1 else _tsv([[value] for value in values])

    def _copy_selection(self):
        if text := self._selected_text():
            QApplication.clipboard().setText(text)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        copy = menu.addAction(menu_icon("copy"), "复制选中译文")
        copy.setShortcut(QKeySequence.Copy)
        copy.setEnabled(bool(self._selected_text()))
        copy.triggered.connect(self._copy_selection)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(event.globalPos())


class TranslationPreview(QFrame):
    dismissed = Signal()
    compactLayoutChanged = Signal()
    changed = Signal()

    @staticmethod
    def dismiss(owner):
        for panel in owner.findChildren(TranslationPreview):
            if panel.isVisible():
                panel.close()
                return True
        return False

    @classmethod
    def from_editor(cls, owner, editor, selected="", *, compact=False):
        cursor = editor.textCursor()
        source = cursor.selectedText().replace("\u2029", "\n") or selected or editor.toPlainText()
        panel = cls(owner, text=source, compact=compact)
        editor.document_model.changed.connect(panel.close)
        return panel

    def __init__(self, owner, *, text="", cells=(), extent=None, spans=(), compact=False):
        self.dismiss(owner)
        super().__init__(owner)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("TranslationPreview")
        self.setAccessibleName("参考译文")
        QShortcut(QKeySequence("Escape"), self, self.close)
        self.compact = compact
        self.spatial = owner.objectName() in ("OCRReview", "TableReviewPane")
        if self.spatial:
            self.setObjectName("ReferenceCard")
        owner.installEventFilter(self)
        self.cells = cells
        self.extent = extent
        self._settings_dialog = None
        self.task = None
        self._stream_key = None
        self._chunks = []
        self._refresh = QTimer(self, singleShot=True, interval=30)
        self._refresh.timeout.connect(self._flush_delta)
        self.hints = set()
        self.texts = tuple(cell[3] for cell in cells) if cells else (text,)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(T.SPACE_3, T.SPACE_2, T.SPACE_3, T.SPACE_2)
        layout.setSpacing(T.SPACE_2)
        self._header = header = QHBoxLayout()
        header.setSpacing(T.SPACE_2)
        self.title = title = QLabel("参考译文")
        title.setProperty("class", "grouptitle")
        header.addWidget(title)
        self.direction = QComboBox()
        self.direction.setAccessibleName("翻译方向")
        self.direction.addItem("自动检测")
        self.direction.addItem("英 → 中", ("en", "zh"))
        self.direction.addItem("中 → 英", ("zh", "en"))
        header.addWidget(self.direction)
        header.addStretch()
        self.collapse = QToolButton()
        self.collapse.setProperty("class", "ghost")
        self.collapse.setAccessibleName("收起译文")
        self.collapse.setToolTip("收起译文 (Esc)")
        self.collapse.clicked.connect(self.close)
        header.addWidget(self.collapse)
        layout.addLayout(header)
        if cells:
            self.output = _Comparison(cells, extent, spans)
        else:
            self.output = QTextEdit() if self.spatial else QPlainTextEdit()
            self.output.setReadOnly(True)
            self.output.setAccessibleName("译文")
            self.output.setTabChangesFocus(True)
        self.output.installEventFilter(self)
        self.direction.installEventFilter(self)
        layout.addWidget(self.output, 1)
        self.status = QLabel()
        self.status.setProperty("class", "muted")
        self.error = QLabel()
        self.error.setProperty("class", "error")
        for label in (self.status, self.error):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        self._actions = actions = QHBoxLayout()
        self.settings = QPushButton("打开设置")
        self.settings.clicked.connect(self._settings)
        actions.addWidget(self.settings)
        actions.addStretch()
        self.retry = QPushButton("重新翻译")
        self.retry.clicked.connect(self._start)
        self.cancel = QPushButton("取消翻译")
        self.cancel.clicked.connect(self._cancel)
        self.copy = QPushButton("复制译表" if cells else "复制译文")
        if cells:
            self.copy.setToolTip("复制译文表格，可直接粘贴到 Excel / WPS")
        self.copy.setProperty("class", "primary")
        self.copy.clicked.connect(self._copy)
        actions.addWidget(self.retry)
        actions.addWidget(self.cancel)
        if not self.spatial:
            actions.addWidget(self.copy)
        if self.spatial:
            self.output.setObjectName('ReferenceOutput')
            self.output.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.output.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.copy.setText("复制译表" if cells else "复制译文")
            self.copy.setProperty("class", "outline")
            header.insertWidget(header.count() - 1, self.copy)
            layout.setContentsMargins(16, 10, 16, 10)
            layout.addLayout(actions)
            for label in (self.status, self.error):
                actions.insertWidget(0, label, 1)
            self._header.setSpacing(8)
            layout.insertSpacing(1, 2)
            self.collapse.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
            self.collapse.setMinimumSize(0, 0)
        elif compact:
            layout.setContentsMargins(0, T.SPACE_2, 0, 0)
            self.copy.setProperty("class", "outline")
            self.copy.setToolTip("复制译文 (Ctrl+C)")
            self.collapse.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
            header.insertLayout(header.count() - 1, actions)
        else:
            layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        subscribe_theme(self._theme)
        self._session = TranslationTask.session()
        self._session.packageChanged.connect(self._package_changed)
        self.direction.currentIndexChanged.connect(self._start)
        self._start()

    def set_body_visible(self, visible):
        """矮屏切回原文时只收起译文正文和说明，保留任务与复制按钮。"""
        self.output.setVisible(visible)
        for label in (self.status, self.error):
            label.setVisible(visible and bool(label.text()))

    def _scale_header(self, scale):
        def px(n):
            return round(n * scale)

        layout = self.layout()
        layout.setContentsMargins(px(16), px(10), px(16), px(10))
        layout.setSpacing(px(8))
        self._header.setSpacing(px(8))
        self._header.setContentsMargins(px(34), 0, 0, 0)
        self._actions.setSpacing(px(8))
        self.direction.setFixedSize(px(110), px(T.WORKBENCH_PILL_HEIGHT))
        self.collapse.setFixedSize(px(T.WORKBENCH_PILL_HEIGHT), px(T.WORKBENCH_PILL_HEIGHT))
        self.collapse.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE) * scale)
        self.copy.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE) * scale)
        for button in (self.copy, self.settings, self.retry, self.cancel):
            button.setFixedSize(px(108 if button is self.copy else 90), px(T.WORKBENCH_PILL_HEIGHT))
        for widget in (self.title, self.status, self.error, self.copy, self.settings, self.retry, self.cancel):
            font = widget.font()
            size = T.FONT_SM if widget in (self.status, self.error) else T.FONT_MD
            font.setPixelSize(px(size))
            widget.setFont(font)

    def measure(self, width, scale, *, preview=False):
        # 不隐藏离屏的宿主，hideEvent 只用于真正撤销本次翻译。
        view = self.output
        if not preview:
            self._scale_header(scale)
        if self.cells:
            height = view.itemDelegate().fit(width - 32, scale)
        else:
            actual = round(width * scale) - 2 * round(16 * scale)
            if preview:
                document = view.document().clone(self)
                document.setTextWidth(actual)
                document.deleteLater()
            else:
                view.resize(actual, view.height())
                document = view.document()
            height = round(document.size().height()) + 6
        actions = any(not widget.isHidden() for widget in (self.retry, self.cancel, self.settings, self.status, self.error))
        return max(round(80 * scale), height) + round((132 if actions else 88) * scale)

    def place_card(self, card, top, end):
        self.setGeometry(card.x(), top, card.width(), max(0, end - top))
        self.layout().activate()
        self.output.verticalScrollBar().setValue(top - card.y())

    def eventFilter(self, obj, event):
        if obj is self.parentWidget():
            if event.type() == QEvent.Hide:
                self.close()
        elif event.type() == QEvent.KeyPress and event.matches(QKeySequence.Copy):
            # 原生表格会复制当前列，文本框无选区时也可能直接吃掉复制。
            self._copy_focused()
            event.accept()
            return True
        return False

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy):
            self._copy_focused()
            event.accept()
            return
        super().keyPressEvent(event)

    def _copy_focused(self):
        if self.cells and self.output.selectionModel().hasSelection():
            self.output._copy_selection()
        elif not self.cells and self.output.textCursor().hasSelection():
            self.output.copy()
        # 工作台的 Ctrl+C 只复制选区，完整译文走「复制译表 / 复制译文」。
        elif not self.spatial and self.copy.isEnabled():
            self._copy()

    def hideEvent(self, event):
        if self._settings_dialog is not None:
            for child in self._settings_dialog.findChildren(QDialog):
                if child.isVisible():
                    child.reject()
            self._settings_dialog.reject()
        self._cancel()
        super().hideEvent(event)
        self.dismissed.emit()

    @Slot(str)
    def _theme(self, mode):
        colors = T.THEMES[mode]
        role = "table_foreground" if self.spatial else "primary_foreground"
        color = T.GEMINI[mode]["text"] if self.compact else colors[role]
        icon = tinted_icon("copy", color, icon=QIcon())
        self.copy.setIcon(tinted_icon("copy", colors["muted_foreground"], icon=icon, mode=QIcon.Disabled))
        self.copy.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self.collapse.setIcon(tinted_icon("x", colors["muted_foreground"], T.ICON_SIZE))
        for index in self.hints:
            self.output.entries[index].setForeground(QColor(colors["muted_foreground"]))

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
            self._end_stream()
            self.task = None
            self._state("未完成 · 已取消翻译")

    def _state(self, message, error=False):
        self.status.setText(message if not error else "")
        self.status.setVisible(not error)
        self.error.setText(message if error else "")
        self.error.setVisible(error)
        if self.compact:
            self.copy.setText("复制已有译文" if message.startswith("未完成") else "复制译文")
        self.cancel.setVisible(bool(self.task))
        self.retry.setVisible(not self.task and self.settings.isHidden())
        if self.compact and self.isVisible():
            self.compactLayoutChanged.emit()
        if self.spatial:
            self.status.setVisible(not error and message != "已完成")
            self.retry.setVisible(not self.task and self.settings.isHidden() and message != "已完成")
            self.changed.emit()

    def _start(self):
        self._cancel()
        self.copy.setEnabled(False)
        for index in self.hints:
            self.output.entries[index].setData(Qt.ForegroundRole, None)
        self.hints.clear()
        if self.cells:
            for i in range(len(self.cells)):
                self.output.entries[i].setText("")
                self.output.entries[i].setData(Qt.UserRole, "")
                self.output.entries[i].setToolTip("")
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
            self._state(error or "尚未安装离线翻译包，请前往设置下载或导入本地 ZIP。", bool(error))
            return
        self.task = _Translate(self.texts, self.direction.currentData(), bool(self.cells))
        self.task.streamed.connect(self._delta)
        self.task.updated.connect(self._update)
        self.task.progress.connect(self._progress)
        self.task.finished.connect(self._finished)
        self._state("未完成 · 正在准备翻译…")
        self.task.start()

    @Slot(str)
    def _progress(self, message):
        if self.sender() is self.task:
            self.status.setText("未完成 · " + message)

    @Slot(int, str)
    def _delta(self, index, chunk):
        task = self.sender()
        if task is not self.task:
            return
        # 每格首段立即显示，之后只启动一次短计时，持续输出也不会推迟刷新。
        key = (task, index)
        if key != self._stream_key:
            self._end_stream()
            self._stream_key = key
            self._chunks.append(chunk)
            self._flush_delta()
        else:
            self._chunks.append(chunk)
            if not self._refresh.isActive():
                self._refresh.start()

    def _flush_delta(self):
        _, index = self._stream_key
        self._render_result(index, "".join(self._chunks), "未完成", False)

    def _end_stream(self, *, final=False):
        # 成功时直接使用服务返回的完整译文，取消或断流才需要补出尾段。
        if self._refresh.isActive():
            self._refresh.stop()
            if not final:
                self._flush_delta()
        self._stream_key = None
        self._chunks.clear()

    @Slot(int, str, str, bool)
    def _update(self, index, result, note, hint):
        if self.sender() is not self.task:
            return
        self._end_stream(final=True)
        self._render_result(index, result, note, hint)

    def _render_result(self, index, result, note, hint):
        if self.cells:
            self.output.entries[index].setText(result)
            label = self.output.entries[index]
            label.setData(Qt.UserRole, "可对照原文" if hint else note)
            _, _, position, source = self.cells[index]
            label.setToolTip(f"{position} · {source}\n{note}")
            if hint:
                self.hints.add(index)
                mode = QApplication.instance().property("theme_mode")
                label.setForeground(QColor(T.THEMES[mode]["muted_foreground"]))
            if result.strip():
                self.copy.setEnabled(True)
        else:
            self._append_text(result)
            self.copy.setEnabled(bool(result.strip()))

        self.changed.emit()

    def _append_text(self, result):
        # 与 QTextDocument.toPlainText 使用相同的换行和不换行空格表示。
        result = result.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
        current = self.output.toPlainText()
        if result == current:
            return
        scroll = self.output.verticalScrollBar()
        top = scroll.value()
        selected = self.output.textCursor()
        anchor, position = selected.anchor(), selected.position()
        follow = not selected.hasSelection() and top == scroll.maximum()

        # 服务收尾会 strip，先减去前导空白，再仅替换公共前缀之后的尾段。
        leading = 0 if result[:1].isspace() else len(current) - len(current.lstrip())
        kept = current[leading:]
        if not result.startswith(kept):
            kept = commonprefix((kept, result))
        cursor = QTextCursor(self.output.document())
        if leading:
            cursor.setPosition(leading, QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
        # Python 下标按码点计数，Qt 选区按 UTF-16 单元计数，保留原来的拖选方向。
        end = len(kept.encode("utf-16-le")) // 2
        cursor.setPosition(end)
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.insertText(result[len(kept):])
        if anchor != position:
            selected.setPosition(max(0, min(anchor - leading, end)))
            selected.setPosition(max(0, min(position - leading, end)), QTextCursor.KeepAnchor)
            self.output.setTextCursor(selected)
        scroll.setValue(scroll.maximum() if follow else top)

    @Slot(str, bool)
    def _finished(self, message, success):
        if self.sender() is not self.task:
            return
        self._end_stream()
        cancelled = self.task.cancel.is_set()
        self.task = None
        if cancelled:
            self._state("未完成 · 已取消翻译")
        elif not success:
            self._state("未完成 · " + message, error=True)
        else:
            self._state(message)

    def _copy(self):
        if self.cells:
            rows, columns, *_ = zip(*self.cells)
            top, left = min(rows), min(columns)
            bottom, right = self.extent or (max(rows) + 1, max(columns) + 1)
            grid = [[""] * (right - left) for _ in range(top, bottom)]
            for index, (r, c, _, _) in enumerate(self.cells):
                grid[r - top][c - left] = self.output.entries[index].text()
            text = _tsv(grid)
        else:
            text = self.output.toPlainText()
        if text.strip():
            QApplication.clipboard().setText(text)
