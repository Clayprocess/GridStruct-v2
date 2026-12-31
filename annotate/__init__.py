# annotate 模块公开接口（PEP 562 惰性导出，不拖慢托盘冷启动）

__all__ = [
    "AnnotationCanvas", "AnnotationWindow", "confirm_discard_all", "MarkStyle", "WordPopup",
    "PipettePopup", "create_tool", "TOOL_CLASSES", "FloatPanel", "shortcut_action", "shortcut_tool",
]


def __getattr__(name: str):
    if name == "AnnotationCanvas":
        from .canvas import AnnotationCanvas
        value = AnnotationCanvas
    elif name in ("AnnotationWindow", "confirm_discard_all"):
        from . import window
        value = getattr(window, name)
    elif name == "MarkStyle":
        from .items import MarkStyle
        value = MarkStyle
    elif name == "PipettePopup":
        from .pipette import PipettePopup
        value = PipettePopup
    elif name in ("create_tool", "TOOL_CLASSES"):
        from . import tools
        value = getattr(tools, name)
    elif name in ("FloatPanel", "shortcut_action", "shortcut_tool"):
        from . import toolbar
        value = getattr(toolbar, name)
    elif name == "WordPopup":
        from .word_popup import WordPopup
        value = WordPopup
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
