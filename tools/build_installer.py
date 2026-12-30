"""用 Inno Setup 6 将 Windows 便携目录封装为单用户安装包。--dry-run 只校验并打印脚本。"""

import argparse
import os
from pathlib import Path
import re
import shutil
from string import Template
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_portable import EXECUTABLES, sha256, version_numbers

SCRIPT = ROOT / "tools/installer/gridstruct.iss"
ICON = Path("assets/app/gridstruct.ico")


def find_iscc():
    override = os.environ.get("ISCC_PATH")
    if override:
        if not Path(override).is_file():
            raise FileNotFoundError(f"ISCC_PATH 未指向编译器：{override}")
        return Path(override)
    found = shutil.which("ISCC.exe")
    if found:
        return Path(found)
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if key in os.environ:
            base = Path(os.environ[key])
            if key == "LOCALAPPDATA":
                base /= "Programs"
            path = base / "Inno Setup 6/ISCC.exe"
            if path.is_file():
                return path
    raise FileNotFoundError("找不到 Inno Setup 6，请设置 ISCC_PATH 指向 ISCC.exe。")


def verify_manifest(resources):
    # Windows 以 RT_MANIFEST 的 ID 1 决定启动权限，不能只搜索 EXE 中的字符串。
    manifests = resources.get(24, {}).get(1, {})
    if not manifests:
        raise RuntimeError("安装包缺少启动清单。")
    for data in manifests.values():
        levels = ET.fromstring(data).findall(".//{*}requestedExecutionLevel")
        if [node.get("level") for node in levels] != ["asInvoker"]:
            raise RuntimeError("安装包启动权限必须是 asInvoker。")


def build(script, exe):
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows 编译；其他平台请使用 --dry-run。")
    from PyInstaller.utils.win32.winresource import get_resources

    compiler = find_iscc()
    exe.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        # Inno Setup 6 旧版本用 BOM 区分 UTF-8 和系统代码页，避免中文快捷方式乱码。
        path = Path(temp) / SCRIPT.name
        path.write_text(script, encoding="utf-8-sig")
        subprocess.run([compiler, "/Qp", path], check=True)
    with exe.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise RuntimeError(f"安装包不是有效的 Windows EXE：{exe}")
    verify_manifest(get_resources(str(exe), types=[24]))
    checksum = exe.with_suffix(".exe.sha256")
    checksum.write_text(f"{sha256(exe)}  {exe.name}\n", encoding="ascii")
    print(f"安装包 asInvoker 核验通过：{exe}\n校验文件：{checksum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="默认读取 settings/dialog.py 的 _VERSION")
    parser.add_argument("--source-dir", type=Path, default=ROOT / "dist/release/GridStruct-V2")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist/installer")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    version = args.version
    if version is None:
        settings = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
        version, = re.findall(r'^_VERSION = "([^"\n]+)"$', settings, re.MULTILINE)
    numbers = version_numbers(version)
    source, output = args.source_dir.resolve(), args.output_dir.resolve()
    if output.is_relative_to(source):
        parser.error("输出目录不能位于便携源目录内。")
    if output.exists() and not output.is_dir():
        parser.error(f"输出目录不是文件夹：{output}")
    for path in (ROOT / ICON, source / "_internal" / ICON, *(source / name for name in EXECUTABLES)):
        if not path.is_file() or not path.stat().st_size:
            parser.error(f"文件缺失或为空：{path}")
    basename = f"GridStruct-V2-v{version}-Setup"
    script = Template(SCRIPT.read_text(encoding="utf-8")).substitute(
        version=version, file_version=".".join(map(str, numbers)), icon=ROOT / ICON,
        source=source, output=output, basename=basename,
    )
    if args.dry_run:
        print(script)
    else:
        build(script, output / f"{basename}.exe")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, ET.ParseError) as error:
        sys.exit(f"安装包构建失败：{error}")
