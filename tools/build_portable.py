"""构建 Windows onedir 与便携 ZIP：python -X utf8 tools/build_portable.py。

需在现有项目环境中安装 PyInstaller 6.x。--check 仅检查依赖和资源。
--check-bootloader <官方 wheel> 确认已装的 PyInstaller 用的是自编引导程序（发布构建用）。
不包含 user-data、源码工作区或任何本机配置；失败产物保留以供排查。
"""

import argparse
from datetime import datetime
import hashlib
from importlib import metadata, util
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
BOOTLOADER = Path("PyInstaller/bootloader/Windows-64bit-intel/runw.exe")
MODELS = ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", "slanet-plus.onnx")
EXECUTABLES = ("GridStruct-V2.exe", "GridStruct-V2 识别文档.exe")
RUNTIME_PACKAGES = ("PySide6", "onnxruntime", "rapidocr", "XlsxWriter")


def check_requirements():
    if sys.platform != "win32":
        raise RuntimeError("Windows 便携包必须在 Windows 上构建。")
    missing = [name for name in ("PyInstaller", "PySide6", "onnxruntime", "rapidocr", "xlsxwriter") if util.find_spec(name) is None]
    if missing:
        raise RuntimeError(f"缺少构建依赖：{', '.join(missing)}。PyInstaller 不会自动安装；请先在此虚拟环境中安装 PyInstaller 6.x。")
    if metadata.version("pyinstaller").split(".", 1)[0] != "6":
        raise RuntimeError("此 spec 使用 PyInstaller 6.x 的 _internal 目录布局，请使用 6.x 构建。")
    for name in MODELS:
        path = ROOT / "assets" / "models" / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"缺少本地 OCR 模型：{path}")
    if not any((ROOT / "assets" / "icons").glob("*.svg")):
        raise RuntimeError("assets/icons/ 中没有 SVG 图标。")
    if not (ROOT / "assets" / "app" / "gridstruct.ico").is_file():
        raise RuntimeError("缺少应用图标 assets/app/gridstruct.ico，请先运行 tools/build_app_icon.py。")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def installed_bootloader():
    return Path(util.find_spec("PyInstaller").origin).parents[1] / BOOTLOADER


def check_bootloader(wheel):
    with ZipFile(wheel) as zipped:
        stock = hashlib.sha256(zipped.read(BOOTLOADER.as_posix())).hexdigest()
    current = sha256(installed_bootloader())
    print(f"官方引导程序 {stock}\n当前引导程序 {current}")
    if current == stock:
        raise RuntimeError("PyInstaller 仍在使用官方预编译引导程序；请设置 PYINSTALLER_COMPILE_BOOTLOADER=1 并用 --no-binary pyinstaller 重装。")


def copy_licenses(bundle):
    from PyInstaller.utils.hooks import copy_metadata

    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / name, bundle / name)
    licenses = bundle / "licenses"
    shutil.copytree(ROOT / "licenses", licenses)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")

    # 按构建环境解析运行依赖；PyInstaller 只分发引导程序。
    metadata_dirs = set(copy_metadata("pyinstaller"))
    for name in RUNTIME_PACKAGES:
        metadata_dirs.update(copy_metadata(name, recursive=True))
    for source, _ in sorted(metadata_dirs):
        directory = Path(source)
        destination = licenses / "packages" / directory.name
        for entry in directory.iterdir():
            if entry.name.lower() == "licenses" and entry.is_dir():
                shutil.copytree(entry, destination / entry.name)
            elif entry.is_file() and entry.name.lower().startswith(("licen", "notice", "copying")):
                destination.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(entry, destination / entry.name)

    # ONNX Runtime 把主许可和原生库声明放在模块目录中。
    runtime = metadata.distribution("onnxruntime")
    destination = licenses / "packages" / f"onnxruntime-{runtime.version}"
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "ThirdPartyNotices.txt"):
        shutil.copyfile(runtime.locate_file(f"onnxruntime/{name}"), destination / name)


