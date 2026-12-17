"""Windows 任务栏分组与单窗图标。"""

import ctypes
from ctypes import wintypes
import os
from subprocess import list2cmdline
import sys
from uuid import UUID

from .icons import APP_DIR

APP_ID = "Clayprocess.GridStructV2"


def set_taskbar_app_id() -> None:
    """两个入口共用任务栏分组，源码运行时也能与其他 Python 应用区分。"""
    if sys.platform == "win32":
        try:
            ctypes.oledll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except OSError as error:
            print(f"[GridStruct-V2] Windows 任务栏分组设置失败：{error}", file=sys.stderr)


def taskbar_mode(fallback: str) -> str:
    """Windows 允许任务栏和应用分别选择明暗。"""
    if sys.platform != "win32":
        return fallback
    import winreg
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, kind = winreg.QueryValueEx(key, "SystemUsesLightTheme")
    except OSError:
        return fallback
    return {0: "dark", 1: "light"}.get(value, fallback) if kind == winreg.REG_DWORD else fallback


class _StringVariant(ctypes.Structure):
    # PROPVARIANT 的联合体在 64 位下占两个指针，字符串用第一个。
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                ("text", ctypes.c_wchar_p), ("padding", ctypes.c_void_p)]


def _group_properties(hwnd, mode, clear):
    # 缩略图取 HWND 图标，分组按钮另读窗口属性。先写重启信息，最后写 AppUserModelID。
    iid = UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le  # IPropertyStore
    fmtid = UUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").bytes_le
    store = ctypes.c_void_p()
    ctypes.oledll.shell32.SHGetPropertyStoreForWindow(hwnd, iid, ctypes.byref(store))
    methods = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(methods[2])
    set_value = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(methods[6])
    try:
        command = [sys.executable]
        icon = os.path.join(APP_DIR, f"gridstruct-{mode}.ico") + ",0"
        if not getattr(sys, "frozen", False):
            command.append(os.path.abspath(sys.argv[0]))
        for pid, text in ((2, list2cmdline(command)), (3, icon), (4, "GridStruct-V2"), (5, APP_ID)):
            key = fmtid + pid.to_bytes(4, "little")
            value = _StringVariant() if clear else _StringVariant(vt=31, text=text)  # VT_EMPTY / VT_LPWSTR
            set_value(store, key, ctypes.byref(value))
    finally:
        release(store)


def _ensure_icons(hwnd):
    # Qt 通常已经发送 WM_SETICON。若原生窗口重建后丢失，按当前 DPI 从 EXE 取共享句柄。
    user = ctypes.windll.user32
    send = user.SendMessageW
    send.restype = ctypes.c_ssize_t
    load = user.LoadImageW
    load.restype = wintypes.HICON
    module = ctypes.windll.kernel32.GetModuleHandleW
    module.restype = wintypes.HMODULE
    dpi = user.GetDpiForWindow(hwnd)
    for kind, metric in ((0, 49), (1, 11)):  # ICON_SMALL / ICON_BIG，SM_CXSMICON / SM_CXICON
        if not send(hwnd, 0x007F, kind, 0):  # WM_GETICON
            size = user.GetSystemMetricsForDpi(metric, dpi)
            icon = load(wintypes.HMODULE(module(None)), 1, 1, size, size, 0x8000)  # IMAGE_ICON, LR_SHARED
            if icon:
                send(hwnd, 0x0080, kind, wintypes.LPARAM(icon))


def sync_taskbar(win_id, *, mode=None, clear=False):
    hwnd = wintypes.HWND(win_id)
    try:
        if not clear and getattr(sys, "frozen", False):
            _ensure_icons(hwnd)
        _group_properties(hwnd, mode, clear)
    except OSError as error:
        print(f"[GridStruct-V2] Windows 任务栏图标设置失败：{error}", file=sys.stderr)
