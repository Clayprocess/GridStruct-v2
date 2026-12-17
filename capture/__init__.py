# capture 模块公开接口

from .screen import (capture_virtual_desktop, virtual_geometry, ScreenManager,
                     DesktopCapture, ScreenFrame)
from .overlay import ScreenShotWindow
from .flow import ScreenshotFlow
from .longshot import LongShotFlow
from .qrcode import QRActions, scan_qr, web_url
from .snap import RegionDetector

__all__ = ["capture_virtual_desktop", "virtual_geometry",
           "ScreenManager", "DesktopCapture", "ScreenFrame",
           "ScreenShotWindow", "ScreenshotFlow", "LongShotFlow",
           "RegionDetector", "QRActions", "scan_qr", "web_url"]
