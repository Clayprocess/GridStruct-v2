# GridStruct-V2 应用入口（P0-A）。
# 用法：python main.py
#
# 启动流程：单实例检查 -> 跟随系统主题 -> 托盘 -> 全局热键 -> 事件循环。
# 常驻托盘，无主窗口；退出走托盘菜单「退出」。

from __future__ import annotations

import logging
import sys

_SYS_MODULES = sys.modules


# 必须先于 Qt 和其他可能创建 HWND 的模块初始化进程 DPI 模式。
if __name__ == "__main__":
    if sys.argv[1:] == ["--smoke-check-imports"]:
        from import_smoke import check_imports
        sys.exit(check_imports())

    if sys.argv[1:] == ["--translation-host"]:
        from translation import run_host
        sys.exit(run_host())

    # 便携包中的取词子进程必须在初始化 Qt 和申请托盘单例之前分流。
    from multiprocessing import freeze_support
    freeze_support()

    from dpi import initialize_dpi_awareness
    initialize_dpi_awareness()

# 从源码以 spawn 启动取词时，子进程会重载本文件，无需创建一份 Qt 运行时。
if __name__ != "__mp_main__":
    from PySide6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QPushButton, QToolButton, QLineEdit, QComboBox, QCheckBox,
        QSlider, QTabWidget, QListWidget, QGroupBox, QLabel, QSystemTrayIcon,
    )
    from PySide6.QtCore import Qt, QSharedMemory, QTimer

    from styles import apply_theme
    from styles import tokens as T
    from ui import install_theme_updates, set_taskbar_app_id, tinted_icon, show_desktop_check, show_message
    from ui.motion import enable_menu_effects
    from tray import create_tray, GlobalHotkey, parse_hotkey
    from settings import (
        stored_hotkeys, VERSION, get_settings, data_directory,
        install_crash_logger, translation_warmup_enabled,
    )

APP_NAME = "GridStruct-V2"
# 显示名称变化时仍与旧包共享单实例锁，避免争抢全局热键。
_SINGLE_INSTANCE_KEY = "PixShot_SingleInstance_v1"


def __getattr__(name: str):
    if name == "ScreenshotFlow":
        from capture import ScreenshotFlow
        globals()[name] = ScreenshotFlow
        return ScreenshotFlow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _selection_options(settings):
    # INI 的非空字符串可能被 Qt 转为真，涉及自动取词的开关只接受明确的 true；不触发 SettingsDialog/QML 导入。
    return tuple(str(settings.value(key, False)).lower() == "true"
                 for key in ("selection/auto", "selection/clipboard"))


def _settings_dialog_class():
    dialog_mod = _SYS_MODULES.get("settings.dialog")
    return dialog_mod.SettingsDialog if dialog_mod is not None else None


def show_pin_from_clipboard():
    from pin import show_pin_from_clipboard as _show_pin_from_clipboard
    return _show_pin_from_clipboard()


def restore_pins():
    # 无历史贴图会话时不导入 pin/annotate/ocr，避免托盘冷启动常驻无用模块。
    if not (data_directory(create=False) / "pins" / "session.json").exists():
        return True
    from pin import restore_pins as _restore_pins
    return _restore_pins()


def save_pins():
    if "pin" not in _SYS_MODULES:
        return True
    from pin import save_pins as _save_pins
    return _save_pins()


def _shutdown_pins():
    if "pin" not in _SYS_MODULES:
        return True
    from pin import shutdown_pins
    return shutdown_pins()


def _disable_click_through():
    if "pin" not in _SYS_MODULES:
        return
    from pin import disable_click_through
    disable_click_through()


class _LazyScreenshotFlow:
    """首次截图或长截图时再加载 capture.flow/annotate/ocr，保持托盘冷启轻量。"""

    def __init__(self, app, theme_mode, hotkeys, on_before_capture):
        self._app = app
        self._mode = theme_mode
        self._hotkeys = hotkeys
        self._on_before = on_before_capture
        self._flow = None

    @property
    def idle(self):
        return self._flow is None or self._flow.idle

    def _ensure(self):
        if self._flow is None:
            cls = globals().get("ScreenshotFlow") or __getattr__("ScreenshotFlow")
            self._flow = cls(self._app, theme_mode=self._mode, hotkeys=self._hotkeys)
            self._flow.beforeCapture.connect(self._on_before)
        return self._flow

    def start(self):
        return self._ensure().start()

    def start_longshot(self):
        return self._ensure().start_longshot()

    def cancel(self):
        if self._flow is not None:
            self._flow.cancel()


