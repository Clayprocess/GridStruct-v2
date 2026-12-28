"""扫描生产代码的直接依赖。存量按文件和目标模块冻结，清理后须同步删减。"""

import ast
import os
import sys
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", "tools", "build", "dist", "user-data", "__pycache__", "venv"}
TABLE_UI = {
    "controller", "dialog", "document_reference", "document_view", "editor", "freeze",
    "image_tools", "panes", "reference", "regions", "result_view", "spatial", "workbench",
}
UI_MODULES = {
    "PySide6.QtWidgets", "ui", "qml", "recognition",
    *(f"table.{name}" for name in TABLE_UI),
    "ocr.dialog", "ocr.editor", "ocr.card", "ocr.layer",
}
# 包入口也导出纯数据，按原始符号拦截界面依赖，不能只看控件名后缀。
UI_EXPORTS = {
    "table": {"*", "TableDialog", "SelectionSummary", "CaptureReference",
              "open_table", "open_document", "open_text_workbench"},
    "ocr": {"*", "OCRResultDialog", "OCRReviewPane", "OCRTextEdit", "add_text_layer"},
}
# 只删不增。截图复制与图片保存仍操作剪贴板，spatial 仍包含工作台控件。
LEGACY = {
    ("table/spatial.py", "PySide6.QtWidgets"),
    ("table/spatial.py", "ui"),
    ("table/spatial.py", "ui.motion"),
    ("table/spatial.py", "table.reference"),
    ("table/spatial.py", "table.document_view"),
    ("table/spatial.py", "table.image_tools"),
    ("export/image.py", "PySide6.QtWidgets"),
    ("export/image.py", "ui"),
}


def imports(path, source, modules):
    package = ".".join(path.parent.parts)
    tree = ast.parse(source, filename=str(path))
    image_boundaries = set()
    if path.as_posix() == "capture/longshot_canvas.py":
        image_boundaries = {
            statement
            for fn in ast.walk(tree)
            if isinstance(fn, ast.FunctionDef) and fn.name in {"render_preview", "materialize"}
            for statement in fn.body
            if isinstance(statement, ast.ImportFrom)
        }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node.lineno, name.name, ""
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            for name in node.names:
                child = f"{base}.{name.name}"
                if node in image_boundaries and child == "PySide6.QtGui.QImage":
                    continue
                if child in UI_MODULES or child in modules:
                    yield node.lineno, child, ""
                else:
                    yield node.lineno, base, name.name


def forbidden(path, target, symbol):
    package, stem = path.parts[0], path.stem
    dependency = f"{target}.{symbol}".split(".")
    if path.as_posix() == "capture/longshot_engine.py":
        return dependency[0] in {"ui", "styles"} or dependency[:2] == ["PySide6", "QtWidgets"]
    if path.as_posix() == "capture/longshot_ui.py":
        return bool({"numpy", "cv2", "ctypes", "longshot_match", "longshot_canvas"}.intersection(dependency))
    if path.as_posix() in {"capture/longshot_match.py", "capture/longshot_canvas.py"}:
        if stem == "longshot_canvas" and target == "capture.longshot_match":
            return False
        root = target.partition(".")[0]
        return root not in sys.stdlib_module_names and root not in {"numpy", "cv2"}
    if package == "ocr" and target.split(".")[0] == "table":
        return True
    # 新增的表格算法默认受检。spatial 虽仍有控件，也不能再引入工作台依赖。
    core = (
        package == "table" and (stem == "spatial" or stem not in TABLE_UI | {"__init__"})
        or package == "ocr" and stem in {"model", "layout", "engine"}
        or package in {"export", "validation", "validators"} or stem == "number_summary"
        or set(stem.split("_")) & {"export", "integrity", "validation", "validator", "validate"}
    )
    if not core:
        return False
    if target in UI_MODULES or target.startswith(("ui.", "qml.", "PySide6.QtWidgets.")):
        return True
    return (target.split(".")[-1] in {"dialog", "window", "widgets"}
            or symbol.endswith(("Dialog", "Window", "Widget", "Pane", "View"))
            or symbol in UI_EXPORTS.get(target, ()))


def sources(root):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            yield (Path(folder) / name).relative_to(root)


def check(root, legacy=LEGACY):
    found = {}
    paths = list(sources(root))
    modules = {".".join(p.with_suffix("").parts).removesuffix(".__init__") for p in paths}
    for path in paths:
        source = (root / path).read_text(encoding="utf-8-sig")
        for line, target, symbol in imports(path, source, modules):
            if forbidden(path, target, symbol):
                found.setdefault((path.as_posix(), target), line)
    errors = [f"{path}:{line} 禁止依赖 {target}"
              for (path, target), line in found.items() if (path, target) not in legacy]
    errors.extend(f"{path} → {target} 已清理，请收紧 LEGACY"
                  for path, target in sorted(legacy - found.keys()))
    return errors


if __name__ == "__main__":
    problems = check(ROOT)
    if problems:
        raise SystemExit("\n".join(problems))
    print(f"架构依赖检查通过，冻结存量 {len(LEGACY)} 条")
