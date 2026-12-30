"""在 Windows 普通用户的独立配置文件中实测安装、原地覆盖与卸载。"""

import argparse
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

if sys.platform == "win32":
    import winreg

SILENT = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL_KEY = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
                 r"\{98DAB725-0C40-4465-BCD6-16E7E7FBBFCD}_is1")


def registered():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY):
            return True
    except FileNotFoundError:
        return False


def autostart(run):
    try:
        return winreg.QueryValueEx(run, "PixShot")
    except FileNotFoundError:
        return None


def set_autostart(run, entry):
    if entry is not None:
        value, kind = entry
        winreg.SetValueEx(run, "PixShot", 0, kind, value)
    elif autostart(run) is not None:
        winreg.DeleteValue(run, "PixShot")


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
        access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access) as run:
            original = autostart(run)
            try:
                set_autostart(run, None)
                roundtrip(setup, root, links, run)
            finally:
                set_autostart(run, original)
    finally:
        shutil.rmtree(root)


def roundtrip(setup, root, links, run):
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

    def uninstall():
        subprocess.run([uninstaller, *SILENT], check=True, timeout=180)
        # Inno 从临时副本删除原卸载器，启动进程退出时文件可能仍在。
        deadline = time.monotonic() + 30
        while uninstaller.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not registered() and not (root / "_internal").exists()
        for path in files:
            assert not path.exists(), path

    try:
        install()
        assert autostart(run) is None, "首次安装不应开启自启动"
        subprocess.run([app, "--smoke-check-imports"], cwd=root, check=True, timeout=60,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        assert not (root / "user-data").exists()
        print("PASS 非管理员首次安装与冻结导入，未开启自启动", flush=True)

        for path, data in sentinels.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # 让第二次安装必须补回程序文件，避免空操作也通过。
        doc.unlink()
        old = (r'"C:\Old Folder\GRIDSTRUCT-V2.EXE"', winreg.REG_SZ)
        set_autostart(run, old)
        install()
        assert autostart(run) == (f'"{app}"', winreg.REG_SZ)
        for path, data in sentinels.items():
            assert path.read_bytes() == data, path
        print("PASS 原地覆盖修复程序文件、迁移已开启的自启动，保留设置与词表", flush=True)
        uninstall()
        assert autostart(run) is None, "卸载后不应残留本目录的自启动"
        for path, data in sentinels.items():
            assert path.read_bytes() == data, path

        # 命令参数中出现同名文件不代表由它启动；卸载时也不能删除已改指其他目录的项。
        other = (rf'C:\Python\pythonw.exe -X utf8 "{app}"', winreg.REG_SZ)
        set_autostart(run, other)
        install()
        assert autostart(run) == other
        set_autostart(run, old)
    finally:
        if uninstaller.exists():
            uninstall()
    assert autostart(run) == old, "卸载不应改动其他目录的自启动"
    for path, data in sentinels.items():
        assert path.read_bytes() == data, path
    print("PASS 安装不改 pythonw，卸载只清理本目录自启动，移除程序、快捷方式和卸载项，保留设置与词表")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("setup", type=Path)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("需要 Windows 普通用户环境。")
    check(args.setup.resolve())