class _LazyRecordFlow:
    """首次录屏时再加载 record.flow，同时保持 app.record_flow 入口可用。"""

    def __init__(self, app, hotkeys, on_before_capture):
        self._app = app
        self._hotkeys = hotkeys
        self._on_before = on_before_capture
        self._flow = None

    @property
    def idle(self):
        return self._flow is None or self._flow.idle

    def _ensure(self):
        if self._flow is None:
            from record import RecordFlow
            self._flow = RecordFlow(self._app, self._hotkeys)
            self._flow.beforeCapture.connect(self._on_before)
        return self._flow

    def start(self):
        return self._ensure().start()

    def start_region(self, region, pixels=None):
        return self._ensure().start_region(region, pixels)

    def cancel(self):
        if self._flow is not None:
            self._flow.cancel()


def _ensure_single_instance(key: str = _SINGLE_INSTANCE_KEY) -> QSharedMemory | None:
    """持锁对象必须存活到托盘退出；只有锁被占用才返回 None。"""
    mem = QSharedMemory(key)
    if mem.create(1):
        return mem
    if mem.error() == QSharedMemory.SharedMemoryError.AlreadyExists:
        return None
    raise OSError(mem.errorString())


def _bind_hotkeys(hotkey, callbacks, config, tray_icon):
    bound = {}  # 名称 -> (注册 id 或 None, 组合键文本)
    unavailable = {}

    def register(name, text, warn):
        return hotkey.register(text, callbacks[name], warn=warn, no_repeat=True)

    def set_binding(name, hid, text):
        bound[name] = (hid, text)
        if text and hid is None:
            unavailable[name] = text
        else:
            unavailable.pop(name, None)
        tray_icon.set_hotkey(name, text if hid is not None else "")

    for name, text in stored_hotkeys(config).items():
        set_binding(name, register(name, text, True) if text else None, text)

    def replace(targets, *, rollback=False):
        # 恢复默认时 Alt+2 可能正分配给截图。直接转交本进程持有的键，避免与自己冲突。
        owned = {parse_hotkey(text): hid for hid, text in bound.values() if hid is not None}
        updated = bound.copy()
        added = []
        failed = []
        for name, (enabled, text) in targets.items():
            if not enabled:
                updated[name] = (None, text)
                continue
            hid = owned.get(parse_hotkey(text))
            if hid is None:
                hid = register(name, text, False)
                if hid is None:
                    if rollback:
                        failed.append(name)
                        continue
                    for done in added:
                        hotkey.release(done)
                    return f"快捷键 {text} 无法启用，可能已被其他程序占用，请更换快捷键。"
                added.append(hid)
            updated[name] = (hid, text)

        # 回滚时尽量保留仍能使用的组合，但已转还给原入口的键不能再分给失败项。
        for name in failed:
            current = bound[name][0]
            if current is None or any(hid == current for other, (hid, _) in updated.items() if other != name):
                updated[name] = (None, targets[name][1])
        for hid in set(owned.values()) - {hid for hid, _ in updated.values()}:
            hotkey.release(hid)
        for name, (hid, text) in updated.items():
            if (hid, text) != bound[name]:
                if hid is not None and hid not in added:
                    hotkey.set_callback(hid, callbacks[name])
                set_binding(name, hid, text)
        if failed:
            return "、".join(targets[name][1] for name in failed) + " 未能重新启用。"

    def snapshot():
        previous = {name: (hid is not None, text) for name, (hid, text) in bound.items()}
        return lambda: replace(previous, rollback=True)

    def _apply_hotkeys(texts):
        # 启动时冲突的可选键不能阻止保存其他设置。
        return replace({name: (bool(text), text) for name, text in texts.items()
                        if text != bound[name][1] or (name == "screenshot" and bound[name][0] is None)})

    _apply_hotkeys.unavailable = unavailable
    _apply_hotkeys.snapshot = snapshot
    hid, text = bound["screenshot"]
    return _apply_hotkeys, text if hid is not None else ""


def _schedule_translation_warmup(config):
    def start():
        from ocr import OCREngine
        from ui import TranslationTask, translation_installed

        if (translation_warmup_enabled(config)
                and not OCREngine.busy() and translation_installed()[0]):
            TranslationTask.session().warmup(OCREngine.busy)

    if translation_warmup_enabled(config):
        QTimer.singleShot(8000, start)