def verify_bundle(bundle):
    for name in EXECUTABLES:
        if not (bundle / name).is_file():
            raise RuntimeError(f"构建未输出 {name}。")
    runtime = bundle / "_internal"
    if any(runtime.rglob("*.gguf")):
        raise RuntimeError("翻译权重不得嵌入 EXE 依赖目录，必须使用共用旁置目录。")
    if any(runtime.rglob("icuuc.dll")):
        raise RuntimeError("包内第三方 icuuc.dll 会遮蔽 Qt 所需的 Windows 系统 ICU。")
    resources = list((ROOT / "assets" / "icons").glob("*.svg")) + list((ROOT / "assets" / "app").glob("*.svg"))
    resources += [ROOT / "assets" / "models" / name for name in MODELS]
    hashes = {}
    for source in resources:
        relative = source.relative_to(ROOT)
        packaged = runtime / relative
        expected = sha256(source)
        if not packaged.is_file() or sha256(packaged) != expected:
            raise RuntimeError(f"包内资源缺失或不一致：{relative}")
        hashes[str(relative).replace("\\", "/")] = expected
    platform_path = Path("PySide6/plugins/platforms/qwindows.dll")
    platform_source = Path(util.find_spec("PySide6").origin).parent / "plugins/platforms/qwindows.dll"
    packaged_platform = runtime / platform_path
    expected = sha256(platform_source)
    if not packaged_platform.is_file() or sha256(packaged_platform) != expected:
        raise RuntimeError("Qt Windows 平台插件缺失或哈希不一致。")
    hashes[platform_path.as_posix()] = expected
    # 独立进程加载包内原生 DLL，捕获缺失导出符号；不创建 QApplication 或窗口。
    subprocess.run(
        [sys.executable, "-c", "\n".join((
            "import ctypes, os, sys",
            "from pathlib import Path",
            "root = Path(sys.argv[1])",
            "handles = [os.add_dll_directory(str(root / part)) for part in ('', 'PySide6', 'shiboken6')]",
            "loaded = [ctypes.WinDLL(str(root / 'PySide6' / name)) for name in ('Qt6Core.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll')]",
        )), str(runtime)],
        check=True,
    )
    return hashes


