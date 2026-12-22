# Windows 全局快捷键：ctypes 直调 user32.RegisterHotKey，无第三方依赖。
# 实现方式：RegisterHotKey(hwnd=NULL) + QAbstractNativeEventFilter。
# hwnd 为 NULL 时 WM_HOTKEY 投递到调用线程（即 GUI 线程）的消息队列，
# Qt 的 Windows 事件分发器会把线程消息送进 nativeEventFilter。
# 只支持 Windows；其他平台 register() 直接返回 None。

import sys
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QObject, QAbstractNativeEventFilter, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication
from ui import show_message

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.RegisterHotKey.argtypes = (
        wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint
    )
    _user32.RegisterHotKey.restype = wintypes.BOOL
    _user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    _user32.UnregisterHotKey.restype = wintypes.BOOL
else:
    _user32 = None

# 修饰键（与 WinAPI MOD_* 一致）
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312

# 默认快捷键，存于设置 hotkey/<名称>，格式为 QKeySequence 的 PortableText。
# 默认为空的是可选快捷键：不设就不注册，只走托盘。
HOTKEY_DEFAULTS = {"screenshot": "Alt+1", "document": "", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4",
                   "toggle_pins": ""}

_QT_MODIFIERS = (
    (Qt.ControlModifier, MOD_CONTROL),
    (Qt.AltModifier, MOD_ALT),
    (Qt.ShiftModifier, MOD_SHIFT),
    (Qt.MetaModifier, MOD_WIN),
)


def hotkey_text(key: int, modifiers: int) -> str:
    """录制只保留注册支持的修饰键，避免把小键盘数字显示成独立的快捷键。"""
    held = sum(flag.value for flag, _ in _QT_MODIFIERS if modifiers & flag.value)
    return QKeySequence(key | held).toString(QKeySequence.PortableText)


def parse_hotkey(text: str) -> tuple[int, int]:
    """把 'Ctrl+Alt+S' 这类组合转成 (MOD_*, 虚拟键码)；不能做全局快捷键时抛 ValueError 说明原因。"""
    sequence = QKeySequence(text, QKeySequence.PortableText)
    if sequence.isEmpty():
        raise ValueError("请按下要设置的快捷键")
    if sequence.count() > 1:
        raise ValueError("快捷键只能设置一组按键")
    combination = sequence[0]
    key, held = combination.key(), combination.keyboardModifiers()
    modifiers = sum(mod for qt_mod, mod in _QT_MODIFIERS if held & qt_mod)
    if Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
        vk = int(key)
        # 同 PixPin：字母和数字单按或只加 Shift 会吞掉正常打字，必须带 Ctrl、Alt 或 Win。
        if not modifiers & (MOD_CONTROL | MOD_ALT | MOD_WIN):
            raise ValueError("字母和数字键需搭配 Ctrl、Alt 或 Win 使用")
    elif Qt.Key_F1 <= key <= Qt.Key_F24:
        vk = 0x70 + int(key) - int(Qt.Key_F1)
    elif key == Qt.Key_Print:
        vk = 0x2C
    else:
        raise ValueError("仅支持字母、数字、F1–F24 或 PrintScreen 键")
    return modifiers, vk


class _HotkeyNativeFilter(QAbstractNativeEventFilter):
    """把 WM_HOTKEY 转交给 GlobalHotkey。"""

    def __init__(self, manager: "GlobalHotkey"):
        super().__init__()
        self._manager = manager

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG") and _user32 is not None:
            # PySide6 传入 VoidPtr，ctypes 需要先取得整数地址。
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
            if msg.message == WM_HOTKEY:
                self._manager._on_hotkey(int(msg.wParam))
                return True, 0
        return False, 0


class GlobalHotkey(QObject):
    """全局快捷键管理器（单例使用）：每个组合单独注册，返回 id 供替换和释放。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._callbacks: dict[int, object] = {}
        self._filter = _HotkeyNativeFilter(self)
        self._filter_installed = False
        self._next_id = 1

    def register(self, text: str, callback, *, warn: bool = True, no_repeat: bool = False) -> int | None:
        """注册组合键，成功返回 id；被占用时按 warn 决定是否弹窗说明。"""
        modifiers, vk = parse_hotkey(text)
        hid = self._register(modifiers | MOD_NOREPEAT if no_repeat else modifiers, vk, callback)
        # 老系统不认识 MOD_NOREPEAT 时才退回普通注册，真正的快捷键冲突仍需提示。
        if hid is None and no_repeat and sys.platform == "win32" and ctypes.get_last_error() in (50, 87):
            hid = self._register(modifiers, vk, callback)
        if hid is None:
            print(f"[快捷键] 注册失败：{text}")
            if warn and _user32 is not None:
                show_message(None, "快捷键冲突",
                             f"快捷键 {text} 无法启用，可能已被其他程序占用。\n\n"
                             "请前往「设置 → 快捷键」更换快捷键。当前仍可从托盘菜单使用该功能。")
        else:
            print(f"[快捷键] 已注册：{text}（id={hid}）")
        return hid

    def register_escape(self, callback) -> int | None:
        """仅供长截图和录制会话临时注册；常驻用户快捷键仍不接受 Escape。"""
        # 按住 Esc 只触发一次，收起菜单后不会因键盘自动重复而马上退出会话。
        return self._register(MOD_NOREPEAT, 0x1B, callback)

    def _register(self, modifiers, vk, callback):
        if _user32 is None:
            return None
        if not self._filter_installed:
            QApplication.instance().installNativeEventFilter(self._filter)
            self._filter_installed = True
        hid = self._next_id
        self._next_id += 1
        if not _user32.RegisterHotKey(None, hid, modifiers, vk):
            return None
        self._callbacks[hid] = callback
        return hid

    def set_callback(self, hid, callback):
        self._callbacks[hid] = callback

    def release(self, hid: int) -> None:
        _user32.UnregisterHotKey(None, hid)
        del self._callbacks[hid]

    def unregister(self) -> None:
        """注销本管理器注册的全部快捷键。"""
        if _user32 is None:
            return
        for hid in list(self._callbacks):
            self.release(hid)
        if self._filter_installed:
            QApplication.instance().removeNativeEventFilter(self._filter)
            self._filter_installed = False
        print("[快捷键] 已注销全部快捷键")

    def _on_hotkey(self, hid: int) -> None:
        cb = self._callbacks.get(hid)
        if cb is not None:
            cb()
