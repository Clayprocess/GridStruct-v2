"""Windows 实窗探针在独立进程运行，避免继承 pytest 的 offscreen QApplication。"""

import ctypes as C
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows QPA 和真实 HWND")
def test_windows_native_event():
    script = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM="windows", PYTHONPATH=str(script.parents[1]))
    subprocess.run([sys.executable, str(script)], env=env, timeout=30, check=True)


def check_windows_native_event():
    from ctypes import wintypes as W

    from PySide6.QtCore import Qt, qVersion
    from PySide6.QtWidgets import QApplication, QWidget

    from dpi import initialize_dpi_awareness
    from pin.desktop import Win32Desktop

    initialize_dpi_awareness()
    app = QApplication([])
    assert app.platformName() == "windows"
    print("Qt", qVersion())
    port = Win32Desktop()
    received = []

    class Probe(QWidget):
        def nativeEvent(self, kind, message):
            event = port.decode(kind, message)
            if event and event.kind == "dpi_scaled_size":
                received.append((event.dpi, event.size))
                return event.write_size((519, 319))
            return super().nativeEvent(kind, message)

    win = Probe(None, Qt.FramelessWindowHint)
    win.setAttribute(Qt.WA_ShowWithoutActivating)
    win.show()
    app.processEvents()
    received.clear()
    send = C.WinDLL("user32", use_last_error=True).SendMessageW
    send.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    send.restype = C.c_ssize_t
    size = W.SIZE(401, 203)
    result = send(int(win.winId()), 0x02E4, 144, C.addressof(size))
    assert received == [(144, (401, 203))]
    assert result == 1 and (size.cx, size.cy) == (519, 319)
    win.close()


if __name__ == "__main__":
    check_windows_native_event()
