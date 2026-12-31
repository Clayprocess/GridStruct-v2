# ocr 模块公开接口（PEP 562 惰性导出，避免托盘冷启提前加载 numpy/识别窗口）

__all__ = [
    "remove_stamps", "stamp_regions", "OCREngine", "OCRResult", "OCRDocument", "OCRResultDialog",
    "OCRReviewPane", "OCRController", "OCRState", "OCRTextEdit", "add_text_layer", "LAYOUTS", "format_text",
]


def __getattr__(name: str):
    if name == "OCRResultDialog":
        from recognition import OCRResultDialog
        value = OCRResultDialog
    elif name in ("remove_stamps", "stamp_regions"):
        from . import stamps
        value = getattr(stamps, name)
    elif name == "OCREngine":
        from .engine import OCREngine
        value = OCREngine
    elif name in ("OCRResult", "OCRDocument"):
        from . import model
        value = getattr(model, name)
    elif name == "OCRReviewPane":
        from .dialog import OCRReviewPane
        value = OCRReviewPane
    elif name in ("OCRController", "OCRState"):
        from . import controller
        value = getattr(controller, name)
    elif name == "OCRTextEdit":
        from .card import OCRTextEdit
        value = OCRTextEdit
    elif name == "add_text_layer":
        from .layer import add_text_layer
        value = add_text_layer
    elif name in ("LAYOUTS", "format_text"):
        from . import layout
        value = getattr(layout, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
