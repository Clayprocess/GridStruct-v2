"""构建 Windows onedir 与便携 ZIP：python -X utf8 tools/build_portable.py。

需在现有项目环境中安装 PyInstaller 6.x。--check 仅检查依赖和资源。
--check-bootloader <官方 wheel> 确认已装的 PyInstaller 用的是自编引导程序（发布构建用）。
不包含 user-data、源码工作区或任何本机配置；失败产物保留以供排查。
"""

import argparse
import csv
import ctypes
from datetime import datetime
import hashlib
from importlib import metadata, util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.icon_checks import check_icon_files, check_icon_references
from update import EXES as EXECUTABLES, UPDATER, version_key

BOOTLOADER = Path("PyInstaller/bootloader/Windows-64bit-intel/runw.exe")
MODELS = ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", "slanet-plus.onnx")
DICTIONARY = "assets/app/dictionary/core.zdict"
GLOSSARY = "assets/app/glossary/builtin_finance_glossary.tsv"
DICTIONARY_LICENSE = "licenses/ECDICT.txt"
RUNTIME_PACKAGES = ("PySide6", "onnxruntime", "rapidocr", "XlsxWriter", "pypdfium2")


def version_numbers(version):
    numbers = version_key(version)[:3]
    if version.partition("-")[0].count(".") != 2:
        raise ValueError(f"版本号格式无效：{version!r}")
    return (*numbers, 0)


def write_version_files(directory, version):
    numbers = version_numbers(version)
    descriptions = ("截图与文字识别", "识别文档", "更新器")
    for filename, description in zip(EXECUTABLES, descriptions, strict=True):
        stem = Path(filename).stem
        fields = {
            "CompanyName": "Clayprocess",
            "FileDescription": f"GridStruct V2 {description}",
            "FileVersion": version,
            "InternalName": stem,
            "LegalCopyright": "Copyright © 2026 Clayprocess",
            "OriginalFilename": filename,
            "ProductName": "GridStruct V2",
            "ProductVersion": version,
        }
        strings = ",\n".join(f"StringStruct({key!r}, {value!r})" for key, value in fields.items())
        (directory / f"{stem}.txt").write_text(
            f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[\n"
            f"StringFileInfo([StringTable('080404B0', [{strings}])]),\n"
            "VarFileInfo([VarStruct('Translation', [0x0804, 1200])])])\n", encoding="utf-8")


def read_version_fields(path):
    dll = ctypes.WinDLL("version", use_last_error=True)
    size_of = dll.GetFileVersionInfoSizeW
    size_of.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    size_of.restype = ctypes.c_uint32
    load = dll.GetFileVersionInfoW
    load.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    query = dll.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.POINTER(ctypes.c_uint)]
    size = size_of(str(path), None)
    if not size:
        raise RuntimeError(f"{path} 缺少版本资源或文件不可读")
    buffer = ctypes.create_string_buffer(size)
    if not load(str(path), 0, size, buffer):
        raise RuntimeError(f"{path} 读取版本资源失败")
    fields = {}
    for key in ("ProductName", "ProductVersion", "FileVersion", "OriginalFilename"):
        value = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not query(buffer, rf"\StringFileInfo\080404B0\{key}", ctypes.byref(value), ctypes.byref(length)):
            raise RuntimeError(f"{path} 缺少版本字段 {key}")
        fields[key] = ctypes.wstring_at(value, length.value - 1)
    return fields


def verify_versions(bundle, version):
    for filename in EXECUTABLES:
        fields = read_version_fields(bundle / filename)
        expected = {"ProductName": "GridStruct V2", "ProductVersion": version,
                    "FileVersion": version, "OriginalFilename": filename}
        for key, value in expected.items():
            if fields.get(key) != value:
                raise RuntimeError(f"{filename} 的 {key} 应为 {value!r}，实际为 {fields.get(key)!r}")
        print(f"{filename} 版本资源核验通过：{version}")


