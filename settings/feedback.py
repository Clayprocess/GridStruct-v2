"""仅在用户请求反馈时读取可公开的设备规格。"""

import ctypes
import os
import platform
import re
import sys

from PySide6.QtGui import QGuiApplication

from ui import taskbar_mode, translation_installed


def _system():
    if sys.platform == "win32":
        version = sys.getwindowsversion()
        release = "11" if version.build >= 22000 and version.product_type == 1 else platform.release()
        return f"Windows {release} (Build {version.build})"
    # 自编译内核的版本后缀可能包含本机标识。
    release = re.match(r"[0-9.]+", platform.release())
    return platform.system() + (" " + release.group() if release else "")


def _processor():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value, kind = winreg.QueryValueEx(key, "ProcessorNameString")
                if kind == winreg.REG_SZ and value.strip():
                    return value
        except OSError:
            return platform.processor()
    return platform.processor()


class _MemoryStatus(ctypes.Structure):
    # GlobalMemoryStatusEx 需要完整的 MEMORYSTATUSEX，只读取物理总量。
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("unused", ctypes.c_uint64 * 6)]


def _hardware():
    model = _processor().strip()
    # 注册表字符串可被改写，只保留已知厂商、架构和型号词，不透传任意标识。
    brand = r"Intel|AMD|Apple|Qualcomm|Snapdragon|Ryzen|Core|Xeon|Celeron|Pentium|ARM(?:64)?|x86(?:_64)?|AMD64|aarch64"
    token = (rf"{brand}|CPU|Processor|Ultra|Pro|Max|Plus|Elite|Gold|Silver|Platinum|EPYC|Threadripper|"
             r"with|Radeon|Graphics|Vega|Gen|GenuineIntel|AuthenticAMD|Family|Model|Stepping|"
             r"\d{1,2}-Core|[a-z]{0,3}\d{1,5}(?:-\d{1,5})?[a-z]{0,3}\+?")
    if not re.fullmatch(rf"(?:\d{{1,2}}th Gen )?(?:{brand})(?:\(R\)|\(TM\)|,| +(?:{token}))*"
                        r"(?: @ \d+(?:\.\d+)? ?[GM]Hz)?", model, re.I | re.ASCII):
        model = "CPU"
    model = " ".join(model.split())
    parts = [model[:64]]
    if threads := os.cpu_count():
        parts.append(f"{threads} 线程")
    if sys.platform == "win32":
        status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            parts.append(f"/ {round(status.total / 2**30)} GB")
    return " ".join(parts)


def _screens():
    primary = QGuiApplication.primaryScreen()
    screens = sorted(QGuiApplication.screens(), key=lambda screen: screen != primary)
    specs = []
    for screen in screens[:3]:
        size = screen.size()
        ratio = screen.devicePixelRatio()
        role = "主" if screen == primary else "副"
        specs.append(f"{role} {round(size.width() * ratio)}×{round(size.height() * ratio)}@{round(ratio * 100)}%")
    if len(screens) > 3:
        return f"{', '.join(specs)} 等 {len(screens)} 屏"
    return f"{len(specs)} 屏（{'，'.join(specs)}）" if specs else "未知"


def feedback_template(version):
    colors = {"light": "浅色", "dark": "深色"}
    mode = QGuiApplication.instance().property("theme_mode") or "light"
    build = "便携版" if getattr(sys, "frozen", False) else "源码"
    try:
        taskbar = colors[taskbar_mode(mode)]
    except OSError:
        taskbar = "未知"
    try:
        installed, error = translation_installed()
        package = "未知" if error else ("已安装" if installed else "未安装")
    except (OSError, RuntimeError):
        package = "未知"
    lines = [
        "【GridStruct-V2 反馈】",
        f"版本：v{version}（{build}）｜主题：{colors[mode]}（任务栏：{taskbar}）｜离线翻译：{package}",
    ]
    for label, read in (("系统", _system), ("硬件", _hardware), ("屏幕", _screens)):
        try:
            value = read()
        except (OSError, RuntimeError, ValueError, OverflowError):
            value = "未知"
        lines.append(f"{label}：{value}")
    return "\n".join(lines) + (
        "\n问题类型：功能异常 / 界面 / 识别效果 / 建议（保留一项）\n"
        "复现步骤：\n实际结果：\n期望结果："
    )
