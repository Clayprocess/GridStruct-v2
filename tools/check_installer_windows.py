"""在 Windows 普通用户的独立配置文件中实测安装、原地覆盖与卸载。"""

import argparse
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

SILENT = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
UNINSTALL_KEY = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
                 r"\{98DAB725-0C40-4465-BCD6-16E7E7FBBFCD}_is1")


def registered():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY):
            return True
    except FileNotFoundError:
        return False


def check(setup):
    if ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("请在非管理员账户下运行安装冒烟。")
    root = Path(os.environ["LOCALAPPDATA"]) / "GridStruct-V2-InstallerSmoke"
    programs = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"
    links = (programs / "GridStruct V2.lnk", programs / "GridStruct 文档识别.lnk",
             Path(os.environ["USERPROFILE"]) / "Desktop/GridStruct V2.lnk")
    if registered() or any(link.exists() for link in links):
        raise RuntimeError("当前用户已有 GridStruct 安装记录或快捷方式，请使用干净账户。")
    # 只允许清理这次创建的目录，不复用上次或用户已有的内容。
    root.mkdir()
    try:
        roundtrip(setup, root, links)
    finally:
        shutil.rmtree(root)


def roundtrip(setup, root, links):
    app = root / "GridStruct-V2.exe"
    doc = root / "GridStruct-Doc.exe"
    uninstaller = root / "unins000.exe"
    files = (app, doc, root / "GridStruct-Updater.exe", uninstaller, *links)
    sentinels = {
        root / "user-data/settings.ini": b"[General]\r\ntheme=dark\r\n",
        root / "user-data/translation/glossary/sentinel.tsv": "GridStruct\t保留\r\n".encode(),
    }

    def install():
        subprocess.run([setup, *SILENT, f"/DIR={root}"], check=True, timeout=300)
        assert registered() and (root / "_internal").is_dir()
        assert list(root.glob("unins*.exe")) == [uninstaller]
        for path in files:
            assert path.is_file(), path

    try:
        install()
        subprocess.run([app, "--smoke-check-imports"], cwd=root, check=True, timeout=60,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        assert not (root / "user-data").exists()
        print("PASS 非管理员首次安装与冻结导入", flush=True)

        for path, data in sentinels.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # 让第二次安装必须补回程序文件，避免空操作也通过。
        doc.unlink()
        install()
        for path, data in sentinels.items():
            assert path.read_bytes() == data, path
        print("PASS 原地覆盖修复程序文件，保留设置与词表", flush=True)
    finally:
        if uninstaller.exists():
            subprocess.run([uninstaller, *SILENT], check=True, timeout=180)
            # Inno 从临时副本删除原卸载器，启动进程退出时文件可能仍在。
            deadline = time.monotonic() + 30
            while uninstaller.exists() and time.monotonic() < deadline:
                time.sleep(0.2)
    assert not registered() and not (root / "_internal").exists()
    for path in files:
        assert not path.exists(), path
    for path, data in sentinels.items():
        assert path.read_bytes() == data, path
    print("PASS 卸载移除程序、快捷方式和卸载项，逐字节保留设置与词表")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("setup", type=Path)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("需要 Windows 普通用户环境。")
    check(args.setup.resolve())