def check_requirements():
    if sys.platform != "win32":
        raise RuntimeError("Windows 便携包必须在 Windows 上构建。")
    missing = [name for name in ("PyInstaller", "PySide6", "onnxruntime", "rapidocr", "xlsxwriter", "pypdfium2")
               if util.find_spec(name) is None]
    if missing:
        raise RuntimeError(f"缺少构建依赖：{', '.join(missing)}。PyInstaller 不会自动安装；请先在此虚拟环境中安装 PyInstaller 6.x。")
    if metadata.version("pyinstaller").split(".", 1)[0] != "6":
        raise RuntimeError("此 spec 使用 PyInstaller 6.x 的 _internal 目录布局，请使用 6.x 构建。")
    for name in MODELS:
        path = ROOT / "assets" / "models" / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"缺少本地 OCR 模型：{path}")
    check_icon_files(ROOT)
    check_icon_references(ROOT)
    path = ROOT / DICTIONARY
    if not path.is_file() or not 0 < path.stat().st_size <= 6_000_000:
        raise RuntimeError(f"便携词库缺失、为空或超过 6 MB：{path}")
    glossary = ROOT / GLOSSARY
    if not glossary.is_file() or glossary.stat().st_size == 0:
        raise RuntimeError(f"内置术语表缺失或为空：{glossary}")
    if not (ROOT / DICTIONARY_LICENSE).is_file():
        raise RuntimeError(f"缺少词库许可：{DICTIONARY_LICENSE}")
    for name in ("Material-Symbols.txt", "Apache-2.0.txt"):
        if not (ROOT / "licenses" / name).is_file():
            raise RuntimeError(f"缺少图标许可或声明：{name}")
    if not (ROOT / "assets" / "app" / "gridstruct.ico").is_file():
        raise RuntimeError("缺少应用图标 assets/app/gridstruct.ico，请先运行 tools/build_app_icon.py。")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_base_library(path):
    # PyInstaller 两次构建的模块遍历顺序不同。只固定 ZIP 容器，保留完整的 pyc 头和字节码。
    temp = path.with_suffix(".tmp")
    with ZipFile(path) as source, ZipFile(temp, "x") as target:
        for entry in sorted(source.infolist(), key=lambda item: item.filename):
            target.writestr(ZipInfo(entry.filename), source.read(entry))
    temp.replace(path)


def normalize_runtime(runtime):
    normalize_base_library(runtime / "base_library.zip")
    # pip 每次生成的命令行启动器哈希不同。它们只在构建机 Scripts 目录，不随便携包分发。
    for record in runtime.glob("*.dist-info/RECORD"):
        with record.open(encoding="utf-8", newline="") as source:
            rows = [row for row in csv.reader(source) if not row[0].startswith("../../Scripts/")]
        with record.open("w", encoding="utf-8", newline="") as dest:
            csv.writer(dest).writerows(rows)


def installed_bootloader():
    return Path(util.find_spec("PyInstaller").origin).parents[1] / BOOTLOADER


def check_bootloader(wheel):
    with ZipFile(wheel) as zipped:
        stock = hashlib.sha256(zipped.read(BOOTLOADER.as_posix())).hexdigest()
    current = sha256(installed_bootloader())
    print(f"官方引导程序 {stock}\n当前引导程序 {current}")
    if current == stock:
        raise RuntimeError("PyInstaller 仍在使用官方预编译引导程序；请设置 PYINSTALLER_COMPILE_BOOTLOADER=1 并用 --no-binary pyinstaller 重装。")


def write_feedback(bundle):
    recipient = os.environ.get("FEEDBACK_TEAMS_EMAIL", "").strip()
    (bundle / "_internal/assets/app/feedback.txt").write_text(recipient, encoding="utf-8")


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
        # PySide6 递归依赖包含独立的 WebEngine 包，spec 已排除它，verify_runtime 也已核验。
        if directory.name.casefold().startswith("pyside6_webengine-"):
            continue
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


def verify_exe_icon(path, resources):
    # PyInstaller 将 ICO 拆成图标组和各尺寸的 PNG，任务栏按资源 ID 1 取整组。
    ico = (ROOT / "assets/app/gridstruct.ico").read_bytes()
    groups = resources.get(14, {}).get(1, {})  # RT_GROUP_ICON
    count = int.from_bytes(ico[4:6], "little")
    group = ico[:6]
    for index in range(count):
        entry = 6 + index * 16
        length, offset = struct.unpack_from("<II", ico, entry + 8)
        icon_id = index + 1
        group += ico[entry:entry + 12] + struct.pack("<H", icon_id)
        images = resources.get(3, {}).get(icon_id, {})  # RT_ICON
        if ico[offset:offset + length] not in images.values():
            raise RuntimeError(f"{path.name} 图标资源 {icon_id} 缺失或不一致。")
    if group not in groups.values():
        raise RuntimeError(f"{path.name} 缺少完整的应用图标组。")