def verify_archive(archive, bundle, resource_hashes, translation_hashes=None):
    notices = [bundle / "LICENSE", bundle / "THIRD_PARTY_NOTICES.md"]
    notices.extend(path for path in (bundle / "licenses").rglob("*") if path.is_file())
    expected = {path.relative_to(bundle).as_posix(): sha256(path) for path in notices}
    expected.update({name: sha256(bundle / name) for name in EXECUTABLES})
    expected.update(translation_hashes or {})
    for model in MODELS:
        relative = f"assets/models/{model}"
        expected[f"_internal/{relative}"] = resource_hashes[relative]

    with ZipFile(archive) as zipped:
        invalid = zipped.testzip()
        if invalid is not None:
            raise RuntimeError(f"ZIP CRC 校验失败：{invalid}")
        names = set(zipped.namelist())
        for relative, digest in expected.items():
            name = f"{bundle.name}/{relative}"
            if name not in names:
                raise RuntimeError(f"ZIP 文件缺失或内容不一致：{relative}")
            with zipped.open(name) as stream:
                actual = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    actual.update(chunk)
            if actual.hexdigest() != digest:
                raise RuntimeError(f"ZIP 文件缺失或内容不一致：{relative}")
    print(f"ZIP 内容核验通过：{len(EXECUTABLES)} 个 EXE、{len(MODELS)} 个模型、{len(notices)} 份许可与声明。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅检查构建依赖和本地资源")
    parser.add_argument("--output", type=Path, help="新建输出目录；已存在的目录不会覆盖")
    parser.add_argument("--check-bootloader", type=Path, metavar="WHEEL", help="与官方 PyInstaller wheel 比对引导程序后退出")
    parser.add_argument("--trial-translation", action="store_true", help="仅指定 PR：下载固定离线模型至两个 EXE 共用目录")
    parser.add_argument("--prepared-translation", type=Path, help="复用构建前已诊断的模型根目录，移动到最终包而非复制")
    args = parser.parse_args()
    check_requirements()
    if args.check_bootloader:
        check_bootloader(args.check_bootloader)
        return 0
    if args.check:
        print("构建依赖、OCR/表格模型与图标已就绪；尚未执行打包。")
        return 0
    from translation.service import TRIAL_TRANSLATION_ENABLED
    if TRIAL_TRANSLATION_ENABLED != args.trial_translation:
        raise RuntimeError("试用代码必须连同模型构建；正式构建不能开启试用功能。")
    if args.prepared_translation and not args.trial_translation:
        raise RuntimeError("预置翻译目录只能用于试用构建。")
    trial_head = None
    if args.trial_translation:
        from tools.trial_translation_bundle import require_trial_event
        trial_head = require_trial_event()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = (args.output or ROOT / "dist" / f"portable-{stamp}").resolve()
    output.mkdir(parents=True, exist_ok=False)
    work = ROOT / "build" / f"portable-{stamp}"
    work.mkdir(parents=True, exist_ok=False)
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(output),
         "--workpath", str(work), str(ROOT / "gridstruct-v2.spec")],
        cwd=ROOT,
        check=True,
    )
    bundle = output / "GridStruct-V2"
    hashes = verify_bundle(bundle)
    copy_licenses(bundle)
    translation_hashes = {}
    if args.trial_translation:
        from tools.trial_translation_bundle import prepare_directory, bundle_hashes
        if args.prepared_translation:
            from translation.package import CANDIDATE, verify_install
            from threading import Event
            verify_install(args.prepared_translation / CANDIDATE.package_id, CANDIDATE, Event())
            shutil.move(str(args.prepared_translation), str(bundle / "translation"))
        else:
            prepare_directory(bundle / "translation")
        translation_hashes = bundle_hashes(bundle)
    manifest = {
        "format": "Windows onedir portable",
        "built_at": datetime.now().astimezone().isoformat(),
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "dependencies": {name: metadata.version(name) for name in ("pyinstaller", *RUNTIME_PACKAGES)},
        "bootloader_sha256": sha256(installed_bootloader()),
        "resource_sha256": hashes,
        "native_dependency_load_verified": True,
        "runtime_verified": False,
        "trial_head_sha": trial_head,
        "translation_sha256": translation_hashes,
        "translation_quality_approved": False,
    }
    (bundle / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (bundle / "使用说明.txt").write_text(
        "解压整个 GridStruct-V2 文件夹到可写目录，双击 GridStruct-V2.exe。\n"
        "应用常驻系统托盘；默认 Ctrl+1 截图。\n"
        "“GridStruct-V2 识别文档.exe”是独立的识别文档入口：直接选图片或 PDF 识别表格，也可以把文件拖到它上面。\n"
        "_internal 目录包含程序依赖、图标与本地 OCR 模型，请勿单独移动 EXE。\n"
        "配置和历史保存于同目录 user-data；移动整个文件夹可一并迁移。\n"
        "本包已检查资源完整性，尚需在目标 Windows 电脑验证截图、OCR 和贴图。\n",
        encoding="utf-8-sig",
    )
    if args.trial_translation:
        shutil.copyfile(ROOT / "docs" / "translation-trial.md", bundle / "离线翻译试用说明.md")
    archive = output / "GridStruct-V2-portable.zip"
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as zipped:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                compression = ZIP_STORED if file.name in ("model.gguf", "runtime.zip") else ZIP_DEFLATED
                zipped.write(file, file.relative_to(output), compress_type=compression)
    verify_archive(archive, bundle, hashes, translation_hashes)
    archive.with_suffix(".zip.sha256").write_text(f"{sha256(archive)}  {archive.name}\n", encoding="ascii")
    print(f"便携目录：{bundle}")
    print(f"ZIP：{archive}")
    print("资源校验通过；未启动程序或进行真实桌面验收。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"构建失败：{exc}", file=sys.stderr)
        raise SystemExit(1)
