"""用独立的整图滤镜核对矩形打码、保存文件和离屏剪贴板。"""

from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from check_annotation_end import drag, flush
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
from styles import apply_theme


def filtered(raw, mode):
    # 独立按整图算强度 10，不经过产品的裁剪、分块和变换。
    if mode == "pixel":
        y, x = np.ogrid[:raw.shape[0], :raw.shape[1]]
        return raw[np.minimum(y // 10 * 10 + 4, raw.shape[0] - 1), np.minimum(x // 10 * 10 + 4, raw.shape[1] - 1)]
    padded = np.pad(raw.astype(np.int32), ((10, 10), (10, 10), (0, 0)), mode="edge")
    horizontal = sum(padded[:, i:i + raw.shape[1]] for i in range(21))
    return (sum(horizontal[i:i + raw.shape[0]] for i in range(21)) // 441).astype(np.uint8)


def pixels(image):
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    return np.frombuffer(rgba.constBits(), np.uint8).reshape(rgba.height(), rgba.width(), 4).copy()


def start_flow(app, raw, ratio, mode):
    image = QImage(raw.data, raw.shape[1], raw.shape[0], QImage.Format_RGBA8888)
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(ratio)
    region = QRect(80, 90, 480, 300)
    frame = ScreenFrame(app.primaryScreen(), region, pm, region.topLeft())
    flow = ScreenshotFlow(app)
    with patch("capture.flow.capture_virtual_desktop", return_value=DesktopCapture([frame])):
        flow.start()
    flow._win._set_selection(region)
    flow._select_tool("mosaic")
    canvas = flow._ann._canvas
    canvas.update_style("mosaic_shape", "rect")
    canvas.update_style("mosaic_mode", mode)
    canvas.update_style("mosaic_strength", 10)
    flush(app)
    assert np.array_equal(pixels(canvas.scene_background().toImage()), raw)
    return flow


def check_outputs(app, flow, expected, region=np.s_[:]):
    canvas = flow._ann._canvas
    app.clipboard().setText("before save")
    with TemporaryDirectory() as folder:
        path = Path(folder) / "masked.png"
        with patch("export.image.QFileDialog.getSaveFileName", return_value=(str(path), "PNG (*.png)")) as choose:
            QTest.keyClick(canvas, Qt.Key_S, Qt.ControlModifier)
            choose.assert_called_once()
        saved = pixels(QImage(str(path)))
    assert app.clipboard().text() == "before save"
    QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
    copied = pixels(app.clipboard().image())
    assert flow._ann is None
    errors = [int((result[region] != expected[region]).any(axis=2).sum()) for result in (saved, copied)]
    assert errors == [0, 0], errors
    assert np.array_equal(saved, copied)
    flush(app)


def check_expand(app, ratio, mode, raw, effect):
    def reference(a, b):
        x1, y1 = (int(n * ratio + 0.5) for n in a.toTuple())
        x2, y2 = (int(n * ratio + 0.5) for n in b.toTuple())
        result = raw.copy()
        result[y1:y2, x1:x2] = effect[y1:y2, x1:x2]
        return result

    right, step = (154, 3) if ratio == 1.25 else (137, 4)
    for start, end, delta in (
        (QPoint(117, 48), QPoint(right, 160), QPoint(-step, 0)),
        (QPoint(48, 117), QPoint(160, right), QPoint(0, -step)),
        (QPoint(12, 12), QPoint(266, 239), QPoint(-12, -12)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(40, -48)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(40, 64)),
        (QPoint(117, 48), QPoint(440, 236), QPoint(-117, 64)),
    ):
        flow = start_flow(app, raw, ratio, mode)
        canvas = flow._ann._canvas
        view = canvas.viewport()
        corner = QPoint(end.x() if delta.x() > 0 else start.x(), end.y() if delta.y() > 0 else start.y())
        a = start + QPoint(min(delta.x(), 0), min(delta.y(), 0))
        b = end + QPoint(max(delta.x(), 0), max(delta.y(), 0))
        before, after = reference(start, end), reference(a, b)
        drag(view, a, b)
        assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), after)
        canvas.undo()
        drag(view, start, end)
        for _ in range(2):
            drag(view, corner, corner + delta)
            assert canvas._undo.undoText() == "缩放标注"
            canvas.undo()
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), before)
            canvas.redo()
            assert np.array_equal(pixels(canvas.render_to_pixmap().toImage()), after)
            canvas.undo()
        canvas.redo()
        check_outputs(app, flow, after)
    print("PASS expanded masks, fixed edges, corners, tiles, history and exports", ratio, mode)


def main():
    app = QApplication([])
    assert app.platformName() == "offscreen"
    try:
        for ratio, mode in product((1.25, 1.5), ("blur", "pixel")):
            with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
                (Path(folder) / "settings.ini").touch()
                apply_theme(app, "dark" if mode == "blur" else "light")
                shape = (int(300 * ratio), int(480 * ratio), 4)
                raw = np.random.default_rng(103).integers(0, 256, shape, np.uint8)
                raw[:, :, 3] = 255
                effect = filtered(raw, mode)
                check_expand(app, ratio, mode, raw, effect)
    finally:
        app.aboutToQuit.emit()


if __name__ == "__main__":
    main()