def verify_exe_manifest(path, resources):
    # Windows 从 RT_MANIFEST 的资源 ID 1 读取进程兼容性与 DPI 感知声明。
    manifests = resources.get(24, {}).get(1, {})
    namespace = {
        "c": "urn:schemas-microsoft-com:compatibility.v1",
        "asm": "urn:schemas-microsoft-com:asm.v3",
        "ws": "http://schemas.microsoft.com/SMI/2016/WindowsSettings",
    }
    win10 = "{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"
    query = f"c:compatibility/c:application/c:supportedOS[@Id='{win10}']"
    roots = [ET.fromstring(data) for data in manifests.values()]
    if not roots or any(root.find(query, namespace) is None for root in roots):
        raise RuntimeError(f"{path.name} 缺少 Windows 10/11 supportedOS 声明。")
    dpi_query = "asm:application/asm:windowsSettings/ws:dpiAwareness"
    for root in roots:
        values = {item.strip().lower() for item in root.findtext(dpi_query, "", namespace).split(",")}
        if "permonitorv2" not in values:
            raise RuntimeError(f"{path.name} 缺少 PerMonitorV2 DPI 声明。")
        if root.findtext("asm:application/asm:windowsSettings/ws:longPathAware", "", namespace) != "true":
            raise RuntimeError(f"{path.name} 缺少 longPathAware 长路径支持声明。")


def verify_executables(bundle, version):
    for name in EXECUTABLES:
        if not (bundle / name).is_file():
            raise RuntimeError(f"构建未输出 {name}。")

    verify_versions(bundle, version)
    from PyInstaller.utils.win32.winresource import get_resources

    for name in EXECUTABLES:
        resources = get_resources(str(bundle / name), types=[3, 14, 24])
        verify_exe_icon(bundle / name, resources)
        verify_exe_manifest(bundle / name, resources)


def verify_runtime(bundle):
    runtime = bundle / "_internal"
    if any(runtime.rglob("icuuc.dll")):
        raise RuntimeError("包内第三方 icuuc.dll 会遮蔽 Qt 所需的 Windows 系统 ICU。")
    if any("webengine" in path.name.lower() for path in runtime.rglob("*")):
        raise RuntimeError("便携包不得包含 WebEngine。")
    check_icon_files(runtime)
    resources = list((ROOT / "assets" / "icons").iterdir()) + list((ROOT / "assets" / "app").glob("*.svg"))
    resources += [ROOT / "assets" / "models" / name for name in MODELS]
    resources.append(ROOT / DICTIONARY)
    resources.append(ROOT / GLOSSARY)
    resources += list((ROOT / "qml").rglob("*.qml"))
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
    for name in ("pypdfium2/version.json", "pypdfium2_raw/version.json", "pypdfium2_raw/pdfium.dll"):
        if not (runtime / name).is_file():
            raise RuntimeError(f"便携包缺少 PDF 文字层组件：{name}")
    # 独立进程加载包内原生 DLL，捕获缺失导出符号；不创建 QApplication 或窗口。
    subprocess.run(
        [sys.executable, "-c", "\n".join((
            "import ctypes, os, sys",
            "from pathlib import Path",
            "root = Path(sys.argv[1])",
            "handles = [os.add_dll_directory(str(root / part)) for part in ('', 'PySide6', 'shiboken6')]",
            "names = ('Core', 'Gui', 'Widgets', 'Qml', 'Quick', 'QuickWidgets', 'QuickControls2')",
            "loaded = [ctypes.WinDLL(str(root / 'PySide6' / f'Qt6{name}.dll')) for name in names]",
            "ctypes.CDLL(str(root / 'pypdfium2_raw' / 'pdfium.dll')).FPDFText_GetCharBox",
        )), str(runtime)],
        check=True,
    )
    return hashes


