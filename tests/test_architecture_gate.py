"""架构棘轮只能减少已有依赖。"""

import pytest

from tools.check_architecture import check


def write(root, path, source):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(source, encoding="utf-8")


@pytest.mark.parametrize("path, statement, target", [
    ("capture/longshot_engine.py", "from PySide6 import QtWidgets as w", "PySide6.QtWidgets"),
    ("capture/longshot_engine.py", "from ui import show_message", "ui"),
    ("capture/longshot_engine.py", "import styles.tokens", "styles.tokens"),
    ("capture/longshot_ui.py", "import numpy as np", "numpy"),
    ("capture/longshot_ui.py", "from cv2 import resize", "cv2"),
    ("capture/longshot_ui.py", "from ctypes import windll", "ctypes"),
    ("capture/longshot_ui.py", "from .longshot_match import MatchVerdict", "capture.longshot_match"),
    ("capture/longshot_ui.py", "from . import longshot_canvas", "capture"),
    ("table/model.py", "import os, PySide6.QtWidgets as w", "PySide6.QtWidgets"),
    ("table/grid.py", "from PySide6 import QtWidgets as w", "PySide6.QtWidgets"),
    ("table/analysis.py", "from . import dialog as d", "table.dialog"),
    ("table/review.py", "from .dialog import TableDialog", "table.dialog"),
    ("table/next/model.py", "from .. import dialog", "table.dialog"),
    ("table/export.py", "from table import TableDialog as D", "table"),
    ("table/docx_export.py", "from ui import AppButton", "ui"),
    ("translation/integrity.py", "from PySide6.QtWidgets import QWidget", "PySide6.QtWidgets"),
    ("number_summary.py", "import table.dialog", "table.dialog"),
    ("ocr/engine.py", "from table import dialog", "table.dialog"),
    ("ocr/card.py", "from table import TableDialog", "table"),
    ("other/validation.py", "from settings import SettingsDialog", "settings"),
])
def test_local_imports(tmp_path, path, statement, target):
    write(tmp_path, path, f"def later():\n    {statement}\n")
    assert check(tmp_path, set()) == [f"{path}:2 禁止依赖 {target}"]


@pytest.mark.parametrize("package, symbol", [
    ("table", "SelectionSummary"), ("table", "CaptureReference"), ("ocr", "OCRTextEdit"),
])
@pytest.mark.parametrize("prefix, line", [("", 1), ("def later():\n    ", 2)])
def test_public_widget_imports(tmp_path, package, symbol, prefix, line):
    path = "table/analysis.py"
    write(tmp_path, path, f"{prefix}from {package} import {symbol} as Control")
    assert check(tmp_path, set()) == [f"{path}:{line} 禁止依赖 {package}"]


def test_public_data_imports(tmp_path):
    write(tmp_path, "table/analysis.py", "from table import SourceSpan\nfrom ocr import OCRResult, OCREngine")
    assert not check(tmp_path, set())


def test_direction_and_ratchet(tmp_path):
    path = "table/capture.py"
    legacy = {(path, "PySide6.QtWidgets")}
    write(tmp_path, "table/dialog.py", "from . import model")
    write(tmp_path, "table/model.py", "from PySide6.QtCore import QRect")
    write(tmp_path, path, "from PySide6.QtWidgets import QApplication")
    assert not check(tmp_path, legacy)
    write(tmp_path, path, "from PySide6 import QtWidgets\nfrom . import dialog")
    write(tmp_path, "table/grid.py", "from PySide6 import QtWidgets")
    assert check(tmp_path, legacy) == [
        f"{path}:2 禁止依赖 table.dialog", "table/grid.py:1 禁止依赖 PySide6.QtWidgets",
    ]
    write(tmp_path, path, "")
    assert f"{path} → PySide6.QtWidgets 已清理，请收紧 LEGACY" in check(tmp_path, legacy)


def test_reexport_cannot_hide_new_target(tmp_path):
    write(tmp_path, "ui/dialogs.py", "")
    write(tmp_path, "export/image.py", "from ui import show_toast, dialogs")
    assert check(tmp_path, {("export/image.py", "ui")}) == [
        "export/image.py:1 禁止依赖 ui.dialogs",
    ]
