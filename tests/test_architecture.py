"""AGENTS.md 的业务包边界和样式约束，连同两个程序入口一起检查。"""

import ast
import re
from pathlib import Path
from xml.etree import ElementTree

from tools.icon_checks import MANIFEST, check_icon_files, check_icon_references

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = {
    "translation", "qml", "selection", "dictionary",
    "capture", "annotate", "pin", "ocr", "table", "export", "settings", "tray", "styles", "ui",
}


def _imported_modules(node, submodules):
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif not node.level:
        yield node.module
        # from pkg import child 也会加载未公开的子模块；styles 在 __all__ 中导出了 tokens。
        for alias in node.names:
            child = f"{node.module}.{alias.name}"
            if child in submodules and child != "styles.tokens":
                yield child


def test_architecture():
    files = list(ROOT.glob("*.py"))
    for package in PACKAGES:
        files.extend((ROOT / package).rglob("*.py"))
    paths = sorted(file.relative_to(ROOT) for file in files)
    submodules = {".".join(path.with_suffix("").parts[:2]) for path in paths if len(path.parts) > 1}

    violations = []
    for path in paths:
        source = (ROOT / path).read_text(encoding="utf-8")
        if "webengine" in source.lower():
            violations.append(f"{path}  禁止 WebEngine")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "setStyleSheet" and path != Path("styles/theme.py"):
                    violations.append(f"{path}:{node.lineno}  请在 styles/theme.py 中应用样式表")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for module in _imported_modules(node, submodules):
                    package, dot, _ = module.partition(".")
                    if path.parts[0] == "qml" and package in PACKAGES - {"qml", "ui", "styles"}:
                        violations.append(f"{path}:{node.lineno}  QML 桥不得依赖业务模块 {package}")
                    if path.parts[0] == "translation" and package in {"PySide6", "ocr", "table"}:
                        violations.append(f"{path}:{node.lineno}  离线包不应依赖 {package}")
                    if path.parts[0] == "styles" and package == "ui":
                        violations.append(f"{path}:{node.lineno}  样式层不应反向导入界面模块")
                    if path.parts[0] == "ocr" and package == "table":
                        violations.append(f"{path}:{node.lineno}  OCR 不应反向导入表格模块")
                    if (dot and package in PACKAGES and package != path.parts[0]
                            and module != "ui.motion"):
                        violations.append(f"{path}:{node.lineno}  请通过 {package} 的公开接口访问 {module}")
    assert not violations, "\n" + "\n".join(violations)


def test_qml_architecture():
    bridge = (ROOT / "qml/bridge.py").read_text(encoding="utf-8")
    assert "from styles import tokens" in bridge and 'setContextProperty("g"' in bridge
    assert "motion_enabled()" in bridge
    assert 'addImageProvider("icons",' in bridge
    views = sorted((ROOT / "qml").rglob("*.qml"))
    assert views
    for path in views:
        source = path.read_text(encoding="utf-8")
        assert "translation" not in path.relative_to(ROOT).as_posix().lower(), path
        assert "webengine" not in source.lower(), path
        assert not re.search(r"(?:font\.pixelSize|radius|spacing)\s*:\s*[1-9]", source), path


def test_icon_sources():
    check_icon_files(ROOT)
    check_icon_references(ROOT)
    assert len(MANIFEST) == 88
    assert MANIFEST['arrow-down']['codepoint'] == '0xe5db'
    assert MANIFEST['play']['codepoint'] == '0xe037'
    assert MANIFEST['pause']['codepoint'] == '0xe034'
    paths = set()
    for key in MANIFEST:
        svg = ElementTree.parse(ROOT / f"assets/icons/{key}.svg").getroot()
        assert svg.get("width") == svg.get("height") == "24", key
        assert svg.get("viewBox") == {"longshot": "0 0 24 24", "github": "0 0 98 98"}.get(key, "0 0 960 960"), key
        assert svg.get("fill") == "currentColor", key
        assert len(svg) == 1 and svg[0].tag == "{http://www.w3.org/2000/svg}path", key
        assert set(svg[0].attrib) == {"d"}, key
        outline = svg[0].attrib["d"]
        assert outline and outline not in paths, key
        paths.add(outline)