def verify_frozen_imports(bundle, work):
    for name in EXECUTABLES:
        if name == UPDATER:
            continue
        report = work / f"{name}.imports.log"
        print(f"冻结导入自检：{name}", flush=True)
        result = subprocess.run(
            [bundle / name, "--smoke-check-imports"], cwd=bundle, timeout=30,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "GRIDSTRUCT_SMOKE_ERROR": str(report)},
        )
        if result.returncode:
            detail = report.read_text(encoding="utf-8") if report.exists() else ""
            raise RuntimeError(f"{name} 导入自检失败（退出码 {result.returncode}）\n{detail}")
        if (bundle / "user-data").exists():
            raise RuntimeError(f"{name} 导入自检不应创建 user-data。")
        print(f"冻结导入自检通过：{name}")


def verify_archive(archive, bundle, resource_hashes):
    notices = [bundle / "LICENSE", bundle / "THIRD_PARTY_NOTICES.md"]
    notices.extend(path for path in (bundle / "licenses").rglob("*") if path.is_file())
    expected = {path.relative_to(bundle).as_posix(): sha256(path) for path in notices}
    expected.update({name: sha256(bundle / name) for name in EXECUTABLES})
    for model in MODELS:
        relative = f"assets/models/{model}"
        expected[f"_internal/{relative}"] = resource_hashes[relative]
    for relative, digest in resource_hashes.items():
        if relative == DICTIONARY:
            expected[f"_internal/{relative}"] = digest
            expected[DICTIONARY_LICENSE] = sha256(ROOT / DICTIONARY_LICENSE)
        if relative == GLOSSARY:
            expected[f"_internal/{relative}"] = digest
        if relative.startswith(("qml/", "assets/icons/")):
            expected[f"_internal/{relative}"] = digest

    with ZipFile(archive) as zipped:
        seen_assets = set()
        for name in zipped.namelist():
            path = name.rstrip("/\\").replace("\\", "/")
            parts = [part.rstrip(" .").casefold() for part in path.split("/")]
            filename = parts[-1]
            if (parts[1:4] == ["_internal", "assets", "icons"]
                    or parts[1:5] in (["_internal", "assets", "app", "dictionary"],
                                      ["_internal", "assets", "app", "glossary"])):
                relative = path.partition("/")[2]
                if relative not in expected or relative in seen_assets:
                    raise RuntimeError(f"ZIP 资源重复或超出清单：{name}")
                seen_assets.add(relative)
            if ("translation" in parts or filename.endswith(".gguf")
                    or (filename.startswith("llama-") and filename.endswith(".exe"))
                    or (filename.startswith(("llama", "ggml")) and filename.endswith(".dll"))
                    or filename == "mtmd.dll"):
                raise RuntimeError(f"主包夹带翻译扩展：{name}")
        invalid = zipped.testzip()
        if invalid is not None:
            raise RuntimeError(f"ZIP CRC 校验失败：{invalid}")
        names = set(zipped.namelist())
        for relative, digest in expected.items():
            name = f"{bundle.name}/{relative}"
            if name not in names or hashlib.sha256(zipped.read(name)).hexdigest() != digest:
                raise RuntimeError(f"ZIP 文件缺失或内容不一致：{relative}")
    print(f"ZIP 内容核验通过：{len(EXECUTABLES)} 个 EXE、{len(MODELS)} 个模型、{len(notices)} 份许可与声明。")


