"""文字识别结果进入统一工作台的兼容入口。"""


def OCRResultDialog(results, parent=None, pixmap=None):
    """按需组合文字文档和工作台，沿用调用方负责显示窗口的约定。"""
    from ocr import OCRDocument
    from table import open_text_workbench

    if isinstance(results, OCRDocument):
        document = results
    else:
        document = OCRDocument(results, pixmap)
    return open_text_workbench(document, pixmap, parent=parent)
