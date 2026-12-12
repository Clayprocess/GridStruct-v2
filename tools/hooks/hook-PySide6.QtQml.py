"""只收集本项目实际导入的 Qt Quick 模块，避免默认钩子连带收集 WebEngine 等插件及其 DLL。"""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
modules = {
    "QtQml", "QtQml/Models", "QtQml/WorkerScript", "QtQuick", "QtQuick/Templates",
    "QtQuick/Controls/impl", "QtQuick/Controls/Basic", "QtQuick/Controls/Basic/impl",
}
root = Path(pyside6_library_info.qt_rel_dir) / "qml"
plugins, resources = pyside6_library_info.collect_qtqml_files()
for target, entries in ((binaries, plugins), (datas, resources)):
    for source, destination in entries:
        if Path(destination).relative_to(root).as_posix() in modules:
            target.append((source, destination))

collected = {Path(dest).relative_to(root).as_posix() for src, dest in datas if Path(src).name == "qmldir"}
if modules - collected:
    raise RuntimeError(f"缺少 Qt Quick 模块：{sorted(modules - collected)}")