def write_readme(bundle):
    (bundle / "使用说明.txt").write_text(
        r"""GridStruct V2 上手小指南

感谢使用 GridStruct V2。日常功能大多集中在快捷键和系统托盘里，
花一分钟看完下面几条，很快就能顺手用起来。


一、解压与放置

便携版请完整解压到可写的本地目录（如 D:\GridStruct），
避开 OneDrive 等同步文件夹；以后换位置时，整个文件夹一起移动。

如果想省去手动解压，可在项目主页下载 Windows 安装包，
安装完成后会自动建好开始菜单快捷方式。


二、两个启动入口

GridStruct-V2.exe
日常从这里启动，程序会常驻系统托盘。
单击托盘图标即可截图，右键打开设置或退出。

GridStruct-Doc.exe
直接进入文档识别工作台，方便处理图片或 PDF。
打开后选文件，或者直接把文件拖到图标上都可以。


三、默认快捷键

托盘程序运行时

  Alt+1    截图标注
  Alt+2    贴图到桌面（剪贴板图片或文字）
  Alt+4    区域录屏
  Alt+T    划词查词与翻译（先在其他软件中选中文字）

截图框选后

  O        快捷识字
  T        送入识别工作台提取表格

全局快捷键如果想换个按法，右键托盘图标打开「设置 → 快捷键」就能调整。


四、数据保存与更新

设置、贴图记录、自定义术语表和离线翻译扩展包，
都存放在同目录的 user-data 文件夹里。

在「设置 → 关于」可一键检查更新，按提示升级，
全部个人数据都会原样保留。


五、卸载方式

如果开启过开机自启，先在「设置 → 常规」里关闭，
保存好手头内容并关掉文档窗口，再右键托盘图标选择「退出」。

便携版：直接删除整个文件夹即可；
想保留个人数据，先将 user-data 移出文件夹。

安装版：在 Windows「设置 → 应用」中卸载 GridStruct V2，
默认会保留 user-data 里的个人数据。


六、更多帮助

项目主页      https://gridstruct.clayclay.cc/
完整使用说明  https://gridstruct.clayclay.cc/guide
""",
        encoding="utf-8-sig",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅检查构建依赖和本地资源")
    parser.add_argument("--output", type=Path, help="新建输出目录；已存在的目录不会覆盖")
    parser.add_argument("--check-bootloader", type=Path, metavar="WHEEL", help="与官方 PyInstaller wheel 比对引导程序后退出")
    args = parser.parse_args()
    check_requirements()
    if args.check_bootloader:
        check_bootloader(args.check_bootloader)
        return 0
    if args.check:
        print("构建依赖、OCR/表格模型与图标已就绪；尚未执行打包。")
        return 0
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = (args.output or ROOT / "dist" / f"portable-{stamp}").resolve()
    output.mkdir(parents=True, exist_ok=False)
    work = ROOT / "build" / f"portable-{stamp}"
    work.mkdir(parents=True, exist_ok=False)
    settings = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    version = re.search(r'^_VERSION = "(.+)"', settings, re.MULTILINE).group(1)
    write_version_files(work, version)
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(output),
         "--workpath", str(work), str(ROOT / "gridstruct-v2.spec"), "--", str(work)],
        cwd=ROOT,
        check=True,
    )
    bundle = output / "GridStruct-V2"
    # 单独分析，避免把更新器的 Python 运行库并入两个主入口共用的 _internal。
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--onefile", "--windowed", "--noupx",
         "--name", Path(UPDATER).stem, "--icon", ROOT / "assets/app/gridstruct.ico",
         "--manifest", ROOT / "app.manifest",
         "--version-file", work / f"{Path(UPDATER).stem}.txt",
         "--paths", ROOT, "--specpath", work, "--workpath", work, "--distpath", bundle,
         ROOT / "update/restart.py"],
        cwd=ROOT,
        check=True,
    )
    verify_executables(bundle, version)
    normalize_runtime(bundle / "_internal")
    hashes = verify_runtime(bundle)
    verify_frozen_imports(bundle, work)
    write_feedback(bundle)
    copy_licenses(bundle)
    manifest = {
        "format": "Windows onedir portable",
        "built_at": datetime.now().astimezone().isoformat(),
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "dependencies": {name: metadata.version(name) for name in ("pyinstaller", *RUNTIME_PACKAGES)},
        "bootloader_sha256": sha256(installed_bootloader()),
        "resource_sha256": hashes,
        "native_dependency_load_verified": True,
        "frozen_imports_verified": True,
        "runtime_verified": False,
    }
    (bundle / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_readme(bundle)
    archive = output / "GridStruct-V2-portable.zip"
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as zipped:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                zipped.write(file, file.relative_to(output))
    verify_archive(archive, bundle, hashes)
    print(f"便携目录：{bundle}")
    print(f"ZIP：{archive}")
    print("资源与冻结入口导入自检通过；尚未进行真实桌面验收。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"构建失败：{exc}", file=sys.stderr)
        raise SystemExit(1)
