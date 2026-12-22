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


_SMALL_CROP_MAX_SHORT = 120
_SMALL_CROP_MAX_LONG = 1600
_RETRY_TARGET_SHORT = 48
_RETRY_MAX_SCALE = 3.0
_REC_FALLBACK_MAX_HEIGHT = 64
_REC_FALLBACK_MAX_WIDTH = 1200
_REC_FALLBACK_MIN_SCORE = 0.85
_CONTRAST_THRESHOLD = 24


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
            return self._recognize_image(image, cancelled=cancelled)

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

    def _recognize_image(self, image: QImage, *, cancelled: Event | None = None) -> list[OCRResult]:
        img = image.convertToFormat(QImage.Format_BGR888)
        w, h = img.width(), img.height()
        import numpy as np
        # Qt 每行按 4 字节对齐；RapidOCR 的 ndarray 输入采用 BGR。
        rows = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(h, img.bytesPerLine())
        arr = rows[:, :w * 3].reshape(h, w, 3).copy()
        # 逐字位置来自识别模型的 CTC 解码位置，不多跑一次识别；表格分格靠它沿列线切开跨列文字框。
        res = self._engine(arr, return_word_box=True, return_single_char_box=True)
        out = _build_results(res, image)
        if out or (cancelled is not None and cancelled.is_set()):
            return out
        # 仅在首轮检出为空且属于紧贴文字边缘的窄小裁图时触发兜底，正常大图零额外开销。
        if not _is_small_crop(w, h):
            return []
        bg = _border_color(arr)
        fg = np.abs(arr.astype(np.int16) - bg.astype(np.int16)).max(axis=2) >= _CONTRAST_THRESHOLD
        fg_ratio = float(fg.mean())
        if fg_ratio < 0.003:
            return []
        canvas, pad, sx, sy = _pad_and_scale(arr, bg)
        res = self._engine(canvas, return_word_box=True, return_single_char_box=True)
        out = _build_results(res, image, pad=pad, sx=sx, sy=sy, width=w, height=h)
        if out or (cancelled is not None and cancelled.is_set()):
            return out
        return self._recognize_single_line_fallback(arr, image, fg, fg_ratio)

    def _recognize_single_line_fallback(self, arr, image: QImage, fg, fg_ratio: float) -> list[OCRResult]:
        """补白放大重检仍为空时，仅对具备笔画跳变的单行窄条直走 rec，防止空白或纯色块幻觉。"""
        recognize_txt = getattr(self._engine, "recognize_txt", None)
        if not callable(recognize_txt):
            return []
        h, w = arr.shape[:2]
        if not _is_single_line_text_strip(w, h, fg, fg_ratio):
            return []
        rec = recognize_txt([arr])
        if not rec.txts or not rec.scores:
            return []
        text = (rec.txts[0] or "").strip()
        score = float(rec.scores[0] or 0.0)
        if not text or score < _REC_FALLBACK_MIN_SCORE or not any(ch.isalnum() for ch in text):
            return []
        from capture import ScreenManager
        physical = QRectF(0.0, 0.0, float(w), float(h))
        r = ScreenManager.image_rect_to_logical(physical, image).toAlignedRect()
        polygon = ((0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h)))
        return [OCRResult(r, text, score, polygon=polygon, raw_index=0, chars=())]


def _is_small_crop(w: int, h: int) -> bool:
    return w >= 4 and h >= 4 and min(w, h) <= _SMALL_CROP_MAX_SHORT and max(w, h) <= _SMALL_CROP_MAX_LONG


def _border_color(arr):
    """取四周边缘像素的中位数作为补白底色，兼容浅色/灰底/深色模式且不被触边笔画带偏。"""
    import numpy as np
    border = np.concatenate((arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]), axis=0)
    return np.median(border, axis=0).astype(np.uint8)


def _pad_and_scale(arr, bg):
    """先按边缘底色补白再适度放大，避免触边字形插值振铃并让 det 下采样后仍能检出。"""
    import numpy as np
    h, w = arr.shape[:2]
    pad = max(20, min(48, round(min(w, h) * 0.8)))
    padded = np.full((h + 2 * pad, w + 2 * pad, 3), bg, dtype=np.uint8)
    padded[pad:pad + h, pad:pad + w] = arr
    short = min(w, h)
    scale = 1.0 if short >= _RETRY_TARGET_SHORT else min(_RETRY_MAX_SCALE, _RETRY_TARGET_SHORT / short)
    ph, pw = padded.shape[:2]
    if max(pw, ph) * scale > _SMALL_CROP_MAX_LONG:
        scale = max(1.0, _SMALL_CROP_MAX_LONG / max(pw, ph))
    if scale > 1.01:
        import cv2
        sw, sh = max(1, round(pw * scale)), max(1, round(ph * scale))
        canvas = cv2.resize(padded, (sw, sh), interpolation=cv2.INTER_CUBIC)
        return canvas, pad, sw / pw, sh / ph
    return padded, pad, 1.0, 1.0


def _is_single_line_text_strip(w: int, h: int, fg, fg_ratio: float) -> bool:
    """要求单行几何、适中前景占比、足够垂直跨度与多笔画水平跳变，拦截双色色块/边框/分割线。"""
    if not (6 <= h <= _REC_FALLBACK_MAX_HEIGHT and w >= h and w <= _REC_FALLBACK_MAX_WIDTH):
        return False
    if not (0.01 <= fg_ratio <= 0.75):
        return False
    import numpy as np
    if int(fg.any(axis=1).sum()) < 4:
        return False
    return int(np.count_nonzero(fg[:, 1:] != fg[:, :-1], axis=1).max()) >= 4


def _build_results(res, image: QImage, *, pad: int = 0, sx: float = 1.0, sy: float = 1.0,
                   width: int | None = None, height: int | None = None) -> list[OCRResult]:
    if res.boxes is None:
        return []
    from capture import ScreenManager
    remap = pad != 0 or sx != 1.0 or sy != 1.0
    words = getattr(res, "word_results", None) or ()
    words = words if len(words) == len(res.txts) else ()
    out = []
    for index, (box, txt, score) in enumerate(zip(res.boxes, res.txts, res.scores)):
        if remap:
            polygon = tuple(
                (min(float(width), max(0.0, float(point[0]) / sx - pad)),
                 min(float(height), max(0.0, float(point[1]) / sy - pad)))
                for point in box
            )
        else:
            polygon = tuple((float(point[0]), float(point[1])) for point in box)
        xs = [p[0] for p in polygon]
        ys = [p[1] for p in polygon]
        if remap and (max(xs) <= min(xs) or max(ys) <= min(ys)):
            continue
        physical = QRectF(float(min(xs)), float(min(ys)),
                          float(max(xs) - min(xs)), float(max(ys) - min(ys)))
        r = ScreenManager.image_rect_to_logical(physical, image).toAlignedRect()
        chars = _chars(words[index], pad=pad, sx=sx, max_x=float(width) if remap else None) if words else ()
        out.append(OCRResult(r, txt or "", float(score or 0), polygon=polygon, raw_index=len(out), chars=chars))
    return out


def _chars(words, *, pad: int = 0, sx: float = 1.0, max_x: float | None = None):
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
        left, right = min(xs), max(xs)
        if max_x is not None:
            left = min(max_x, max(0.0, left / sx - pad))
            right = min(max_x, max(0.0, right / sx - pad))
        if left >= right:
            return ()
        chars.append((text, left, right))
    return tuple(chars)
