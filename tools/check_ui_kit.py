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


def _has_tooltip(expr, flags=()):
    return any((isinstance(arg, ast.Attribute) and arg.attr == "ToolTip")
               or (isinstance(arg, ast.Name) and arg.id in flags) for arg in ast.walk(expr))


def _custom_control(node, aliases, tooltip_flags):
    def name_of(expr):
        name = ast.unparse(expr).rsplit(".", 1)[-1]
        return aliases.get(name, name)

    if isinstance(node, ast.ClassDef):
        bases = [name_of(base) for base in node.bases]
        if set(bases) & {"QDialog", "QMessageBox"}:
            return "BaseDialog"
        if "QButtonGroup" in bases:
            return "AppSegmented"
        return _kind(node.name) or _kind(" ".join(bases))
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
        if _has_tooltip(node, tooltip_flags):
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
    # 只追踪同一函数内直接赋值的窗口标志，避免别处同名的 flags 被误判。
    tooltip_flags = {tree: set()}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update((a.asname, a.name) for a in node.names if a.asname)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            tooltip_flags[node] = set()
        if (isinstance(node, (ast.Assign, ast.AnnAssign))
                and isinstance(node.value, (ast.Attribute, ast.BinOp)) and _has_tooltip(node.value)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            tooltip_flags[node].update(t.id for t in targets if isinstance(t, ast.Name))
        for child in ast.iter_child_nodes(node):
            parents[child] = node
            tooltip_flags[child] = tooltip_flags[node]

    for node, parent in parents.items():
        if isinstance(node, (ast.Call, ast.ClassDef)) and path != "ui/toast.py":
            control = _custom_control(node, aliases, tooltip_flags[node])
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


def _qml_controls(path, source):
    # 注释和文案只保留换行，保证报错仍指向原行号。
    source = re.sub(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""",
                    lambda m: " " + "\n" * m[0].count("\n"), source, flags=re.S)
    # 类型与左花括号可以分行，内联组件的声明则以冒号分隔名称和基类。
    for match in re.finditer(r"\b(?:ButtonGroup|SegmentedButton|TabBar)\s*[{(]", source):
        line = source.count("\n", 0, match.start()) + 1
        yield f"{path}:{line} 请用 AppSegmented"
    toast = r"(?:[A-Z]\w*)?(?i:Toast|SnackBar|Hud)"
    for match in re.finditer(rf"\b(?:component\s+{toast}\s*:|(?!AppToast\b){toast}\s*[{{(])", source):
        line = source.count("\n", 0, match.start()) + 1
        yield f"{path}:{line} 请用 AppToast / show_toast"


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
                errors.extend(_qml_controls(path, source))
                for line, text in enumerate(source.splitlines(), 1):
                    if re.search(r"\bsetStyleSheet\s*\(", text):
                        errors.append(f"{path}:{line} 样式表仅允许在 styles/theme.py 设置")
                    if re.search(r"\bQComboBox\s*\(", text):
                        errors.append(f"{path}:{line} 请用 AppDropdown 替代 QComboBox")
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
