"""Windows 任务栏分组与单窗图标。"""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from subprocess import list2cmdline
import sys
from typing import NamedTuple
from uuid import UUID

from .icons import APP_DIR

APP_ID = "Clayprocess.GridStructV2"
_ENTRIES = {name.lower(): name for name in ("GridStruct-V2.exe", "GridStruct-Doc.exe")}
_APPUSER_FMTID = UUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").bytes_le
_PROPERTY_STORE_IID = UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le
_SHELL_LINK_CLSID = UUID("00021401-0000-0000-C000-000000000046").bytes_le
_SHELL_LINK_W_IID = UUID("000214F9-0000-0000-C000-000000000046").bytes_le
_PERSIST_FILE_IID = UUID("0000010B-0000-0000-C000-000000000046").bytes_le


def set_taskbar_app_id() -> None:
    """两个入口共用任务栏分组，源码运行时也能与其他 Python 应用区分。"""
    if sys.platform == "win32":
        try:
            ctypes.oledll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except OSError as error:
            print(f"[GridStruct-V2] Windows 任务栏分组设置失败：{error}", file=sys.stderr)
        if getattr(sys, "frozen", False):
            try:
                _repair_pinned_shortcuts()
            except OSError as error:
                print(f"[GridStruct-V2] Windows 固定快捷方式修复失败：{error}", file=sys.stderr)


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
    store = ctypes.c_void_p()
    ctypes.oledll.shell32.SHGetPropertyStoreForWindow(hwnd, _PROPERTY_STORE_IID, ctypes.byref(store))
    methods = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(methods[2])
    set_value = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(methods[6])
    try:
        command = [sys.executable]
        icon = os.path.join(APP_DIR, f"gridstruct-{mode}.ico") + ",0"
        if not getattr(sys, "frozen", False):
            command.append(os.path.abspath(sys.argv[0]))
        for pid, text in ((2, list2cmdline(command)), (3, icon), (4, "GridStruct-V2"), (5, APP_ID)):
            key = _APPUSER_FMTID + pid.to_bytes(4, "little")
            value = _StringVariant() if clear else _StringVariant(vt=31, text=text)  # VT_EMPTY / VT_LPWSTR
            set_value(store, key, ctypes.byref(value))
    finally:
        release(store)


def _com_call(pointer, index, restype, *arguments):
    methods = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    function = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *[kind for kind, _ in arguments])(methods[index])
    return function(pointer, *[value for _, value in arguments])


def _query_interface(pointer, iid):
    result = ctypes.c_void_p()
    hr = _com_call(pointer, 0, ctypes.c_long, (ctypes.c_void_p, iid),
                   (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(result)))
    if hr != 0:
        raise OSError(f"COM 接口查询失败：{hr:#x}")
    return result


