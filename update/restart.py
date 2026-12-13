"""独立更新进程。源码用 python -m update.restart，Windows 便携版可单独构建：

python -m PyInstaller --onefile --paths . --name GridStruct-Updater update/restart.py
由调用方从安装目录外启动该工具，避免占用正在替换的 EXE 和 Python DLL。
主程序无法启动时可独立运行 GridStruct-Updater.exe --recover <便携目录> 离线恢复。
"""

import argparse
import os
from pathlib import Path
import sys
import time

from update import LAYERS, StagedUpdate, apply_staged_update, recover_update


def wait_for_exit(pid):
    if os.name == "nt":
        import _winapi

        try:
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        except OSError as error:
            if error.winerror == 87:  # 辅助进程启动前，主程序已退出。
                return
            raise
        try:
            _winapi.WaitForSingleObject(handle, _winapi.INFINITE)
        finally:
            _winapi.CloseHandle(handle)
    else:
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--recover":
        recover_update(sys.argv[2])
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parent", type=int)
    parser.add_argument("root", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("url")
    parser.add_argument("digest")
    parser.add_argument("baseline")
    parser.add_argument("current_version")
    parser.add_argument("layers", nargs="+", choices=LAYERS)
    args = parser.parse_args()
    stage = StagedUpdate(args.root, args.directory, args.url, args.digest, tuple(args.layers),
                         args.baseline, args.current_version)
    wait_for_exit(args.parent)
    apply_staged_update(stage, restart=True)
