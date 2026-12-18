"""离屏执行两个源码入口，检查启动隔离和便携 ZIP 禁带规则。"""

from contextlib import ExitStack
import importlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"


def startup(module):
    # 审计 Python 层的网络与文件访问，包括进入入口函数前的模块初始化。
    violations = []
    root = Path(str(ROOT).casefold())

    def audit(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            violations.append(event)
        if event in {"open", "os.scandir", "os.listdir"} and isinstance(args[0], str):
            path = Path(args[0].casefold())
            if path.is_relative_to(root):
                path = path.relative_to(root)
            if "translation" in path.parts or path.suffix == ".gguf":
                violations.append(str(path))

    sys.addaudithook(audit)
    sys.argv = [module]
    entry = importlib.import_module(module)
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QFileDialog

    with TemporaryDirectory() as temp, ExitStack() as stack:
        config = QSettings(str(Path(temp) / "settings.ini"), QSettings.IniFormat)
        config.setValue("hint/tray_intro_shown", True)
        stack.enter_context(patch.object(entry, "get_settings", return_value=config))
        stack.enter_context(patch("settings.get_settings", return_value=config))
        if module == "main":
            stack.enter_context(patch.object(entry, "_ensure_single_instance"))
            stack.enter_context(patch.object(entry, "GlobalHotkey"))
            stack.enter_context(patch.object(entry, "restore_pins"))
            stack.enter_context(patch.object(entry, "save_pins"))
            stack.enter_context(patch.object(entry.QSystemTrayIcon, "show"))
        reached = stack.enter_context(patch.object(QApplication, "exec", return_value=0))
        chooser = stack.enter_context(patch.object(QFileDialog, "getOpenFileNames", return_value=([], "")))
        assert entry.main() == 0
        reached.assert_called_once()
        chooser.assert_not_called()
        if module == "main":
            check_capture_preview()
        if module == "document_main":
            from table import TableDialog
            dialog, = [w for w in QApplication.topLevelWidgets() if isinstance(w, TableDialog) and w.isVisible()]
            assert not dialog.pages and dialog._select_file.isVisible()
            assert dialog.mode == "text" and dialog.acceptDrops()
            dialog.close()
        config.sync()
    assert not violations, violations
    assert not any(name.split(".")[0] == "translation" for name in sys.modules)
    print(f"PASS {module} 启动未加载翻译模块、访问扩展文件或发出 Python 网络请求")


def check_capture_preview():
    from threading import Event
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QImage
    from annotate import FloatPanel
    from ocr import OCRDocument, OCRResult
    from styles import tokens as T
    from table import capture_layout

    image = QImage(600, 100, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    results = [OCRResult(QRect(x, 10, 200, 20), label, .99)
               for x, label in ((10, "Left section"), (320, "Right section"))]
    doc = OCRDocument(results, image, capture=capture_layout(image, results, Event()))
    panel = FloatPanel()
    panel.set_ocr_document(doc, True)
    assert doc.preview and panel.ocr_editor.isReadOnly()
    panel.close()


def check_portable(base):
    from tools.build_portable import EXECUTABLES, MODELS, sha256, verify_archive

    bundle = base / "GridStruct-V2"
    bundle.mkdir()
    files = [*EXECUTABLES, "LICENSE", "THIRD_PARTY_NOTICES.md"]
    resources = {}
    for name in MODELS:
        relative = f"assets/models/{name}"
        files.append(f"_internal/{relative}")
        resources[relative] = sha256(ROOT / relative)
    for path in [*(ROOT / "qml").rglob("*.qml"), *(ROOT / "assets/icons").iterdir()]:
        relative = path.relative_to(ROOT).as_posix()
        files.append(f"_internal/{relative}")
        resources[relative] = sha256(path)
    assert "qml/selection/Card.qml" in resources and "assets/icons/stop.svg" in resources
    archive = base / "portable.zip"
    with ZipFile(archive, "w") as zipped:
        for name in files:
            if name.startswith("_internal/"):
                zipped.write(ROOT / name.removeprefix("_internal/"), f"{bundle.name}/{name}")
            else:
                (bundle / name).write_bytes(name.encode())
                zipped.write(bundle / name, f"{bundle.name}/{name}")
    verify_archive(archive, bundle, resources)
    for extra in ("Translation/", "_internal/model.GGuF", r"bin\LLAMA-server.EXE",
                  "model.gguf/", "llama.dll", "bin/llama-common.DLL", "_internal/ggml.dll",
                  "_internal/ggml-cpu-x64.dll", "MTMD.DLL\\"):
        with ZipFile(archive, "w") as zipped:
            zipped.writestr(f"{bundle.name}/{extra}", b"")
        try:
            verify_archive(archive, bundle, resources)
        except RuntimeError as exc:
            assert "夹带翻译" in str(exc), exc
        else:
            raise AssertionError(f"未拒绝：{extra}")
    with ZipFile(archive, "w") as zipped:
        zipped.writestr(f"{bundle.name}/_internal/assets/icons/index.html", b"")
    try:
        verify_archive(archive, bundle, resources)
    except RuntimeError as exc:
        assert "超出清单" in str(exc), exc
    else:
        raise AssertionError("未拒绝图标预览页")
    print("PASS 合成便携包保留实际模型、图标及 QML，并拒绝翻译资产和图标预览页")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        startup(sys.argv[1])
    else:
        for module in ("main", "document_main"):
            subprocess.run([sys.executable, __file__, module], check=True, timeout=60)
        with TemporaryDirectory() as temp:
            check_portable(Path(temp))
