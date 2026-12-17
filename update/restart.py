"""独立更新进程。便携版由 tools/build_portable.py 构建，源码用 python -m update.restart。
主程序无法启动时可独立运行 GridStruct-Updater.exe --recover <便携目录> 离线恢复。
"""

import argparse
import os
from pathlib import Path
import sys
import time

from update import LAYERS, StagedUpdate, apply_staged_update, recover_update
from update.apply import launch_helper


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
    if len(sys.argv) == 4 and sys.argv[1] == "--recover-after":
        wait_for_exit(int(sys.argv[2]))
        recover_update(sys.argv[3])
        sys.exit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--recover":
        root = Path(sys.argv[2]).absolute()
        helper = Path(sys.executable)
        if getattr(sys, "frozen", False) and helper.parent.samefile(root):
            # 回滚也可能需要替换本工具。等原 onefile 引导进程释放 EXE 后再恢复。
            launch_helper(helper, ["--recover-after", str(os.getppid()), root])
        else:
            recover_update(root)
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
