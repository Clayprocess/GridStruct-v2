# Windows 便携目录包；资源路径保持与源码中的 __file__/../assets 一致。
from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH)
# Qt 6.12 使用 Windows ICU；外部工具的 PATH 可使收集器误选同名 ICU 78。
# 仅修改构建子进程，不改用户 PATH；项目依赖仍由各包的 hook 收集。
windows = Path(os.environ["SystemRoot"])
os.environ["PATH"] = os.pathsep.join(str(path) for path in (
    Path(sys.executable).parent, Path(sys.base_prefix),
    Path(sys.base_prefix) / "DLLs", windows / "System32", windows,
))
optional_engines = (
    "rapidocr.inference_engine.mnn",
    "rapidocr.inference_engine.openvino",
    "rapidocr.inference_engine.paddle",
    "rapidocr.inference_engine.pytorch",
    "rapidocr.inference_engine.tensorrt",
)

datas = [
    (str(root / "assets" / "icons"), "assets/icons"),
    # 词库归入现有 app 更新层，只带压缩成品。
    (str(root / "assets" / "app" / "dictionary" / "core.zdict"), "assets/app/dictionary"),
    (str(root / "assets" / "app" / "translation" / "builtin_finance_glossary.tsv"), "assets/app/translation"),
    (str(root / "assets" / "models"), "assets/models"),
]
datas += [(str(path), "assets/app") for path in (root / "assets/app").iterdir() if path.is_file()]
datas += [(str(path), str(path.parent.relative_to(root))) for path in (root / "qml").rglob("*.qml")]
# RapidOCR 懒加载入口和 YAML 配置不在静态 import 链中；模型只打包仓库版本。
datas += collect_data_files("rapidocr", excludes=["models/**"])
datas += copy_metadata("rapidocr")
for package in ("pypdfium2", "pypdfium2_raw"):
    datas += collect_data_files(package, includes=["version.json"])
hiddenimports = collect_submodules(
    "rapidocr", filter=lambda name: not name.startswith(optional_engines)
)

# 两个入口独立生成 PYZ。PEP 562 导出（尤其是 table._EXPORTS 拼出的模块名）不能靠静态分析收齐。
hiddenimports += collect_submodules("table", on_error="raise")
hiddenimports += collect_submodules("selection", on_error="raise")
hiddenimports += collect_submodules("translation", on_error="raise")
hiddenimports += ["PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2"]


def analysis(script):
    return Analysis(
        [str(root / script)],
        pathex=[str(root)],
        binaries=collect_dynamic_libs("onnxruntime") + collect_dynamic_libs("pypdfium2_raw"),
        datas=datas,
        hiddenimports=hiddenimports,
        hookspath=[str(root / "tools" / "hooks")],
        hooksconfig={},
        runtime_hooks=[],
        excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineQuick", "PySide6.QtWebEngineWidgets",
                  "PyQt5", "PyQt6", "PySide2", "torch", "tensorflow", "paddle", "openvino", "tensorrt", "MNN"],
        noarchive=False,
    )


# build_portable.py 在 -- 后传入三份版本文件所在目录。
versions = Path(sys.argv[1])


def executable(a, name):
    return EXE(
        PYZ(a.pure),
        a.scripts,
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        manifest=str(root / "app.manifest"),
        icon=str(root / "assets" / "app" / "gridstruct.ico"),
        version=str(versions / f"{name}.txt"),
        contents_directory="_internal",
    )


# 托盘主程序与识别文档独立入口同包：两个 EXE 共用一份 _internal（Qt、onnxruntime、模型），包体积基本不变。
tray = analysis("main.py")
document = analysis("document_main.py")
for destination, source, _ in tray.binaries + document.binaries:
    if Path(destination).name.lower() == "icuuc.dll":
        raise RuntimeError(f"Qt 必须使用 Windows 系统 ICU，不得打包同名第三方 DLL：{source}")
coll = COLLECT(
    executable(tray, "GridStruct-V2"),
    executable(document, "GridStruct-Doc"),
    tray.binaries, tray.datas, document.binaries, document.datas,
    strip=False, upx=False, name="GridStruct-V2",
)
