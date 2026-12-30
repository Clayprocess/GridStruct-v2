"""只读翻译快照。每进程共用一个客户端，窗口只消费本次任务的信号。"""

import csv
from io import StringIO
import logging
from os.path import commonprefix
from threading import Event

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QThread, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QKeySequence, QLinearGradient, QPainter, QPalette, QShortcut, QTextCursor, QTextLayout, QTextOption, QRegion
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu,
    QPlainTextEdit, QStyle, QStyleOptionViewItem, QTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from styles import tokens as T
from .delegates import WrappedCellDelegate
from .menu import menu_icon
from .primitives import AppButton, AppDropdown, StatusLabel
from .stream_motion import StreamEdge, StreamMotion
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
    partFinished = Signal()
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
            self.partFinished.emit()
            if separator := part[len(body):]:
                self.streamed.emit(index, separator)
                results.append(separator)
        return "".join(results)


def _tsv(grid):
    from table import spreadsheet_text
    stream = StringIO(newline="")
    csv.writer(stream, delimiter="\t", lineterminator="\r\n").writerows(map(spreadsheet_text, row) for row in grid)
    return stream.getvalue()


class StreamCellDelegate(WrappedCellDelegate):
    """仅改变正在翻译的格子的画笔，换行、选区和省略仍由原生样式绘制。"""

    def paint(self, painter, option, index):
        table = self.parent()
        if not table.alpha or index != table.front or option.state & QStyle.State_Selected:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = table.style()
        rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, table)
        margin = style.pixelMetric(QStyle.PM_FocusFrameHMargin, opt, table) + 1
        layout = QTextLayout(opt.text.replace("\n", "\u2028"), opt.font)
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.WordWrap)
        layout.setTextOption(wrap)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(rect.width() - 2 * margin)
        layout.endLayout()
        last = layout.lineAt(layout.lineCount() - 1)
        end = (rect.right() - margin if opt.displayAlignment & Qt.AlignRight
               else rect.left() + margin + round(last.naturalTextWidth()))
        y = round(rect.center().y() + (layout.lineCount() / 2 - 1) * last.height())
        region = QRegion(opt.rect)
        # 原生表格会把渐变画笔转成纯色。只分区重绘最后几个字，保留原生换行和行高。
        palette = opt.palette
        color = palette.text().color()
        for char, alpha in zip(reversed(opt.text), reversed(table.alpha)):
            width = opt.fontMetrics.horizontalAdvance(char)
            if char == "\n" or end - width < rect.left():
                break
            clip = opt.rect.intersected(QRect(end - width, y, width, round(last.height())))
            region -= QRegion(clip)
            painter.save()
            painter.setClipRect(clip, Qt.IntersectClip)
            color.setAlphaF(alpha)
            palette.setColor(QPalette.Text, color)
            opt.palette = palette
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, table)
            painter.restore()
            end -= width
        painter.save()
        painter.setClipRegion(region, Qt.IntersectClip)
        super().paint(painter, option, index)
        painter.restore()


class _Comparison(QTableWidget):
    def __init__(self, cells, extent, spans):
        top, left = min(c[0] for c in cells), min(c[1] for c in cells)
        super().__init__(extent[0] - top, extent[1] - left)
        self.alpha = []
        self.setItemDelegate(StreamCellDelegate(self))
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

    def show_edge(self, alpha):
        if self.alpha or alpha:
            self.alpha = alpha
            self.viewport().update(self.visualRect(self.front))

    def _selected_text(self):
        values = [item.text() for item in self.entries if item.isSelected()]
        if not any(value.strip() for value in values):
            return ""
        text = _tsv([[value] for value in values])
        return text.removesuffix("\r\n") if len(values) == 1 else text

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


class _Waiting(QLabel):
    def __init__(self, view):
        super().__init__("正在翻译…", view.viewport())
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()

    def sweep(self, phase, opacity):
        if not opacity:
            self.hide()
            return
        self.phase, self.opacity = phase, opacity
        if self.isHidden():
            self.adjustSize()
            self.move(T.SPACE_1, T.SPACE_1)
            self.show()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        color = self.palette().text().color()
        center = (self.phase * 1.8 - .4) * self.width()
        gradient = QLinearGradient(center - self.width() * .4, 0, center + self.width() * .4, 0)
        for pos, alpha in ((0, .45), (.5, .95), (1, .45)):
            color.setAlphaF(alpha * self.opacity)
            gradient.setColorAt(pos, color)
        pen = painter.pen()
        pen.setBrush(gradient)
        painter.setPen(pen)
        painter.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        painter.end()


