"""架构测试与主包构建共用的图标清单、引用和来源检查。"""

import ast
import hashlib
import json
from pathlib import Path
import re


MANIFEST = json.loads(Path(__file__).with_name("icon_manifest.json").read_text(encoding="utf-8"))
HEX_COLOR = re.compile(
    r"(?<![\w/])#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8,9}|[0-9a-f]{12})\b", re.I
)
QML_COLOR = re.compile(r"""(?:\bcolor|Color)\s*:\s*["']|Qt\.(?:rgba|hsla|hsva|color)\(""")
# 名字直接传给加载函数，或先传给一层按钮工厂。
ICON_ARGUMENT = {
    "tinted_icon": 0, "workbench_icon": 0, "icon_image": 0, "paint_svg": 1, "_icon_url": 0,
    "menu_icon": 0, "_symbol": 0, "themed_icon": 0, "_label_button": 1, "_tool_button": 1,
}


def check_icon_files(root):
    folder = root / "assets/icons"
    expected = {"README.md", *(f"{key}.svg" for key in MANIFEST)}
    difference = {path.name for path in folder.iterdir()} ^ expected
    if difference:
        raise RuntimeError(f"图标目录与清单不符：{sorted(difference)}")
    for key, item in MANIFEST.items():
        source = (folder / f"{key}.svg").read_bytes()
        if hashlib.sha256(source).hexdigest() != item["sha256"]:
            raise RuntimeError(f"图标与定稿 SHA-256 不符：{key}")
    for path in (root / "qml").rglob("*"):
        if "translation" in path.relative_to(root).as_posix().lower():
            raise RuntimeError(f"QML 路径含禁用片段：{path}")


def _python_keys(path, tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            index = ICON_ARGUMENT.get(name)
            if path == "ocr/dialog.py" and name == "_button":
                index = 1
            if path == "ui/zoom.py" and name == "button":
                index = 0
            if index is not None and len(node.args) > index:
                value = node.args[index]
                yield from (value.body, value.orelse) if isinstance(value, ast.IfExp) else (value,)
        # 工具条、网格工具先声明动作表，再由循环创建按钮。
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if isinstance(target, ast.Name) and target.id in {
                "TOOL_GROUPS", "UNDO_ACTION", "ACTIONS", "_END_BUTTONS", "TOOLS",
            }:
                for row in ast.walk(node.value):
                    if isinstance(row, ast.Tuple) and len(row.elts) >= 3:
                        yield row.elts[2]
        elif (isinstance(node, ast.For) and isinstance(node.target, ast.Tuple)
              and isinstance(node.iter, (ast.Tuple, ast.List))):
            for index, field in enumerate(node.target.elts):
                if isinstance(field, ast.Name) and field.id in {"icon", "icon_name"}:
                    for row in node.iter.elts:
                        if isinstance(row, ast.Tuple):
                            yield row.elts[index]


def check_icon_references(root):
    files = list(root.glob("*.py"))
    for package in root.iterdir():
        if package.name != "tests" and (package / "__init__.py").is_file():
            files.extend(package.rglob("*.py"))
    files.extend((root / "qml").rglob("*.qml"))
    for file in files:
        path = file.relative_to(root).as_posix()
        source = file.read_text(encoding="utf-8")
        if re.search(r"table-2\b|lucide|<svg\b|image/svg\+xml|\b(?:standardIcon|fromTheme)\(", source, re.I):
            raise RuntimeError(f"{path} 含旧图标名、内联 SVG 或系统图标")
        if path == "qml/components/GeminiIcon.qml":
            if source.count("image://") != 1 or '"image://icons/"' not in source:
                raise RuntimeError(f"{path} 仅允许 image://icons/ 协议")
        elif "image://" in source or re.search(r"""(?:icon\.source|source)\s*:\s*["'][^"']+\.(?:png|svg)""", source):
            raise RuntimeError(f"{path} 应通过 GeminiIcon 加载图标")
        if file.suffix == ".qml":
            if HEX_COLOR.search(source) or QML_COLOR.search(source):
                raise RuntimeError(f"{path} 请从主题引用颜色")
            # 直接引用、条件切换的 glyph，以及设置导航的 [标签, 图标]。
            values = re.findall(r"(?<![.\w])(?:name|glyph)\s*:\s*([^;}\n]+)", source)
            keys = {key for value in values for key in re.findall(r"""["']([^"']+)["']""", value)}
            # 应用点阵标识由托盘与设置共用，不属于动作图标。
            keys.discard("gridstruct")
            pages = re.search(r"\bpages:\s*\[(.*?)^\s*]", source, re.S | re.M)
            if pages:
                keys.update(re.findall(r'\["[^"]+",\s*"([\w-]+)"\]', pages[1]))
        else:
            tree = ast.parse(source, filename=path)
            if path != "styles/tokens.py" and any(
                isinstance(node, ast.Constant) and isinstance(node.value, str) and HEX_COLOR.search(node.value)
                for node in ast.walk(tree)
            ):
                raise RuntimeError(f"{path} 请从 styles/tokens.py 引用颜色")
            keys = {node.value for node in _python_keys(path, tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        missing = keys - MANIFEST.keys()
        if missing:
            raise RuntimeError(f"{path} 引用了未知图标：{sorted(missing)}")