def _open_shortcut(path):
    ole32 = ctypes.oledll.ole32
    ole32.CoCreateInstance.argtypes = (
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    ole32.CoCreateInstance.restype = ctypes.c_long
    link = ctypes.c_void_p()
    ole32.CoCreateInstance(_SHELL_LINK_CLSID, None, 1, _SHELL_LINK_W_IID, ctypes.byref(link))
    persist = None
    try:
        persist = _query_interface(link, _PERSIST_FILE_IID)
        hr = _com_call(persist, 5, ctypes.c_long, (ctypes.c_void_p, ctypes.c_wchar_p(path)),
                       (wintypes.DWORD, 0))
        if hr != 0:
            raise OSError(f"无法读取快捷方式：{hr:#x}")
        return link, persist
    except OSError:
        if persist:
            _com_call(persist, 2, wintypes.ULONG)
        _com_call(link, 2, wintypes.ULONG)
        raise


def _read_shortcut(path):
    link, persist = _open_shortcut(os.path.abspath(path))
    store = None
    try:
        target = ctypes.create_unicode_buffer(32768)
        hr = _com_call(link, 3, ctypes.c_long, (ctypes.c_wchar_p, target), (ctypes.c_int, len(target)),
                       (ctypes.c_void_p, None), (wintypes.DWORD, 0))
        if hr != 0:
            raise OSError(f"无法读取快捷方式目标：{hr:#x}")
        icon = ctypes.create_unicode_buffer(32768)
        index = ctypes.c_int()
        hr = _com_call(link, 16, ctypes.c_long, (ctypes.c_wchar_p, icon), (ctypes.c_int, len(icon)),
                       (ctypes.POINTER(ctypes.c_int), ctypes.byref(index)))
        if hr != 0:
            raise OSError(f"无法读取快捷方式图标：{hr:#x}")
        store = _query_interface(link, _PROPERTY_STORE_IID)
        value = _StringVariant()
        key = _APPUSER_FMTID + (5).to_bytes(4, "little")
        hr = _com_call(store, 5, ctypes.c_long, (ctypes.c_void_p, key),
                       (ctypes.c_void_p, ctypes.byref(value)))
        if hr != 0:
            raise OSError(f"无法读取快捷方式应用标识：{hr:#x}")
        try:
            aumid = value.text if value.vt == 31 else None
        finally:
            ctypes.windll.ole32.PropVariantClear(ctypes.byref(value))
        return aumid, target.value, icon.value, index.value
    finally:
        if store:
            _com_call(store, 2, wintypes.ULONG)
        _com_call(persist, 2, wintypes.ULONG)
        _com_call(link, 2, wintypes.ULONG)


def _write_shortcut(path, executable, icon):
    link, persist = _open_shortcut(os.path.abspath(path))

    def update(index, *arguments):
        hr = _com_call(link, index, ctypes.c_long, *arguments)
        if hr != 0:
            raise OSError(f"无法更新快捷方式：{hr:#x}")

    try:
        if executable:
            update(20, (ctypes.c_wchar_p, executable))
            update(9, (ctypes.c_wchar_p, os.path.dirname(executable)))
        if icon:
            update(17, (ctypes.c_wchar_p, icon), (ctypes.c_int, 0))
        hr = _com_call(persist, 6, ctypes.c_long,
                       (ctypes.c_void_p, ctypes.c_wchar_p(os.path.abspath(path))), (wintypes.BOOL, 1))
        if hr != 0:
            raise OSError(f"无法保存快捷方式：{hr:#x}")
    finally:
        _com_call(persist, 2, wintypes.ULONG)
        _com_call(link, 2, wintypes.ULONG)


class _RepairResult(NamedTuple):
    repaired: int
    clean: bool


def _repair_shortcut(path, executable, icon) -> _RepairResult:
    aumid, target_path, icon_path, index = _read_shortcut(path)
    if aumid != APP_ID:
        return _RepairResult(0, True)
    # 两个入口共用 AUMID，启动的进程不一定是用户固定的入口。
    directory = Path(executable).parent
    target = Path(os.path.expandvars(target_path))
    entry = _ENTRIES.get(target.name.lower())
    if not entry:
        return _RepairResult(0, target.parent == directory)
    replacement = None
    if not target.exists():
        replacement = str(directory / entry)
        if not os.path.isfile(replacement):
            return _RepairResult(0, False)

    # 另一份安装仍有效时只修图标，等旧目录移除后再迁移目标。
    local_target = replacement is not None or target.parent == directory
    # 空图标由 Shell 从目标提取；自定义资源可能使用非零索引。
    source = Path(os.path.expandvars(icon_path))
    builtin_icon = source.name.lower() in ("gridstruct-light.ico", "gridstruct-dark.ico")
    repair_icon = bool(icon_path) and not source.is_file()
    if source == Path(icon) and local_target:
        repair_icon = index != 0
    elif replacement and builtin_icon:
        old_assets = target.parent / os.path.relpath(Path(icon).parent, directory)
        repair_icon = repair_icon or source.parent == old_assets
    local_icon = repair_icon or not builtin_icon or source.parent == Path(icon).parent
    clean = local_target and local_icon
    if not replacement and not repair_icon:
        return _RepairResult(0, clean)
    _write_shortcut(path, replacement, icon if repair_icon else None)
    return _RepairResult(1, clean)


def _repair_shortcuts(root, executable, icon) -> _RepairResult:
    if not os.path.isdir(root):
        return _RepairResult(0, False)
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoInitialize.restype = ctypes.c_long
    if ole32.CoInitialize(None) not in (0, 1):
        return _RepairResult(0, False)
    repaired = 0
    clean = True

    def incomplete(_error):
        nonlocal clean
        clean = False

    try:
        for folder, _, files in os.walk(root, onerror=incomplete):
            for name in files:
                if not name.lower().endswith(".lnk"):
                    continue
                try:
                    result = _repair_shortcut(os.path.join(folder, name), executable, icon)
                except OSError:
                    # Shell 可能暂时占用文件，继续修其余条目，下次启动再试。
                    clean = False
                    continue
                repaired += result.repaired
                clean = clean and result.clean
    finally:
        ole32.CoUninitialize()
    return _RepairResult(repaired, clean)


def _repair_pinned_shortcuts():
    # 任务栏按 AUMID 复用 ImplicitAppShortcuts；旧副本路径失效时按钮会退化成白纸。
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return 0
    executable = Path(sys.executable).resolve()
    # 两个入口共享便携目录，但不同 Windows 用户的固定项互不相干。
    marker = executable.parent / "user-data" / "taskbar-shortcuts"
    key = f"{os.path.normcase(executable.parent)}\n{os.path.normcase(appdata)}\n".encode()
    try:
        if marker.read_bytes() == key:
            return 0
        # 迁移中断再搬回原目录时，也不能继续使用旧标记。
        marker.unlink()
    except OSError:
        # 首次运行或标记不可读都要继续修复。
        pass

    icon = os.path.join(APP_DIR, f"gridstruct-{taskbar_mode('light')}.ico")
    if not os.path.isfile(executable) or not os.path.isfile(icon):
        return 0
    pinned = os.path.join(appdata, "Microsoft", "Internet Explorer", "Quick Launch", "User Pinned")
    result = _repair_shortcuts(pinned, executable, icon)
    if result.clean:
        marker.parent.mkdir(exist_ok=True)
        marker.write_bytes(key)
    return result.repaired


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
