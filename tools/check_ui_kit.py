"""UI 迁移门禁。每迁走一处旧控件，同一 PR 需删掉对应记录。"""

import ast
import os
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.icon_checks import HEX_COLOR

# 逐处核对存量实现，迁移后只删不增。isinstance 识别原生控件不创建控件。
LEGACY = {
    "main.py": ("cb = QComboBox()",),
    "ocr/dialog.py": ("self._layouts = QComboBox()",),
    "annotate/options.py": (
        "group = QButtonGroup(row)", "group = QButtonGroup(panel)",
        "QButtonGroup(frame)", "SelectionPill(frame)", "frame.setObjectName('SegmentGroup')",
        *("button.setObjectName('Segment')",) * 6,
    ),
    "annotate/toolbar.py": ("self._tool_group = QButtonGroup(self)", "self._pill = SelectionPill(buttons)"),
    "record/preview.py": ("button.setAutoExclusive(True)",),
    "table/dialog.py": ("self._tools = QButtonGroup(self)",),
    "styles/theme.py": (
        "#PinHud", "#SegmentGroup", *("#Segment",) * 3,
        *("#RecognitionModeCapsule",) * 2, *("#RecognitionModeSegment",) * 15,
    ),
    "table/panes.py": ("group = QButtonGroup(self)",),
    "ui/motion.py": ("class SelectionPill(QWidget)",),
    "ui/recognition_modes.py": (
        "class _ModePill(SelectionPill)", "self._capsule.setObjectName('RecognitionModeCapsule')",
        "button.setObjectName('RecognitionModeSegment')",
    ),
    "pin/window.py": (
        "self._hud = QLabel(self, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput "
        "| Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)",
        "self._hud.setObjectName('PinHud')",
    ),
}
KIT_FILES = {"ui/primitives.py", "ui/chrome.py"}
SKIP = {"tests", "tools", "build", "dist", "user-data", "__pycache__", "venv"}


def _kind(name):
    if re.search("toast|snackbar|hud$", name, re.I):
        return "AppToast / show_toast"
    if re.search("segment|modecapsule|selectionpill", name, re.I):
        return "AppSegmented"


def _custom_control(node, aliases):
    def name_of(expr):
        name = ast.unparse(expr).rsplit(".", 1)[-1]
        return aliases.get(name, name)

    if isinstance(node, ast.ClassDef):
        bases = [name_of(base) for base in node.bases]
        if set(bases) & {"QDialog", "QMessageBox"}:
            return "BaseDialog"
        if bases:
            return _kind(node.name) or _kind(" ".join(bases))
        return
    name = name_of(node.func)
    owner = name_of(node.func.value) if isinstance(node.func, ast.Attribute) else ""
    if name in ("QButtonGroup", "SelectionPill", "setAutoExclusive"):
        return "AppSegmented"
    if name in ("QDialog", "QMessageBox") or owner == "QMessageBox":
        return "BaseDialog"
    if name == "setObjectName" and node.args and isinstance(node.args[0], ast.Constant):
        return _kind(str(node.args[0].value))
    if owner == "QToolTip" and name == "showText":
        return "AppToast / show_toast"
    if name in ("QLabel", "QWidget", "QFrame", "setWindowFlags", "setWindowFlag", "__init__"):
        if any(isinstance(arg, ast.Attribute) and arg.attr == "ToolTip" for arg in ast.walk(node)):
            return "AppToast / show_toast"


