"""仅 runner smoke：限制真实 OCR 会话线程并记录冷启动，不改生产引擎或结果。"""

import os
from time import monotonic
from unittest.mock import patch


def warm_ocr(image, evidence, checkpoint):
    started = monotonic()
    record = {"status": "started", "cold_session": True,
              "intra_op_num_threads": 1, "inter_op_num_threads": 1,
              "native_thread_env": {key: os.environ.get(key) for key in
                                    ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")}}
    evidence["cold_ocr_core"] = record
    checkpoint()
    import cv2
    import rapidocr
    from ocr import OCREngine
    record["cold_import_seconds"] = round(monotonic() - started, 3)

    cv2.setNumThreads(1)
    core = OCREngine()
    assert core._engine is None, "冷启动证据要求尚未创建 OCR 会话"
    constructor = rapidocr.RapidOCR

    def finite_threads(*args, params=None, **kwargs):
        params = dict(params or {})
        params.update({"EngineConfig.onnxruntime.intra_op_num_threads": 1,
                       "EngineConfig.onnxruntime.inter_op_num_threads": 1})
        loading = monotonic()
        result = constructor(*args, params=params, **kwargs)
        record["session_load_seconds"] = round(monotonic() - loading, 3)
        return result

    recognizing = None
    def stage(value):
        nonlocal recognizing
        if value == "recognizing":
            recognizing = monotonic()
        record["stage"] = value
        record["elapsed_seconds"] = round(monotonic() - started, 3)
        checkpoint()

    # 只配置真实 RapidOCR 的公开构造参数；生产的加载、预处理、ONNX 和结果转换全部照常执行。
    with patch.object(rapidocr, "RapidOCR", finite_threads):
        results = core.recognize_image(image, on_stage=stage)
    record["inference_seconds"] = round(monotonic() - recognizing, 3)
    assert type(core._engine) is constructor
    record["sessions"] = {}
    for name in ("text_det", "text_rec"):
        session = getattr(core._engine, name).session.session
        options = session.get_session_options()
        assert options.intra_op_num_threads == options.inter_op_num_threads == 1
        record["sessions"][name] = {"intra": options.intra_op_num_threads,
                                    "inter": options.inter_op_num_threads,
                                    "providers": session.get_providers()}
    assert results and any(item.text.strip() for item in results), "真实合成 OCR 冷启动没有识别结果"
    record.update(status="passed", elapsed_seconds=round(monotonic() - started, 3),
                  texts=[item.text for item in results], opencv_threads=cv2.getNumThreads())
    evidence["gui_ocr_uses_warmed_sessions"] = True
    checkpoint()
    return core._engine
