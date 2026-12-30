# tray 模块公开接口：跨模块调用只走这里（PEP 562 分离热键常量与托盘界面导入）。

__all__ = ["create_tray", "GlobalHotkey", "HOTKEY_DEFAULTS", "hotkey_text", "parse_hotkey"]


def __getattr__(name: str):
    if name == "create_tray":
        from .tray import create_tray
        value = create_tray
    elif name in ("GlobalHotkey", "HOTKEY_DEFAULTS", "hotkey_text", "parse_hotkey"):
        from . import hotkey
        value = getattr(hotkey, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
