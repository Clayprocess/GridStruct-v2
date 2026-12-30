"""循环回放原始 MP4，按需生成 GIF。"""
import ctypes
import logging
from pathlib import Path
from struct import pack
from time import monotonic

from PySide6.QtCore import QIODevice, QMimeData, QSaveFile, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from styles import tokens as T
from ui import show_message, show_toast
from .bar import Card, M, Pill, clock_text
from .mf_writer import SECOND, frames


def copy_file(path):
    if not path.is_file():
        raise OSError("录制文件不存在，无法复制。")
    # Qt 在 Windows 上将本地文件 URL 转为资源管理器和聊天软件可读的 CF_HDROP。
    url = QUrl.fromLocalFile(str(path.absolute()))
    mime = QMimeData()
    mime.setUrls([url])
    mime.setData('application/x-qt-windows-mime;value="Preferred DropEffect"', pack("<I", 1))
    clipboard = QApplication.clipboard()
    clipboard.setMimeData(mime)
    if path.suffix.lower() == ".gif" and QApplication.platformName() == "windows":
        # 先让 OLE 生成文件列表。首次粘贴时才生成会改变剪贴板序列号，Chromium 会丢弃文件。
        if not clipboard.ownsClipboard() or ctypes.windll.ole32.OleFlushClipboard() != 0:
            raise OSError("无法写入剪贴板，请重试。")
    current = clipboard.mimeData()
    if current is None or current.urls() != [url]:
        raise OSError("无法写入剪贴板，请重试。")


def save_file(source, target):
    output = QSaveFile(str(target))
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    with source.open("rb") as video:
        while chunk := video.read(1024 * 1024):
            if output.write(chunk) != len(chunk):
                raise OSError(output.errorString())
    if not output.commit():
        raise OSError(output.errorString())


class _GifJob(QThread):
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.error = ""

    def run(self):
        from .gif_writer import export_gif
        try:
            export_gif(self.source, self.source.with_suffix(".gif"), self.isInterruptionRequested)
        except (ValueError, OSError) as exc:
            logging.exception("GIF 导出失败")
            self.error = str(exc)


class Preview(Card):
    closed = Signal()

    def __init__(self, path, size, duration):
        super().__init__("录制预览")
        self.path = path
        self._export_dir = Path(QStandardPaths.writableLocation(QStandardPaths.MoviesLocation))
        self.copied = False
        self.job = None
        self.video = frames(path)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._next)
        root = QVBoxLayout(self)
        root.setContentsMargins(*([M["large"]] * 4))
        root.setSpacing(M["medium"])
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setFixedSize(T.RECORD_PREVIEW_WIDTH, T.RECORD_PREVIEW_HEIGHT)
        root.addWidget(self.picture)
        row = QHBoxLayout()
        root.addLayout(row)
        row.setSpacing(M["small"])
        self.details = f"{size.width()} × {size.height()}  ·  {clock_text(duration)}"
        self.info = QLabel(self.details)
        self.info.setObjectName("RecordInfo")
        row.addWidget(self.info, 1)
        formats = QFrame()
        formats.setObjectName("RecordFormats")
        formats.setFixedHeight(M["control"])
        track = QHBoxLayout(formats)
        track.setContentsMargins(*([T.WORKBENCH_TRACK_INSET] * 4))
        track.setSpacing(0)
        for name in ("MP4", "GIF"):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedSize(M["rowHeight"], T.WORKBENCH_SEGMENT_HEIGHT)
            track.addWidget(button)
            button.setChecked(name == "MP4")
        self.gif = button
        self.copy = Pill(self, "复制文件", "复制文件 (Ctrl+C)", "copy")
        self.save = Pill(self, "保存", "保存 (Ctrl+S)", "save", primary=True)
        self.dismiss = Pill(self, "", "关闭 (Esc)", "x")
        for item in (formats, self.copy, self.save, self.dismiss):
            row.addWidget(item)
        self.copy.clicked.connect(lambda: self.export(copy=True))
        self.save.clicked.connect(lambda: self.export(copy=False))
        self.dismiss.clicked.connect(self.close)
        self.timer.start(0)

    def _next(self):
        try:
            frame = next(self.video, None)
            if frame is None:
                self.video = frames(self.path)
                frame = next(self.video)
            timestamp, duration, (w, h), data = frame
        except (OSError, StopIteration):
            logging.exception("录制回放失败")
            self.picture.setText("无法播放预览，仍可保存 MP4 文件")
            return
        if timestamp == 0:
            self.started = monotonic()
        image = QImage(data, w, h, w * 4, QImage.Format_RGB32)
        scale = self.devicePixelRatioF()
        pixmap = QPixmap.fromImage(image.scaled(self.picture.size() * scale,
                                               Qt.KeepAspectRatio, Qt.SmoothTransformation))
        pixmap.setDevicePixelRatio(scale)
        self.picture.setPixmap(pixmap)
        due = self.started + (timestamp + duration) / SECOND
        self.timer.start(max(1, round((due - monotonic()) * 1000)))

    def export(self, *, copy):
        source = self.path.with_suffix(".gif") if self.gif.isChecked() else self.path
        target = None
        if not copy:
            ext = source.suffix
            name, _ = QFileDialog.getSaveFileName(self, "保存录制", str(self._export_dir / source.name),
                                                  f"{ext[1:].upper()} (*{ext})")
            if not name:
                return
            target = Path(name)
        if source != self.path and not source.exists():
            self.target = target
            self.info.setText("正在生成 GIF…")
            self.copy.setEnabled(False)
            self.save.setEnabled(False)
            self.gif.parent().setEnabled(False)
            self.job = _GifJob(self.path)
            self.job.finished.connect(self._converted)
            self.job.start()
        else:
            self._deliver(source, target)

    def _converted(self):
        if not self.job:
            return
        self.info.setText(self.details)
        self.copy.setEnabled(True)
        self.save.setEnabled(True)
        self.gif.parent().setEnabled(True)
        source = self.path.with_suffix(".gif")
        job, self.job = self.job, None
        if job.error:
            source.unlink(missing_ok=True)
            show_message(self, "无法导出 GIF", job.error)
        else:
            self._deliver(source, self.target)

    def _deliver(self, source, target):
        try:
            if target is None:
                copy_file(source)
                self.copied = True
                show_toast("已复制文件")
            else:
                save_file(source, target)
                self._export_dir = target.parent
                show_toast("录制已保存", ("复制路径", lambda: QApplication.clipboard().setText(str(target))))
        except OSError as exc:
            show_message(self, "无法导出录制", str(exc))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        elif event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_C:
            self.copy.click()
        elif event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_S:
            self.save.click()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.timer.stop()
        self.video.close()
        if self.job:
            self.job.requestInterruption()
            self.job.wait()
            self.job = None
        self.closed.emit()
