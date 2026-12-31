# capture 模块公开接口（PEP 562 惰性导出，避免 Teams 子进程或托盘冷启拉起 Qt/cv2/numpy）

__all__ = [
    "capture_virtual_desktop", "virtual_geometry",
    "ScreenManager", "DesktopCapture", "ScreenFrame",
    "ScreenShotWindow", "ScreenshotFlow", "LongShotFlow",
    "RegionDetector", "QRActions", "scan_qr", "web_url",
]


def __getattr__(name: str):
    if name in ("capture_virtual_desktop", "virtual_geometry", "ScreenManager", "DesktopCapture", "ScreenFrame"):
        from . import screen
        value = getattr(screen, name)
    elif name == "ScreenShotWindow":
        from .overlay import ScreenShotWindow
        value = ScreenShotWindow
    elif name == "ScreenshotFlow":
        from .flow import ScreenshotFlow
        value = ScreenshotFlow
    elif name == "LongShotFlow":
        from .longshot import LongShotFlow
        value = LongShotFlow
    elif name in ("QRActions", "scan_qr", "web_url"):
        from . import qrcode
        value = getattr(qrcode, name)
    elif name == "RegionDetector":
        from .snap import RegionDetector
        value = RegionDetector
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
