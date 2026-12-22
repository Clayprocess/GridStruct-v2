from recognition import OCRResultDialog
from .stamps import remove_stamps, stamp_regions
from .engine import OCREngine
from .model import OCRResult, OCRDocument
from .dialog import OCRReviewPane
from .controller import OCRController, OCRState
from .card import OCRTextEdit
from .layer import add_text_layer
from .layout import LAYOUTS, format_text

__all__ = [
    "remove_stamps", "stamp_regions", "OCREngine", "OCRResult", "OCRDocument", "OCRResultDialog", "OCRReviewPane", "OCRController", "OCRState",
    "OCRTextEdit", "add_text_layer", "LAYOUTS", "format_text",
]