def main() -> int:
    install_crash_logger(VERSION)
    desktop_check = "--desktop-check" in sys.argv
    set_taskbar_app_id()
    app = QApplication(sys.argv)
    app.setProperty("desktop_check", desktop_check)
    app.setApplicationName(APP_NAME)

    try:
        mem = _ensure_single_instance()
    except OSError:
        logging.exception("无法检查应用是否已启动")
        show_message(None, "程序启动失败", "无法确认程序是否已在运行，请稍后重试或重启电脑。")
        return 1
    if mem is None:
        print("[GridStruct-V2] 已有实例在运行，退出。")
        return 0

    install_theme_updates(app)
    app.setQuitOnLastWindowClosed(False)  # 常驻托盘：无窗口时不退出
    from capture import ScreenManager
    ScreenManager.instance()
    try:
        config = get_settings()
    except OSError:
        logging.exception("无法读取配置文件")
        show_message(None, "无法读取配置文件", "请检查配置文件是否损坏，并将程序放在可写入的文件夹（如桌面）后重试。")
        return 1
    mode = apply_theme(app, config.value("theme", "system"))
    enable_menu_effects(app)
    print(f"[GridStruct-V2] 启动，主题：{mode}")

    hotkey = GlobalHotkey(app)

    def _editing_hotkey():
        cls = _settings_dialog_class()
        active = app.activeWindow()
        return cls is not None and isinstance(active, cls) and active.recording_hotkey()

    def _selection_available():
        cls = _settings_dialog_class()
        modal = app.activeModalWidget()
        return (flow.idle and recording.idle and not _editing_hotkey()
                and (modal is None or (cls is not None and isinstance(modal, cls))))

    from selection import SelectionController
    selection = SelectionController(app, _selection_available)
    flow = _LazyScreenshotFlow(app, mode, hotkey, selection.dismiss)
    recording = _LazyRecordFlow(app, hotkey, selection.dismiss)
    app.record_flow = recording
    app.apply_selection = selection.configure
    if sys.platform == "win32":
        auto, fallback = _selection_options(config)
        problem = selection.configure(auto, fallback)
        if problem:
            selection.configure(False, fallback)
            config.setValue("selection/auto", False)
            config.sync()
            show_message(None, "无法开启划词翻译图标", problem)
        QTimer.singleShot(0, selection.prepare)

    def _select_text(*, hotkey=False):
        if _selection_available():
            selection.trigger(hotkey=hotkey)

    def _open_pin():
        show_pin_from_clipboard()

    def _open_document():
        # 表格模块带 numpy/onnxruntime，首次用到再加载，不拖慢托盘启动。
        from table import open_document
        open_document()

    def _open_settings(*, about=False):
        from settings import SettingsDialog
        SettingsDialog.open_from_tray(_apply_hotkeys, about=about)

    def _check_updates():
        from settings import check_updates
        check_updates()

    def _exit():
        # 贴图标注、长截图结果标注不盖住任务栏，托盘可点：先按 Esc 的规则确认未保存的标注。
        if "annotate" in _SYS_MODULES:
            from annotate import confirm_discard_all
            if not confirm_discard_all():
                return
        if _shutdown_pins():
            flow.cancel()
            app.quit()

    callbacks = {
        "screenshot": lambda: recording.idle and flow.start(),
        "record": lambda: flow.idle and recording.start(),
        "pin": _open_pin,
        "longshot": lambda: recording.idle and flow.start_longshot(),
        "document": _open_document,
        "selection": _select_text,
        "settings": _open_settings,
        "update": _check_updates,
        "about": lambda: _open_settings(about=True),
        "exit": _exit,
        "restore_pin_input": _disable_click_through,
    }

    tray_icon = create_tray(app, callbacks)
    tray_icon.hotkeyChanged.connect(selection.update_hotkey)
    if app.property("desktop_check"):
        app._desktop_check_window = show_desktop_check(callbacks, tray_icon.hotkeyChanged)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("[GridStruct-V2] 警告：系统托盘不可用")
    tray_icon.show()
    print("[GridStruct-V2] 托盘已创建")

    # 托盘菜单和桌面检查沿用零剪贴板入口，只有已注册的划词热键能申请兼容复制。
    def guarded(callback):
        def invoke():
            if not _editing_hotkey():
                callback()
        return invoke

    bindings = {name: guarded(callback) for name, callback in callbacks.items()}
    bindings["selection"] = lambda: _select_text(hotkey=True)
    _apply_hotkeys, screenshot_key = _bind_hotkeys(hotkey, bindings, config, tray_icon)

    # 翻译预览也能打开完整设置页，保存时仍需同步托盘热键。
    app.apply_hotkeys = _apply_hotkeys

    # 没有主窗口，第一次启动时用托盘气泡告诉用户程序在哪、怎么开始；只提示一次。
    if not config.value("hint/tray_intro_shown", False, type=bool):
        start = f"按 {screenshot_key} 截图" if screenshot_key else "单击托盘图标截图"
        tray_icon.showMessage("GridStruct-V2 已在右下角托盘运行", f"{start}，右键点击托盘图标可打开识别文档、设置等功能。",
                              app.windowIcon(), 8000)
        config.setValue("hint/tray_intro_shown", True)

    QTimer.singleShot(0, restore_pins)
    _schedule_translation_warmup(config)
    app.aboutToQuit.connect(save_pins)
    app.aboutToQuit.connect(flow.cancel)
    app.aboutToQuit.connect(recording.cancel)

    ret = app.exec()
    hotkey.unregister()
    return ret


