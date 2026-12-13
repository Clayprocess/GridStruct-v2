# GridStruct-V2 应用入口（P0-A）。
# 用法：python main.py
#
# 启动流程：单实例检查 -> 跟随系统主题 -> 托盘 -> 全局热键 -> 事件循环。
# 常驻托盘，无主窗口；退出走托盘菜单「退出」。

from __future__ import annotations

import logging
import sys


# 必须先于 Qt 和其他可能创建 HWND 的模块初始化进程 DPI 模式。
if __name__ == "__main__":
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
    from ui import app_icon, install_theme_updates, set_taskbar_app_id, tinted_icon, show_desktop_check, show_message
    from ui.motion import enable_menu_effects
    from tray import create_tray, GlobalHotkey
    from annotate import confirm_discard_all
    from capture import ScreenshotFlow, ScreenManager

    from pin import show_pin_from_clipboard, restore_pins, save_pins, shutdown_pins, disable_click_through
    from selection import SelectionController
    from settings import stored_hotkeys, SettingsDialog, VERSION, get_settings, check_updates, translation_warmup_enabled

APP_NAME = "GridStruct-V2"
# 显示名称变化时仍与旧包共享单实例锁，避免争抢全局热键。
_SINGLE_INSTANCE_KEY = "PixShot_SingleInstance_v1"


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
        return hotkey.register(text, callbacks[name], warn=warn, no_repeat=name == "selection")

    def set_binding(name, hid, text):
        bound[name] = (hid, text)
        if text and hid is None:
            unavailable[name] = text
        else:
            unavailable.pop(name, None)
        tray_icon.set_hotkey(name, text if hid is not None else "")

    for name, text in stored_hotkeys(config).items():
        set_binding(name, register(name, text, True) if text else None, text)

    def replace_binding(name, hid, text):
        current, _ = bound[name]
        if current is not None:
            hotkey.release(current)
        set_binding(name, hid, text)

    def snapshot():
        # 配置只记录组合文本。回滚还需要区分已注册、空白及启动时被占用的键。
        previous = bound.copy()

        def restore():
            failed = []
            for name, (old_id, text) in previous.items():
                if bound[name] == previous[name]:
                    continue
                hid = register(name, text, False) if old_id is not None else None
                if old_id is not None and hid is None:
                    failed.append(text)
                    continue
                replace_binding(name, hid, text)
            if failed:
                return "、".join(failed) + " 未能重新启用。"

        return restore

    def _apply_hotkeys(texts):
        """设置确认前调用：新组合全部注册成功才替换旧的，任何一个失败都保留旧热键并返回原因。"""
        added = {}
        for name, text in texts.items():
            hid, current = bound[name]
            # 未改动的可选键可能在启动时已被其他应用占用，不能阻止保存主题等设置。
            if text == current and (name != "screenshot" or hid is not None):
                continue
            if not text:
                # 清空可选热键：只释放旧的，不注册新的。
                added[name] = None
                continue
            new = register(name, text, False)
            if new is None:
                for done in added.values():
                    if done is not None:
                        hotkey.release(done)
                return f"快捷键 {text} 无法启用，可能已被其他程序占用，请更换快捷键。"
            added[name] = new
        for name, new in added.items():
            replace_binding(name, new, texts[name])
        return None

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
    flow = ScreenshotFlow(app, theme_mode=mode, hotkeys=hotkey)

    selection = SelectionController(app, lambda: flow.idle and not app.activeModalWidget())
    flow.beforeCapture.connect(selection.dismiss)
    app.apply_selection = selection.configure
    if sys.platform == "win32":
        auto, fallback = SettingsDialog.selection_options(config)
        problem = selection.configure(auto, fallback)
        if problem:
            selection.configure(False, fallback)
            config.setValue("selection/auto", False)
            config.sync()
            show_message(None, "无法开启划词翻译图标", problem)
        QTimer.singleShot(0, selection.prepare)

    def _select_text(*, hotkey=False):
        if flow.idle and not app.activeModalWidget():
            selection.trigger(hotkey=hotkey)

    def _open_pin():
        show_pin_from_clipboard()

    def _open_document():
        # 表格模块带 numpy/onnxruntime，首次用到再加载，不拖慢托盘启动。
        from table import open_document
        open_document()

    def _open_settings():
        dialog = SettingsDialog(apply_hotkeys=_apply_hotkeys)
        dialog.exec()
        dialog.deleteLater()

    def _exit():
        # 贴图标注、长截图结果标注不盖住任务栏，托盘可点：先按 Esc 的规则确认未保存的标注。
        if confirm_discard_all() and shutdown_pins():
            flow.cancel()
            app.quit()

    def _about():
        show_message(None, "关于 GridStruct-V2", f"GridStruct-V2 {VERSION}\n本机离线截图、标注、贴图、文字与表格识别工具。\n设置与贴图记录保存在程序目录的 user-data 文件夹内。")

    callbacks = {
        "screenshot": flow.start,
        "pin": _open_pin,
        "longshot": flow.start_longshot,
        "document": _open_document,
        "selection": _select_text,
        "settings": _open_settings,
        "update": check_updates,
        "about": _about,
        "exit": _exit,
        "restore_pin_input": disable_click_through,
    }

    tray_icon = create_tray(app, callbacks)
    if app.property("desktop_check"):
        app._desktop_check_window = show_desktop_check(callbacks)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("[GridStruct-V2] 警告：系统托盘不可用")
    tray_icon.show()
    print("[GridStruct-V2] 托盘已创建")

    # 托盘菜单和桌面检查沿用零剪贴板入口，只有已注册的划词热键能申请兼容复制。
    bindings = dict(callbacks, selection=lambda: _select_text(hotkey=True))
    _apply_hotkeys, screenshot_key = _bind_hotkeys(hotkey, bindings, config, tray_icon)

    # 翻译预览也能打开完整设置页，保存时仍需同步托盘热键。
    app.apply_hotkeys = _apply_hotkeys

    # 没有主窗口，第一次启动时用托盘气泡告诉用户程序在哪、怎么开始；只提示一次。
    if not config.value("hint/tray_intro_shown", False, type=bool):
        start = f"按 {screenshot_key} 截图" if screenshot_key else "单击托盘图标截图"
        tray_icon.showMessage("GridStruct-V2 已在右下角托盘运行", f"{start}，右键点击托盘图标可打开识别文档、设置等功能。",
                              app_icon(mode), 8000)
        config.setValue("hint/tray_intro_shown", True)

    QTimer.singleShot(0, restore_pins)
    _schedule_translation_warmup(config)
    app.aboutToQuit.connect(save_pins)
    app.aboutToQuit.connect(flow.cancel)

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