def _python(path, source, remaining):
    if path == "styles/theme.py":
        # 控件和选择器分别计数，迁移后遗留的样式也需要同步清理。
        for line, text in enumerate(source.splitlines(), 1):
            for name in re.findall(r"#(\w+)", text):
                control = _kind(name)
                if not control or name in ("Toast", "ToastAction"):
                    continue
                site = f"#{name}"
                if site in remaining:
                    remaining.remove(site)
                else:
                    yield f"{path}:{line} 请用 {control}，不要另建样式 {site}"
    tree = ast.parse(source, filename=path)
    aliases = {}
    parents = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update((a.asname, a.name) for a in node.names if a.asname)
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    for node, parent in parents.items():
        if isinstance(node, (ast.Call, ast.ClassDef)) and path != "ui/toast.py":
            control = _custom_control(node, aliases)
            if not control or (path == "ui/dialogs.py" and isinstance(node, ast.ClassDef)
                               and node.name == "BaseDialog"):
                continue
            if isinstance(node, ast.ClassDef):
                site = f"class {node.name}({', '.join(map(ast.unparse, node.bases))})"
            else:
                site = ast.unparse(parent if isinstance(parent, ast.Assign) else node)
            if site in remaining:
                remaining.remove(site)
            else:
                yield f"{path}:{node.lineno} 请用 {control}，不要另建控件"
            continue
        if not isinstance(node, (ast.Name, ast.Attribute, ast.Constant)):
            continue
        where = f"{path}:{node.lineno}"
        if isinstance(node, ast.Constant):
            if (path != "styles/tokens.py" and isinstance(node.value, str)
                    and HEX_COLOR.search(node.value)):
                yield f"{where} 颜色请引用 styles/tokens.py"
            continue
        name = node.id if isinstance(node, ast.Name) else node.attr
        if name == "setStyleSheet" and path != "styles/theme.py":
            yield f"{where} 样式表仅允许在 styles/theme.py 设置"
        if aliases.get(name, name) != "QComboBox":
            continue
        # findChild 的首参是查找类型，只放过类型本身，仍检查参数里的构造调用。
        if (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute)
                and parent.func.attr == "findChild" and parent.args and parent.args[0] is node):
            continue
        call = parents[parent] if isinstance(parent, ast.Tuple) else parent
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id in ("isinstance", "issubclass") and len(call.args) == 2
                and call.args[1] in (node, parent)):
            continue
        statement = ast.unparse(parents[parent]) if isinstance(parent, ast.Call) else ""
        if statement in remaining:
            remaining.remove(statement)
        else:
            yield f"{where} 请用 AppDropdown 替代 QComboBox"


def check(root=ROOT, legacy=LEGACY):
    errors = []
    pending = {path: list(sites) for path, sites in legacy.items()}
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and (Path(base) != root or d not in SKIP)]
        for name in names:
            file = Path(base) / name
            if file.suffix not in (".py", ".qml", ".js"):
                continue
            path = file.relative_to(root).as_posix()
            if path in KIT_FILES:
                continue
            source = file.read_text(encoding="utf-8-sig")
            if file.suffix == ".py":
                errors.extend(_python(path, source, pending.get(path, [])))
            else:
                for line, text in enumerate(source.splitlines(), 1):
                    if re.search(r"\bsetStyleSheet\s*\(", text):
                        errors.append(f"{path}:{line} 样式表仅允许在 styles/theme.py 设置")
                    if re.search(r"\bQComboBox\s*\(", text):
                        errors.append(f"{path}:{line} 请用 AppDropdown 替代 QComboBox")
                    if re.search(r"\b(?:ButtonGroup|SegmentedButton|TabBar)\s*[{(]", text):
                        errors.append(f"{path}:{line} 请用 AppSegmented")
                    if re.search(r"\b(?:Toast|SnackBar|Hud)\s*[{(]", text, re.I):
                        errors.append(f"{path}:{line} 请用 AppToast / show_toast")
                    if HEX_COLOR.search(text):
                        errors.append(f"{path}:{line} 颜色请引用 styles/tokens.py")
    for path, sites in pending.items():
        errors.extend(f"{path} 请同步删除已失效的白名单记录 {site}" for site in sites)
    return sorted(errors)


if __name__ == "__main__":
    violations = check()
    if violations:
        sys.exit("\n".join(violations))
    print("UI 样式检查通过")
