"""离屏验证倒计时取消、写入失败与预览关闭的回收。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, QStandardPaths, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from record import RecordFlow
from record.mf_writer import FPS, SECOND, writer
from record.preview import Preview
from styles import apply_theme, tokens as T
from tray import GlobalHotkey

OUT = Path(r"C:\Temp\gridstruct-record-qa")


def main():
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    OUT.mkdir(parents=True, exist_ok=True)
    QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"))
    apply_theme(app, "light")
    keys = GlobalHotkey(app)
    flow = RecordFlow(app, keys)
    rect = QRect(40, 40, 320, 200)
    with patch("record.flow.exclude"):
        flow.start_region(rect)
        flow.cancel()
        assert flow.idle and not keys._callbacks
        with patch("record.capture.writer", side_effect=OSError("disk full")), \
                patch("record.flow.show_message") as message:
            flow.start_region(rect)
            flow.begin()
            folder = flow.path.parent
            for _ in range(100):
                QTest.qWait(20)
                if flow.idle:
                    break
            assert flow.idle and not folder.exists() and not keys._callbacks
            message.assert_called_once()
        with patch("record.capture.writer", side_effect=OSError("cancelled")):
            flow.start_region(rect)
            flow.begin()
            folder = flow.path.parent
            flow.cancel()
            QTest.qWait(50)
            assert flow.idle and not folder.exists()
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            flow.start_region(rect)
            bar = flow.bar
            bar.start.hide()
            bar.pause.show()
            bar.stop.show()
            bar.adjustSize()
            bar.clock.setText("01:23")
            app.processEvents()
            assert bar.grab().save(str(OUT / f"{mode}-offscreen-bar.png"))
            flow.cancel()
            with TemporaryDirectory() as temp:
                source = Path(temp) / "loop.mp4"
                with writer(source, rect.size().toTuple()) as write:
                    for i in range(FPS):
                        pixels = bytes((*T.CAPTURE_BACKGROUND, 0)) * (rect.width() * rect.height())
                        write(pixels, i * SECOND // FPS, SECOND // FPS)
                preview = Preview(source, rect.size(), 1)
                preview.show()
                QTest.qWait(250)
                assert preview.picture.pixmap() and not preview.picture.pixmap().isNull()
                assert preview.grab().save(str(OUT / f"{mode}-offscreen-preview.png"))
                target = Path(temp) / "exports" / "copy.mp4"
                target.parent.mkdir()
                with patch("record.preview.QFileDialog.getSaveFileName", return_value=(str(target), "")) as choose, \
                        patch("record.preview.show_toast") as toast:
                    app.clipboard().setText("保留原内容")
                    preview.save.click()
                    assert Path(choose.call_args.args[2]) == Path(
                        QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)) / source.name
                    assert target.read_bytes() == source.read_bytes()
                    assert app.clipboard().text() == "保留原内容"
                    label, copy_path = toast.call_args.args[1]
                    assert label == "复制路径"
                    copy_path()
                    assert app.clipboard().text() == str(target)
                    choose.return_value = (str(Path(temp) / "failed.mp4"), "")
                    with patch("record.preview.save_file", side_effect=OSError("模拟写入失败")), \
                            patch("record.preview.show_message") as error:
                        preview.save.click()
                        error.assert_called_once()
                    preview.gif.click()
                    choose.return_value = ("", "")
                    preview.save.click()
                    assert Path(choose.call_args.args[2]) == target.parent / "loop.gif"
                    assert not preview.job and toast.call_count == 1
                preview.copy.click()
                QTest.keyClick(preview, Qt.Key_Escape)
                assert not preview.job and not preview.isVisible()
                QTest.qWait(50)
    keys.unregister()
    print("PASS cancel, writer error, GIF interruption, cleanup, light/dark render")


if __name__ == "__main__":
    main()
