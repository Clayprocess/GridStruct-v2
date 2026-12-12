"""供样式表和界面共用的离线图标资源，不持有 Qt 对象。"""

from pathlib import Path

_ICON_DIR = Path(__file__).resolve().parents[1] / "assets" / "icons"


def icon_source(name: str) -> bytes:
    return (_ICON_DIR / f"{name}.svg").read_bytes()


def tint_svg(source: bytes, color: str) -> bytes:
    return source.replace(b"currentColor", color.encode("ascii"))
