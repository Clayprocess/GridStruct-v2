"""独立 Qt 进程核对真实视口、保存和剪贴板的物理像素。"""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from styles import apply_theme, tokens as T


@pytest.mark.parametrize("scale", [1, 1.25, 1.5, 2])
def test_redaction_edges(tmp_path, scale):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=str(scale),
               PYTHONPATH=os.pathsep.join(map(str, (root, root / "tools"))))
    subprocess.run([sys.executable, __file__, str(tmp_path), str(scale)], env=env, check=True, timeout=60)


def check_edges(folder, scale):
    from check_annotation_protection import check_outputs, drag, start_flow, window_pixels

    app = QApplication([])
    try:
        apply_theme(app, "light")
        assert app.primaryScreen().devicePixelRatio() == scale
        raw = np.full((int(300 * scale), int(480 * scale), 4), 255, np.uint8)
        target = QColor(T.REDACTION_COLOR).getRgb()
        with patch("settings.storage.data_directory", return_value=folder):
            for shape in ("rect", "brush"):
                flow = start_flow(app, raw, scale, "blur")
                canvas = flow._ann._canvas
                canvas.set_mosaic_mode("solid")
                canvas.update_style("mosaic_shape", shape)
                drag(canvas.viewport(), QPoint(42, 31), QPoint(226, 60))
                canvas.scene().clearSelection()
                canvas.clear_tool()
                QTest.qWait(60)
                preview = window_pixels(flow._ann, scale)
                check_outputs(app, flow, preview)
                if shape == "rect":
                    expected = raw.copy()
                    expected[int(31 * scale):int(60 * scale), int(42 * scale):int(np.ceil(226 * scale))] = target
                    assert np.array_equal(preview, expected)
                else:
                    assert (preview[int(45 * scale), int(135 * scale)] == target).all()
    finally:
        app.aboutToQuit.emit()


if __name__ == "__main__":
    check_edges(Path(sys.argv[1]), float(sys.argv[2]))