class TranslationPreview(QFrame):
    dismissed = Signal()
    compactLayoutChanged = Signal()
    changed = Signal()

    @staticmethod
    def dismiss(owner):
        for panel in owner.findChildren(TranslationPreview):
            if not panel.isHidden():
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

    def __init__(self, owner, *, text="", cells=(), extent=None, spans=(), compact=False, output=None):
        self.dismiss(owner)
        super().__init__(owner)
        self.setObjectName("TranslationPreview")
        self.setAccessibleName("参考译文")
        QShortcut(QKeySequence("Escape"), self, self.close)
        self.compact = compact
        self.spatial = owner.objectName() in ("OCRReview", "TableReviewPane")
        if self.spatial:
            self.setObjectName("ReferenceCard")
        if not self.spatial:
            owner.installEventFilter(self)
        self.cells = cells
        self.extent = extent
        self._settings_dialog = None
        self.task = None
        self._stream = StreamMotion(self)
        self._stream.text.connect(self._show_text)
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
        self.direction = AppDropdown()
        self.direction.setAccessibleName("翻译方向")
        self.direction.set_items([("自动检测", None), ("英 → 中", ("en", "zh")), ("中 → 英", ("zh", "en"))])
        header.addWidget(self.direction)
        header.addStretch()
        self.collapse = AppButton("收起译文", kind="icon", icon="x")
        self.collapse.setAccessibleName("收起译文")
        self.collapse.setToolTip("收起译文 (Esc)")
        self.collapse.clicked.connect(self.close)
        header.addWidget(self.collapse)
        layout.addLayout(header)
        if output is not None:
            self.output = output
        elif cells:
            self.output = _Comparison(cells, extent, spans)
            self._stream.edge.connect(self.output.show_edge)
        else:
            self.output = QTextEdit() if self.spatial else QPlainTextEdit()
            self.output.setReadOnly(True)
            self.output.setAccessibleName("译文")
            self.output.setTabChangesFocus(True)
            self._edge = StreamEdge(self.output.document(), lambda: self.output.palette().text().color())
            self._stream.edge.connect(self._edge.show_edge)
        self._waiting = _Waiting(self.output)
        self._stream.waiting.connect(self._waiting.sweep)
        self.output.installEventFilter(self)
        self.direction.installEventFilter(self)
        layout.addWidget(self.output, 1)
        self._actions = actions = QHBoxLayout()
        label_type = StatusLabel if self.spatial else QLabel
        self.status = label_type()
        self.status.setProperty("class", "muted")
        self.error = label_type()
        self.error.setProperty("class", "error")
        for label in (self.status, self.error):
            label.setTextFormat(Qt.PlainText)
            if self.spatial:
                actions.addWidget(label, 1)
            else:
                label.setWordWrap(True)
                layout.addWidget(label)
        self.settings = AppButton("打开设置")
        self.settings.clicked.connect(self._settings)
        actions.addWidget(self.settings)
        if self.spatial:
            actions.setSpacing(T.SPACE_1)
        actions.addStretch()
        self.retry = AppButton("重新翻译")
        self.retry.clicked.connect(self._retry)
        self.cancel = AppButton("取消翻译")
        self.cancel.clicked.connect(self._cancel)
        self.copy = AppButton("复制译表" if cells else "复制译文", icon="copy",
                              kind="secondary" if self.spatial or compact else "primary")
        if cells:
            self.copy.setToolTip("复制译文表格，可直接粘贴到 Excel / WPS")
        self.copy.clicked.connect(self._copy)
        actions.addWidget(self.retry)
        actions.addWidget(self.cancel)
        actions.addWidget(self.copy)
        if self.spatial:
            self.output.setObjectName("ReferenceOutput")
            layout.setContentsMargins(T.SPACE_3, T.SPACE_3, T.SPACE_3, T.SPACE_3)
            layout.addLayout(actions)
            if cells:
                self.output.horizontalHeader().setMinimumSectionSize(84)
                self.output.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        elif compact:
            layout.setContentsMargins(0, T.SPACE_2, 0, 0)
            self.copy.setToolTip("复制译文 (Ctrl+C)")
            header.insertLayout(header.count() - 1, actions)
        else:
            layout.addLayout(actions)
        subscribe_theme(self._theme)
        self._session = TranslationTask.session()
        self._session.packageChanged.connect(self._package_changed)
        self.direction.value_changed.connect(self._start)
        self._start()

    def set_body_visible(self, visible):
        """矮屏切回原文时只收起译文正文和说明，保留任务与复制按钮。"""
        self.output.setVisible(visible)
        for label in (self.status, self.error):
            label.setVisible(visible and bool(label.text()))

    def eventFilter(self, obj, event):
        if obj is self.parentWidget():
            if event.type() == QEvent.Hide and obj.isHidden():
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
        elif isinstance(self.output, (QTextEdit, QPlainTextEdit)) and self.output.textCursor().hasSelection():
            self.output.copy()
        # 工作台的 Ctrl+C 只复制选区，完整译文走「复制译表 / 复制译文」。
        elif not self.spatial and self.copy.isEnabled():
            self._copy()

    def closeEvent(self, event):
        # 折叠分栏或暂隐浮条也会收到 Hide；只有明确关闭才丢弃本代任务。
        if self._session is None:
            return
        self._session.packageChanged.disconnect(self._package_changed)
        self._session = None
        self.direction.blockSignals(True)
        # 信号槽与排队的下一格都以任务对象本身为代次，先失效再通知后台。
        task, self.task = self.task, None
        if task:
            task.cancel.set()
        self._stream.blockSignals(True)
        self._stream.reset(keep=False)
        self.hide()
        if self._settings_dialog is not None:
            for child in self._settings_dialog.findChildren(QDialog):
                if child.isVisible():
                    child.reject()
            self._settings_dialog.reject()
        self.dismissed.emit()
        self._dispose()

    def _dispose(self):
        self.deleteLater()

    @Slot(str)
    def _theme(self, mode):
        colors = T.THEMES[mode]
        for index in self.hints:
            self.output.entries[index].setForeground(QColor(colors["muted_foreground"]))

    def _settings(self):
        from settings import SettingsDialog
        dialog = SettingsDialog.open_shared(getattr(QApplication.instance(), "apply_hotkeys", None), parent=self)
        dialog.show_translation()
        # 预览隐藏时只关闭它自己创建的窗口，不能连带关闭托盘设置。
        if dialog.parentWidget() is self:
            self._settings_dialog = dialog
            dialog.finished.connect(self._settings_finished)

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
            self._stream.reset(keep=True)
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

    def _retry(self):
        self._start()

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
        self.task = _Translate(self.texts, self.direction.current_value, bool(self.cells))
        self.task.streamed.connect(self._delta)
        self.task.updated.connect(self._update)
        self.task.progress.connect(self._progress)
        self.task.finished.connect(self._finished)
        self._begin_stream()
        self.task.start()

    def _progress_text(self):
        return "未完成"

    @Slot(str)
    def _progress(self, message):
        if self.sender() is self.task:
            detail = message.removesuffix("正在翻译…").removesuffix(" · ")
            self.status.setText(self._progress_text() + (f" · {detail}" if detail else ""))

    def _begin_stream(self, *, wait=True):
        self._result = None
        # 逐格任务共用一个译文区，已有译文时不在首格上方重复扫光。
        self._stream.start(wait=wait and (not self.cells or not self.copy.isEnabled()))
        self._state(self._progress_text())

    @Slot(int, str)
    def _delta(self, index, chunk):
        if self.sender() is self.task:
            self._index = index
            self._stream.feed(chunk)

    def _show_text(self, text):
        self._render_result(self._index, text, "未完成", False)

    @Slot(int, str, str, bool)
    def _update(self, index, result, note, hint):
        if self.sender() is not self.task:
            return
        self._index = index
        # 换格直接结清上一格，避免一张大表每格都额外等待动画收尾。
        if self.cells and (index + 1 < len(self.cells) or note.startswith("跳过")):
            self._stream.reset()
            self._render_result(index, result, note, hint)
        else:
            self._result = result, note, hint

    def _drain(self, done):
        if self._result is None:
            done()
            return
        result, note, hint = self._result
        self._result = None

        def settled():
            if self.cells:
                self._render_result(self._index, result, note, hint)
            done()

        self._stream.finish(result, settled)

    def _render_result(self, index, result, note, hint):
        if self.cells:
            label = self.output.entries[index]
            self.output.front = self.output.indexFromItem(label)
            label.setText(result)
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
        if self.task.cancel.is_set():
            self._cancel()
        elif not success:
            self._stream.reset(keep=True)
            self.task = None
            self._state("未完成 · " + message, error=True)
        else:
            self._drain(lambda: self._complete(message))

    def _complete(self, message):
        self.task = None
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