# ---------------------------------------------------------------------------
# 以下仅供 tools/render_check.py 离屏渲染自查主题用，不是应用逻辑。
# main() 已改为真正的应用入口，`python main.py` 不再弹演示窗口。
# ---------------------------------------------------------------------------

def themed_icon(name, mode):
    t = T.THEMES[mode]
    return tinted_icon(name, t["foreground"], 16)


def build_demo(mode: str) -> QMainWindow:
    w = QMainWindow()
    w.setWindowTitle(f"GridStruct-V2 主题演示（{mode}）")
    w.resize(560, 640)
    central = QWidget()
    w.setCentralWidget(central)
    layout = QVBoxLayout(central)
    layout.setSpacing(12)
    layout.setContentsMargins(20, 20, 20, 20)

    # 按钮区
    layout.addWidget(QLabel("按钮"))
    row = QHBoxLayout()
    for cls, text in [("primary", "Primary"), ("secondary", "Secondary"),
                      ("outline", "Outline"), ("ghost", "Ghost"),
                      ("destructive", "删除")]:
        b = QPushButton(text)
        b.setProperty("class", cls)
        row.addWidget(b)
    layout.addLayout(row)

    # 工具条按钮
    layout.addWidget(QLabel("工具条"))
    trow = QHBoxLayout()
    for icon_name, tip in [("square", "矩形"), ("circle", "椭圆"),
                           ("arrow-up-right", "箭头"), ("pencil", "画笔"),
                           ("type", "文字"), ("eraser", "擦除")]:
        tb = QToolButton()
        tb.setIcon(themed_icon(icon_name, mode))
        tb.setToolTip(tip)
        tb.setCheckable(True)
        trow.addWidget(tb)
    trow.addStretch()
    layout.addLayout(trow)

    # 输入区
    layout.addWidget(QLabel("输入"))
    irow = QHBoxLayout()
    irow.addWidget(QLineEdit("截图保存路径"))
    cb = QComboBox()
    cb.addItems(["PNG", "JPG", "BMP", "PDF"])
    irow.addWidget(cb)
    layout.addLayout(irow)

    # 选项
    orow = QHBoxLayout()
    orow.addWidget(QCheckBox("开机启动"))
    c2 = QCheckBox("深色跟随系统")
    c2.setChecked(True)
    orow.addWidget(c2)
    s = QSlider(Qt.Horizontal)
    s.setValue(70)
    orow.addWidget(s)
    layout.addLayout(orow)

    # Tab + 列表
    tabs = QTabWidget()
    tabs.addTab(QLabel("  通用设置页内容"), "通用")
    tabs.addTab(QLabel("  截图设置页内容"), "截图")
    tabs.addTab(QLabel("  关于页内容"), "关于")
    layout.addWidget(tabs)

    gb = QGroupBox("分组示例")
    gl = QVBoxLayout(gb)
    lw = QListWidget()
    lw.addItems(["截图 2026-10-10.png", "贴图分组 A", "文字识别历史"])
    gl.addWidget(lw)
    layout.addWidget(gb)

    layout.addStretch()
    return w


if __name__ == "__main__":
    sys.exit(main())
