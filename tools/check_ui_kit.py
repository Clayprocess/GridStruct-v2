"""UI 迁移门禁。每迁走一处旧下拉框，同一 PR 需删掉对应记录。"""

import ast
import os
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.icon_checks import HEX_COLOR

# 只放行既有赋值语句各一次。isinstance 识别原生控件不创建控件。
LEGACY = {
    "annotate/toolbar.py": ("self._ocr_layout = QComboBox()",),
    "main.py": ("cb = QComboBox()",),
    "ocr/dialog.py": ("self._layouts = QComboBox()",),
    "table/dialog.py": ("self._schemes = QComboBox()",),
    "ui/translation_preview.py": ("self.direction = QComboBox()",),
}
KIT_FILES = {"ui/primitives.py", "ui/chrome.py"}
SKIP = {"tests", "tools", "build", "dist", "user-data", "__pycache__", "venv"}


def _python(path, source, remaining):
    tree = ast.parse(source, filename=path)
    aliases = {"QComboBox"}
    parents = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(a.asname for a in node.names if a.name == "QComboBox" and a.asname)
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    for node, parent in parents.items():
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
        if name not in aliases:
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
