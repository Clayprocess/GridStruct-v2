# OCR 引擎：PP-OCRv6 small + onnxruntime，经 RapidOCR 调用。
# 模型随安装包发布（assets/models/，约 31MB），离线开箱即用。

import os
import math
from contextlib import contextmanager
from threading import Condition, Event, Lock
from typing import Protocol
from PySide6.QtGui import QPixmap, QImage
from PySide6.QtCore import QRectF
from .model import OCRResult

_MODEL_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "models")
_MODEL_DIR = os.path.abspath(_MODEL_DIR)

_MODELS = {
    "det": "PP-OCRv6_det_small.onnx",
    "rec": "PP-OCRv6_rec_small.onnx",
}


def _cpu_threads() -> int:
    return max(1, min(4, (os.cpu_count() or 4) // 2))


class _PriorityGate:
    """两级优先级互斥闸门：有前台等待时优先唤醒前台，无轮询。"""

    def __init__(self):
        self._cond = Condition(Lock())
        self._held = False
        self._fg_waiters = 0

    def locked(self) -> bool:
        with self._cond:
            return self._held

    def foreground_waiting(self) -> bool:
        with self._cond:
            return self._fg_waiters > 0

    def _acquire(self, foreground: bool) -> None:
        with self._cond:
            if foreground:
                self._fg_waiters += 1
            try:
                while self._held or (not foreground and self._fg_waiters > 0):
                    self._cond.wait()
                self._held = True
            finally:
                if foreground:
                    self._fg_waiters -= 1

    def _release(self) -> None:
        with self._cond:
            self._held = False
            self._cond.notify_all()

    @contextmanager
    def acquire(self, *, foreground: bool = True):
        self._acquire(foreground)
        try:
            yield
        finally:
            self._release()

    def __enter__(self):
        self._acquire(True)
        return self

    def __exit__(self, *_args):
        self._release()


class TextRecognizer(Protocol):
    """文字识别引擎契约；业务流程只依赖该最小接口，不绑定具体推理后端。"""

    @property
    def engine_id(self) -> str: ...

    def recognize_image(self, image: QImage, on_stage=None, *,
                        cancelled: Event | None = None, foreground: bool = True) -> list[OCRResult]: ...

    def recognize_lines(self, crops, *, cancelled: Event | None = None,
                        foreground: bool = False) -> tuple[tuple[str, float], ...]: ...


class OCREngine:
    """懒加载单例。recognize(QPixmap) -> list[OCRResult]。"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._engine = None
            cls._instance._lock = _PriorityGate()
        return cls._instance

    @classmethod
    def busy(cls):
        return cls._instance is not None and cls._instance._lock.locked()

    @classmethod
    def foreground_waiting(cls) -> bool:
        return cls._instance is not None and cls._instance._lock.foreground_waiting()

    @property
    def engine_id(self) -> str:
        return f"rapidocr-ppocrv6-small:{_MODELS['det']}:{_MODELS['rec']}"

    def _ensure(self):
        if self._engine is not None:
            return
        from rapidocr import RapidOCR
        params = {}
        for k, name in _MODELS.items():
            p = os.path.join(_MODEL_DIR, name)
            if not os.path.isfile(p):
                raise FileNotFoundError(f"缺少本地 OCR 模型：{p}")
            params[f"{k.title()}.model_path"] = p
        # 不跑方向分类：屏幕截图和扫描件里的文字行都是正的，分类器却常把整行长英文判成倒置，
        # 转 180° 后识别出“¿sd e s”这类乱码（实测）；关掉后同一张图逐行正确，表格样张也多认出两格。
        params["Global.use_cls"] = False
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = _cpu_threads()
        params["EngineConfig.onnxruntime.inter_op_num_threads"] = 1
        self._engine = RapidOCR(params=params)

    def recognize(self, pixmap: QPixmap) -> list[OCRResult]:
        return self.recognize_image(pixmap.toImage())

    def recognize_image(self, image: QImage, on_stage=None, *,
                        cancelled: Event | None = None, foreground: bool = True) -> list[OCRResult]:
        """后台任务使用独立 QImage，串行复用 ONNX 会话。"""
        if image.isNull():
            raise ValueError("没有可识别的图片")
        with self._lock.acquire(foreground=foreground):
            if cancelled is not None and cancelled.is_set():
                return []
            if on_stage is not None and self._engine is None:
                on_stage("loading")
            self._ensure()
            if cancelled is not None and cancelled.is_set():
                return []
            if on_stage is not None:
                on_stage("recognizing")
            return self._recognize_image(image)

    def recognize_lines(self, crops, *, cancelled: Event | None = None,
                        foreground: bool = False) -> tuple[tuple[str, float], ...]:
        """已经按行裁好的 BGR 小图直接批量读字，避免窄列被检测器当成竖排。"""
        with self._lock.acquire(foreground=foreground):
            if cancelled is not None and cancelled.is_set():
                return ()
            self._ensure()
            if cancelled is not None and cancelled.is_set():
                return ()
            result = self._engine.recognize_txt(crops)
            return tuple(zip(result.txts, result.scores))

    def _recognize_image(self, image: QImage) -> list[OCRResult]:
        from capture import ScreenManager
        img = image.convertToFormat(QImage.Format_BGR888)
        w, h = img.width(), img.height()
        import numpy as np
        # Qt 每行按 4 字节对齐；RapidOCR 的 ndarray 输入采用 BGR。
        rows = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(h, img.bytesPerLine())
        arr = rows[:, :w * 3].reshape(h, w, 3).copy()
        # 逐字位置来自识别模型的 CTC 解码位置，不多跑一次识别；表格分格靠它沿列线切开跨列文字框。
        res = self._engine(arr, return_word_box=True, return_single_char_box=True)
        out = []
        if res.boxes is not None:
            words = getattr(res, "word_results", None) or ()
            words = words if len(words) == len(res.txts) else ()
            for index, (box, txt, score) in enumerate(zip(res.boxes, res.txts, res.scores)):
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                physical = QRectF(float(min(xs)), float(min(ys)),
                                  float(max(xs) - min(xs)), float(max(ys) - min(ys)))
                r = ScreenManager.image_rect_to_logical(physical, image).toAlignedRect()
                polygon = tuple((float(point[0]), float(point[1])) for point in box)
                chars = _chars(words[index]) if words else ()
                out.append(OCRResult(r, txt or "", float(score or 0), polygon=polygon, raw_index=index, chars=chars))
        return out


def _chars(words):
    """RapidOCR 的逐字结果 ((字, 置信度, 四点框), ...) 转成 ((字, left, right), ...)，原图物理像素。"""
    if not isinstance(words, (tuple, list)):
        return ()
    chars = []
    for word in words:
        try:
            text, _, box = word
            xs = [float(point[0]) for point in box]
        except (TypeError, ValueError, IndexError):
            return ()
        if not isinstance(text, str) or len(text) != 1 or not xs or not all(math.isfinite(x) for x in xs):
            return ()
        if min(xs) >= max(xs):
            return ()
        chars.append((text, min(xs), max(xs)))
    return tuple(chars)
