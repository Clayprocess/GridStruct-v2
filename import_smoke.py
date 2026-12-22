"""两个便携入口共用的导入自检；不启动 Qt 事件循环、服务或模型。"""

import os
from pathlib import Path
import sys
import traceback


def _load_runtime():
    import annotate
    import capture
    import ocr
    import pin
    import qml
    import record
    import selection
    import settings
    import styles
    import table
    import translation
    import tray
    import ui
    import update

    # 仅 import table 不会解析 open_document、open_table 等工作台入口。
    for package in (table, selection, translation, tray, capture, annotate, ocr, pin, record,
                    settings, update, qml, styles, ui):
        for name in package.__all__:
            getattr(package, name)

    # 这些运行库直到首次识别或导出时才加载；不构造引擎或打开文件。
    import cv2  # noqa: F401
    import onnxruntime  # noqa: F401
    import pypdfium2  # noqa: F401
    from rapidocr import RapidOCR  # noqa: F401
    import xlsxwriter  # noqa: F401


def check_imports() -> int:
    try:
        _load_runtime()
    except Exception:
        # PyInstaller 的 windowed 引导程序可能没有 stderr，由构建进程转印堆栈。
        if report := os.environ.get("GRIDSTRUCT_SMOKE_ERROR"):
            Path(report).write_text(traceback.format_exc(), encoding="utf-8")
        else:
            traceback.print_exc(file=sys.stderr)
        return 1
    return 0
