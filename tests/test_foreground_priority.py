"""前台优先让路调度、阶段级取消与 CPU 线程预算的离线确定性回归测试。"""

from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QRect
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from ocr import OCRResult
from ocr import controller as ocr_ctrl
from ocr.engine import OCREngine, _PriorityGate
from styles import tokens as T
from table import analysis as table_analysis
from table import borderless as table_borderless
from table import controller as table_ctrl
from table import pdf_text as table_pdf_text
from table.model import GridSpec, Rect, Token
from table.session import AnalysisYielded
from table import slanet as table_slanet
from translation import server as tr_server


def _app():
    return QApplication.instance() or QApplication([])


def _wait_for(app, predicate, description, timeout=5.0):
    deadline = monotonic() + timeout
    while not predicate():
        app.processEvents()
        if monotonic() > deadline:
            raise AssertionError(description)
        sleep(0.002)
    app.processEvents()


def _blank_image(w=240, h=120):
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(T.PAPER_BACKGROUND))
    return img


def _blank_pixmap(w=240, h=120):
    return QPixmap.fromImage(_blank_image(w, h))


def _p95(samples):
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return ordered[index]


def test_priority_gate_prefers_foreground_over_waiting_background():
    gate = _PriorityGate()
    order = []
    started = Event()
    release_holder = Event()
    bg_waiting = Event()
    fg_waiting = Event()

    def holder():
        with gate.acquire(foreground=False):
            started.set()
            release_holder.wait(timeout=5)

    def bg(name):
        bg_waiting.set()
        with gate.acquire(foreground=False):
            order.append(name)

    def fg():
        fg_waiting.set()
        with gate.acquire(foreground=True):
            order.append("fg")

    t_holder = Thread(target=holder)
    t_holder.start()
    assert started.wait(timeout=5)

    t_bg1 = Thread(target=bg, args=("bg1",))
    t_bg2 = Thread(target=bg, args=("bg2",))
    t_bg1.start()
    t_bg2.start()
    assert bg_waiting.wait(timeout=5)
    sleep(0.02)

    t_fg = Thread(target=fg)
    t_fg.start()
    assert fg_waiting.wait(timeout=5)
    deadline = monotonic() + 2
    while not gate.foreground_waiting():
        if monotonic() > deadline:
            raise AssertionError("前台等待标记未生效")
        sleep(0.002)

    release_holder.set()
    for t in (t_holder, t_bg1, t_bg2, t_fg):
        t.join(timeout=5)
        assert not t.is_alive()

    assert order[0] == "fg", f"前台请求未优先获锁：{order}"
    assert set(order[1:]) == {"bg1", "bg2"}


def test_ocr_controller_foreground_preempts_queued_automatic_requests():
    app = _app()
    first_entered = Event()
    release_first = Event()
    execution_order = []
    foreground_flags = []

    class FakeEngine:
        def recognize_image(self, image, on_stage=None, *, cancelled=None, foreground=True):
            tag = "fg" if foreground else "bg"
            index = len(execution_order)
            execution_order.append(tag)
            foreground_flags.append(foreground)
            if on_stage is not None:
                on_stage("recognizing")
            if index == 0:
                first_entered.set()
                release_first.wait(timeout=5)
            return [OCRResult(QRect(10, 10, 80, 20), f"{tag}-{index}", 0.99)]

    service = ocr_ctrl._Service(app)
    fake_engine = FakeEngine()
    settings = SimpleNamespace(value=lambda key, default=None, **kw: False, setValue=lambda *a: None)
    owners = [QWidget() for _ in range(4)]
    try:
        with (patch.object(ocr_ctrl, "_get_service", return_value=service),
              patch.object(ocr_ctrl, "OCREngine", return_value=fake_engine),
              patch("settings.get_settings", return_value=settings)):
            ctrls = [ocr_ctrl.OCRController(owner, layer_first=True) for owner in owners]
            pm = _blank_pixmap()
            # 3 个后台 automatic=True 贴图请求入队：第 1 个占住 worker，后 2 个排队。
            ctrls[0].start(pm, automatic=True)
            _wait_for(app, lambda: first_entered.is_set(), "首个后台贴图任务未启动")
            ctrls[1].start(pm, automatic=True)
            ctrls[2].start(pm, automatic=True)
            # 插入前台截图 O 请求（automatic=False）。
            ctrls[3].start(pm, automatic=False)
            assert ctrls[3]._request.foreground is True
            assert ctrls[1]._request.foreground is False
            assert ctrls[2]._request.foreground is False

            release_first.set()
            _wait_for(app, lambda: all(c.state == "completed" for c in ctrls), "队列未全部完成")

        assert execution_order == ["bg", "fg", "bg", "bg"], execution_order
        assert foreground_flags == [False, True, False, False], foreground_flags
    finally:
        release_first.set()
        service.shutdown()
        for owner in owners:
            owner.deleteLater()
        QCoreApplication.sendPostedEvents()


def test_table_controller_foreground_preempts_and_yields_background_pdf():
    app = _app()
    bg_page1_stage1 = Event()
    release_stage1 = Event()
    calls = []

    class FakeDialog:
        def __init__(self, count):
            from table.session import WorkbenchSession
            self.session = WorkbenchSession(count)
            self.pages = [SimpleNamespace(results=None, render=lambda: _blank_image()) for _ in range(count)]
            self.applied = []
            self.errors = []

        def take_next_page(self):
            return self.session.take_next_page()

        def page_request(self, index):
            return self.session.page_request(index)

        def set_stage(self, stage, page):
            self.session.set_stage(stage, page)

        def apply_text_results(self, results, page, image):
            self.pages[page].results = results

        def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
            self.session.states[page].tokens = tokens
            self.applied.append(page)

        def show_error(self, message, page=None):
            self.errors.append((page, message))

    def fake_analyze(image, results=None, on_stage=None, tokens=None, regions=None,
                     on_results=None, *, cancelled=None, foreground=False, should_yield=None, resume=None):
        tag = "fg" if foreground else "bg"
        label = "regions" if regions is not None else ("resume" if results is not None else "fresh")
        calls.append((tag, label))
        if not foreground and label == "fresh":
            bg_page1_stage1.set()
            release_stage1.wait(timeout=5)
            # 模拟后台多阶段边界检查：看到前台等待后主动让路。
            if should_yield is not None and should_yield():
                if on_results is not None:
                    on_results(())
                raise AnalysisYielded()
        if on_results is not None:
            on_results(())
        return (), ()

    service = table_ctrl._Service(app)
    dialog = FakeDialog(4)
    try:
        with patch.object(table_ctrl, "analyze", side_effect=fake_analyze), \
             patch.object(table_ctrl, "_service", service):
            # 后台第 1、2 页先入队。
            dialog.session.states[1].queued = True
            dialog.session.states[2].queued = True
            req_bg1 = table_ctrl._Request(_blank_image(), None, dialog, 1,
                                          state=dialog.session.states[1], foreground=False)
            req_bg2 = table_ctrl._Request(_blank_image(), None, dialog, 2,
                                          state=dialog.session.states[2], foreground=False)
            service.requested.emit(req_bg1)
            service.requested.emit(req_bg2)
            _wait_for(app, lambda: bg_page1_stage1.is_set(), "后台第 1 页未开始")

            # 前台切到第 3 页：promote 或直接以 foreground=True 插队。
            dialog.session.index = 3
            dialog.session.states[3].queued = True
            req_fg3 = table_ctrl._Request(_blank_image(), None, dialog, 3,
                                          state=dialog.session.states[3], foreground=True)
            service.requested.emit(req_fg3)
            # 前台第 2 页原地升格（模拟切到已排队但未开始的页）。
            assert service.promote(dialog, 2) is True

            release_stage1.set()
            _wait_for(app, lambda: {1, 2, 3}.issubset(set(dialog.applied)), "所有请求未完成")

        # 第 1 页让路后，第 3 页（fg）与第 2 页（promote 为 fg）先于第 1 页恢复执行。
        assert calls[0] == ("bg", "fresh")
        assert calls[1][0] == "fg"
        assert calls[2][0] == "fg"
        assert calls[3] == ("bg", "resume")
        assert not dialog.errors
    finally:
        release_stage1.set()
        service.shutdown()


def test_table_submit_preempts_queued_background_page_on_switch_and_retry_and_regions():
    app = _app()
    from table.session import WorkbenchSession
    from PySide6.QtCore import QObject, Signal

    class StubDialog(QObject):
        analysisRequested = Signal()
        finished = Signal()
        filesRequested = Signal(object)

        def __init__(self):
            super().__init__()
            self.session = WorkbenchSession(4)
            self.pages = [SimpleNamespace(results=None, render=lambda: _blank_image()) for _ in range(4)]

        def take_next_page(self):
            return self.session.take_next_page()

        def page_request(self, index):
            return self.session.page_request(index)

        def set_stage(self, stage, page):
            self.session.set_stage(stage, page)

        def apply_text_results(self, results, page, image):
            self.pages[page].results = results

        def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
            self.session.states[page].tokens = tokens

        def show_error(self, message, page=None):
            pass

    entered = Event()
    release = Event()
    seen = []

    def fake_analyze(image, results=None, on_stage=None, tokens=None, regions=None,
                     on_results=None, *, cancelled=None, foreground=False, should_yield=None, resume=None):
        seen.append(("fg" if foreground else "bg", bool(regions), results is not None))
        if not foreground and results is None:
            entered.set()
            release.wait(timeout=5)
            if should_yield is not None and should_yield():
                if on_results is not None:
                    on_results(())
                raise AnalysisYielded()
        if on_results is not None:
            on_results(())
        return (), ()

    service = table_ctrl._Service(app)
    dialog = StubDialog()
    table_ctrl._connect_workbench(dialog)
    try:
        with patch.object(table_ctrl, "analyze", side_effect=fake_analyze), \
             patch.object(table_ctrl, "_service", service):
            # 模拟后台正在跑第 1 页（用户当前在第 0 页，第 0 页已完成）。
            dialog.session.states[0].tokens = ()
            dialog.session.states[0].queued = True
            dialog.session.index = 0
            dialog.session.states[1].queued = True
            req_bg = table_ctrl._Request(_blank_image(), None, dialog, 1,
                                         state=dialog.session.states[1], foreground=False)
            table_ctrl._active[dialog] = req_bg
            service.requested.emit(req_bg)
            _wait_for(app, lambda: entered.is_set(), "后台第 1 页未启动")

            # 用户切到第 3 页并触发 analysisRequested -> 不得因第 1 页 queued 而死等 return。
            dialog.session.index = 3
            dialog.analysisRequested.emit()
            _wait_for(app, lambda: dialog.session.states[3].queued, "第 3 页未提交")
            assert service._fg_pending.is_set()

            release.set()
            _wait_for(app, lambda: dialog.session.states[3].analyzed and dialog.session.states[1].analyzed,
                      "切页前台请求与让路恢复页未完成")
            assert seen[0][0] == "bg"
            assert seen[1][0] == "fg"
            assert seen[2] == ("bg", False, True)

            # 改框重算（regions != None）同样必须作为 foreground=True 提交。
            seen.clear()
            dialog.session.index = 0
            dialog.session.states[0].regions = [Rect(0, 0, 100, 40)]
            dialog.session.states[0].queued = False
            dialog.analysisRequested.emit()
            _wait_for(app, lambda: any(fg == "fg" and has_reg for fg, has_reg, _ in seen),
                      "改框重算未按前台优先执行")
    finally:
        release.set()
        dialog.finished.emit()
        service.shutdown()


def test_cancelled_tasks_zero_subsequent_onnx_calls():
    # 1) read_pdf_text 裁区循环取消后后续 recognize_image 调用次数严格 = 0
    cancelled_pdf = Event()
    pdf_ocr_calls = 0

    class CountingRecognizer:
        engine_id = "stub"

        def recognize_image(self, image, on_stage=None, *, cancelled=None, foreground=True):
            nonlocal pdf_ocr_calls
            if cancelled is not None and cancelled.is_set():
                return []
            pdf_ocr_calls += 1
            cancelled_pdf.set()
            return []

        def recognize_lines(self, crops, *, cancelled=None, foreground=False):
            return ()

    native = (OCRResult(QRect(0, 0, 10, 10), "A", 1.0, raw_index=0, pdf_text=True),)
    regions = [QRect(0, 0, 30, 30), QRect(40, 0, 30, 30), QRect(80, 0, 30, 30)]
    out = table_pdf_text._supplement(
        _blank_image(), regions, native, None, recognizer=CountingRecognizer(),
        cancelled=cancelled_pdf, foreground=False,
    )
    assert out is None
    assert pdf_ocr_calls == 1

    # 2) recover_lines 循环取消后后续 recognize_lines 调用次数严格 = 0
    cancelled_rec = Event()
    line_calls = 0

    class LineRecognizer:
        engine_id = "stub"

        def recognize_image(self, image, on_stage=None, *, cancelled=None, foreground=True):
            return []

        def recognize_lines(self, crops, *, cancelled=None, foreground=False):
            nonlocal line_calls
            line_calls += 1
            cancelled_rec.set()
            return tuple(("x", 0.99) for _ in crops)

    pixels = np.full((120, 240, 3), 255, dtype=np.uint8)
    fake_cells = [
        ([], [(0, 0, 20, 10)], False),
        ([], [(30, 0, 50, 10)], False),
        ([], [(60, 0, 80, 10)], False),
    ]
    with patch.object(table_borderless, "_missing_lines", return_value=iter(fake_cells)):
        table_borderless.recover_lines(
            pixels, (), (), [], 1.0, recognizer=LineRecognizer(), cancelled=cancelled_rec,
        )
    assert line_calls == 1

    # 3) analyze 多表 SlanetPlus 循环取消后后续 suggest_grid 调用次数严格 = 0
    cancelled_slanet = Event()
    slanet_calls = 0

    class CountingSlanet:
        model_id = "stub"

        def suggest_grid(self, image, *, cancelled=None, foreground=False):
            nonlocal slanet_calls
            slanet_calls += 1
            cancelled_slanet.set()
            return GridSpec((0, image.shape[0]), (0, image.shape[1]))

    tokens = (Token("甲", 0.99, Rect(10, 10, 40, 30)),)
    rects = [QRect(0, 0, 80, 40), QRect(100, 0, 80, 40), QRect(0, 50, 80, 40)]
    table_analysis.analyze(
        _blank_image(), tokens=tokens, regions=rects,
        structure_recognizer=CountingSlanet(), cancelled=cancelled_slanet,
    )
    assert slanet_calls == 1

    # 4) 获锁后 recognize_image 与 recognize_lines 均二次校验 cancelled，_ensure 调用 = 0
    engine = object.__new__(OCREngine)
    engine._engine = None
    engine._lock = _PriorityGate()
    ensure_calls = 0

    def fail_ensure():
        nonlocal ensure_calls
        ensure_calls += 1
        raise AssertionError("已取消请求不得触发 _ensure()")

    engine._ensure = fail_ensure
    already_cancelled = Event()
    already_cancelled.set()
    assert engine.recognize_image(_blank_image(), cancelled=already_cancelled, foreground=True) == []
    assert engine.recognize_lines([np.zeros((8, 8, 3), dtype=np.uint8)],
                                  cancelled=already_cancelled, foreground=False) == ()
    assert ensure_calls == 0


def test_thread_budgets_for_4_and_8_cores():
    meta = SimpleNamespace(executable=Path("llama-server"), model=Path("model.gguf"), eos_token_id=1)

    for cores, expected in ((2, 1), (4, 2), (6, 3), (8, 4), (16, 4)):
        with patch("os.cpu_count", return_value=cores):
            cmd = tr_server._command(meta, 8080, Path("key"), "alias")
            assert cmd[cmd.index("-t") + 1] == str(expected)

            captured_params = {}
            fake_rapidocr = MagicMock()
            with patch("rapidocr.RapidOCR", side_effect=lambda params: captured_params.update(params) or fake_rapidocr), \
                 patch("os.path.isfile", return_value=True):
                engine = object.__new__(OCREngine)
                engine._engine = None
                engine._lock = _PriorityGate()
                engine._ensure()
            assert captured_params["EngineConfig.onnxruntime.intra_op_num_threads"] == expected
            assert captured_params["EngineConfig.onnxruntime.inter_op_num_threads"] == 1

            fake_ort = MagicMock()
            fake_session = fake_ort.InferenceSession.return_value
            fake_session.get_modelmeta.return_value.custom_metadata_map = {"character": "<td>\n</td>"}
            fake_session.get_inputs.return_value = [SimpleNamespace(name="x")]
            with patch.dict("sys.modules", {"onnxruntime": fake_ort}), \
                 patch("os.path.isfile", return_value=True):
                model = object.__new__(table_slanet.SlanetPlus)
                model._session = None
                model._lock = Lock()
                model._ensure()
            sess_opt = fake_ort.SessionOptions.return_value
            assert sess_opt.intra_op_num_threads == expected
            assert sess_opt.inter_op_num_threads == 1


def test_simulated_foreground_wait_p95_comparison():
    # 确定性时间缩放（1:10）：220ms 贴图 → 22ms，140ms SLANet → 14ms（直接测量真实 _Service）
    app = _app()
    SCALE = 10.0
    UNIT_SLANET = 0.140 / SCALE
    UNIT_PIN = 0.220 / SCALE
    TRIALS = 15

    # 场景 A：3 个后台 automatic=True 贴图排队 + 插入前台 O（真实 OCRController._Service）
    fifo_waits_pin = [3 * UNIT_PIN * SCALE * 1000] * TRIALS
    prio_waits_pin = []
    ocr_service = ocr_ctrl._Service(app)
    settings = SimpleNamespace(value=lambda key, default=None, **kw: False, setValue=lambda *a: None)
    owners = [QWidget() for _ in range(4)]
    try:
        for _ in range(TRIALS):
            first_started = Event()
            fg_started = Event()
            timing = {"enq": 0.0, "start": 0.0}

            class TimedEngine:
                def recognize_image(self, image, on_stage=None, *, cancelled=None, foreground=True):
                    if not foreground and not first_started.is_set():
                        first_started.set()
                    elif foreground:
                        timing["start"] = monotonic()
                        fg_started.set()
                    sleep(UNIT_PIN)
                    return [OCRResult(QRect(0, 0, 20, 10), "ok", 0.99)]

            with (patch.object(ocr_ctrl, "_get_service", return_value=ocr_service),
                  patch.object(ocr_ctrl, "OCREngine", return_value=TimedEngine()),
                  patch("settings.get_settings", return_value=settings)):
                ctrls = [ocr_ctrl.OCRController(owner, layer_first=True) for owner in owners]
                pm = _blank_pixmap()
                ctrls[0].start(pm, automatic=True)
                _wait_for(app, first_started.is_set, "贴图后台首任务未启动")
                ctrls[1].start(pm, automatic=True)
                ctrls[2].start(pm, automatic=True)
                timing["enq"] = monotonic()
                ctrls[3].start(pm, automatic=False)
                _wait_for(app, lambda: fg_started.is_set() and all(c.state == "completed" for c in ctrls),
                          "贴图 P95 场景未完成")
            prio_waits_pin.append((timing["start"] - timing["enq"]) * SCALE * 1000)
    finally:
        ocr_service.shutdown()
        for owner in owners:
            owner.deleteLater()
        QCoreApplication.sendPostedEvents()

    # 场景 B：后台多表 PDF 运行（4×140ms SLANet）+ 前台切页插队（真实 TableController._Service）
    fifo_waits_table = [4 * UNIT_SLANET * SCALE * 1000] * TRIALS
    prio_waits_table = []
    tbl_service = table_ctrl._Service(app)
    from table.session import WorkbenchSession
    try:
        for _ in range(TRIALS):
            entered = Event()
            fg_done = Event()
            timing = {"enq": 0.0, "start": 0.0}

            class TimedDialog:
                def __init__(self):
                    self.session = WorkbenchSession(2)
                    self.pages = [SimpleNamespace(results=None, render=lambda: _blank_image()) for _ in range(2)]

                def take_next_page(self):
                    return self.session.take_next_page()

                def page_request(self, index):
                    return self.session.page_request(index)

                def set_stage(self, stage, page):
                    self.session.set_stage(stage, page)

                def apply_text_results(self, results, page, image):
                    self.pages[page].results = results

                def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
                    self.session.states[page].tokens = tokens

                def show_error(self, message, page=None):
                    pass

            class TimedSlanet:
                model_id = "timed"

                def suggest_grid(self, image, *, cancelled=None, foreground=False):
                    if not foreground:
                        entered.set()
                    sleep(UNIT_SLANET)
                    return GridSpec((0, image.shape[0]), (0, image.shape[1]))

            def timed_analyze(image, results=None, on_stage=None, tokens=None, regions=None,
                              on_results=None, *, cancelled=None, foreground=False, should_yield=None, resume=None):
                if foreground:
                    timing["start"] = monotonic()
                    fg_done.set()
                    return (), ()
                return table_analysis.analyze(
                    image, tokens=(), regions=[QRect(0, 0, 40, 40)] * 4,
                    structure_recognizer=TimedSlanet(), cancelled=cancelled,
                    foreground=foreground, should_yield=should_yield,
                )

            dialog = TimedDialog()
            dialog.session.states[0].queued = True
            dialog.session.states[1].queued = True
            req_bg = table_ctrl._Request(_blank_image(), (), dialog, 0, tokens=(),
                                         regions=[QRect(0, 0, 40, 40)] * 4,
                                         state=dialog.session.states[0], foreground=False)
            req_fg = table_ctrl._Request(_blank_image(), (), dialog, 1, tokens=(),
                                         state=dialog.session.states[1], foreground=True)
            with patch.object(table_ctrl, "analyze", side_effect=timed_analyze), \
                 patch.object(table_ctrl, "_service", tbl_service):
                tbl_service.requested.emit(req_bg)
                _wait_for(app, entered.is_set, "后台多表分析未启动")
                timing["enq"] = monotonic()
                tbl_service.requested.emit(req_fg)
                _wait_for(app, lambda: fg_done.is_set() and all(s.analyzed for s in dialog.session.states),
                          "多表 P95 场景未完成")
            prio_waits_table.append((timing["start"] - timing["enq"]) * SCALE * 1000)
    finally:
        tbl_service.shutdown()

    pin_base_p95, pin_new_p95 = _p95(fifo_waits_pin), _p95(prio_waits_pin)
    tbl_base_p95, tbl_new_p95 = _p95(fifo_waits_table), _p95(prio_waits_table)
    print(f"\n[P95 实测] 贴图后台×3 + 前台 O: 基线={pin_base_p95:.1f}ms -> 改造后={pin_new_p95:.1f}ms")
    print(f"[P95 实测] 多表 PDF 后台 + 前台切页: 基线={tbl_base_p95:.1f}ms -> 改造后={tbl_new_p95:.1f}ms")
    # 宽松防 CI 抖动守护：两级优先与阶段让路必须显著优于 FIFO 全量等待。
    assert pin_new_p95 < pin_base_p95 * 0.65
    assert tbl_new_p95 < tbl_base_p95 * 0.65


def test_yield_during_recover_lines_preserves_recovery_evidence():
    # 复现 test_mark_over_first_row 合成样本：整页 OCR 返回后触发让路，恢复执行须完整补跑 recover_lines。
    app = _app()
    pixels = np.full((660, 560, 3), 255, dtype=np.uint8)
    word = lambda x, y, text, w=35: OCRResult(QRect(x, y, w, 14), text, 0.99)
    raw = [OCRResult(QRect(25, 24, 107, 26), "干扰文字", 0.65),
           word(180, 30, "甲"), word(260, 30, "乙")]
    for y in (30, 70, 110):
        for x in (25, 98, 180, 260):
            pixels[y:y + 12, x:x + 30] = 0
            if y > 30:
                raw.append(word(x, y, "丙"))
    pixels[30:33, 35:105] = 0
    rgb = np.ascontiguousarray(pixels[:, :, ::-1])
    image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format_RGB888).copy()

    fg_pending = Event()
    ocr_calls = 0
    recover_calls = 0
    recognized_events = []
    yielded_events = []
    finished_events = []

    def fake_recognize(self, img, on_stage=None, *, cancelled=None, foreground=True):
        nonlocal ocr_calls
        ocr_calls += 1
        # 模拟整页 OCR 刚返回时前台请求到达，使接下来的 recover_lines 触发让路。
        if ocr_calls == 1:
            fg_pending.set()
        return raw

    def fake_recover_lines(self, crops, *, cancelled=None, foreground=False):
        nonlocal recover_calls
        recover_calls += 1
        return [("1", 0.99), ("007", 0.99)]

    def fake_slanet(self, px, *, cancelled=None, foreground=False):
        return None

    from table.session import WorkbenchSession
    dialog = SimpleNamespace(session=WorkbenchSession(1))
    request = table_ctrl._Request(image, None, dialog, 0, state=dialog.session.states[0], foreground=False)
    worker = table_ctrl._Worker(fg_pending)
    worker.recognized.connect(lambda req, res: recognized_events.append(res))
    worker.yielded.connect(yielded_events.append)
    worker.finished.connect(lambda req, result, err: finished_events.append((result, err)))

    with (patch.object(OCREngine, "recognize_image", fake_recognize),
          patch.object(OCREngine, "recognize_lines", fake_recover_lines),
          patch.object(table_slanet.SlanetPlus, "suggest_grid", fake_slanet)):
        worker.run(request)
        app.processEvents()
        # 第一次让路时不得提前落盘未补识的原始 OCR 结果。
        assert len(yielded_events) == 1
        assert request.results is None
        assert recognized_events == []
        assert request.resume is not None and request.resume.recover_pending is True
        assert recover_calls == 0

        # 前台完成后清除等待并恢复执行，必须跳过重复整页 OCR 且补跑 recover_lines。
        fg_pending.clear()
        worker.run(request)
        app.processEvents()

    assert ocr_calls == 1
    assert recover_calls == 1
    assert len(recognized_events) == 1
    assert len(finished_events) == 1 and finished_events[0][1] == ""
    from table.review import build_document
    _tokens, (table,) = finished_events[0][0]
    first_row = build_document(table.tokens, table.suggestion.selected.grid).rows[0]
    assert first_row == ("1", "007", "甲", "乙"), first_row


def test_cancel_during_ensure_skips_underlying_onnx_inference():
    # 1) OCREngine.recognize_image：_ensure() 执行期间触发取消，底层推理调用 = 0
    ocr_engine = object.__new__(OCREngine)
    ocr_engine._engine = None
    ocr_engine._lock = _PriorityGate()
    ocr_infer_calls = 0
    cancel_img = Event()

    def ensure_then_cancel_ocr():
        cancel_img.set()
        ocr_engine._engine = SimpleNamespace(
            recognize_txt=lambda crops: (_ for _ in ()).throw(AssertionError("取消后不应调用 recognize_txt")),
        )

    def fail_recognize_image(_image):
        nonlocal ocr_infer_calls
        ocr_infer_calls += 1
        raise AssertionError("加载期间取消后不应执行 OCR 推理")

    ocr_engine._ensure = ensure_then_cancel_ocr
    ocr_engine._recognize_image = fail_recognize_image
    assert ocr_engine.recognize_image(_blank_image(), cancelled=cancel_img, foreground=True) == []
    assert ocr_infer_calls == 0

    # 2) OCREngine.recognize_lines：_ensure() 执行期间触发取消，recognize_txt 调用 = 0
    ocr_engine._engine = None
    line_infer_calls = 0
    cancel_lines = Event()

    def ensure_then_cancel_lines():
        cancel_lines.set()

        def fail_txt(_crops):
            nonlocal line_infer_calls
            line_infer_calls += 1
            raise AssertionError("加载期间取消后不应执行 recognize_txt")

        ocr_engine._engine = SimpleNamespace(recognize_txt=fail_txt)

    ocr_engine._ensure = ensure_then_cancel_lines
    assert ocr_engine.recognize_lines([np.zeros((8, 8, 3), dtype=np.uint8)],
                                      cancelled=cancel_lines, foreground=False) == ()
    assert line_infer_calls == 0

    # 3) SlanetPlus.suggest_grid：_ensure() 执行期间触发取消，session.run 调用 = 0
    slanet = object.__new__(table_slanet.SlanetPlus)
    slanet._session = None
    slanet._lock = Lock()
    slanet_run_calls = 0
    cancel_slanet = Event()

    def ensure_then_cancel_slanet():
        cancel_slanet.set()

        def fail_run(*_a, **_kw):
            nonlocal slanet_run_calls
            slanet_run_calls += 1
            raise AssertionError("加载期间取消后不应执行 SLANet 推理")

        slanet._input = "x"
        slanet._characters = ["sos", "<td></td>", "eos"]
        slanet._session = SimpleNamespace(run=fail_run)

    slanet._ensure = ensure_then_cancel_slanet
    try:
        slanet.suggest_grid(np.zeros((40, 40, 3), dtype=np.uint8), cancelled=cancel_slanet)
        raise AssertionError("加载期间取消应抛出 TableStructureError")
    except table_slanet.TableStructureError as exc:
        assert "已取消" in str(exc)
    assert slanet_run_calls == 0


def test_rapid_10_page_flip_keeps_only_latest_foreground_page():
    app = _app()
    from table.session import WorkbenchSession
    from PySide6.QtCore import QObject, Signal

    class MultiPageDialog(QObject):
        analysisRequested = Signal()
        finished = Signal()
        filesRequested = Signal(object)

        def __init__(self, count):
            super().__init__()
            self.session = WorkbenchSession(count)
            self.pages = [SimpleNamespace(results=None, render=lambda: _blank_image()) for _ in range(count)]
            self.applied = []

        def take_next_page(self):
            return self.session.take_next_page()

        def page_request(self, index):
            return self.session.page_request(index)

        def set_stage(self, stage, page):
            self.session.set_stage(stage, page)

        def apply_text_results(self, results, page, image):
            self.pages[page].results = results

        def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
            self.session.states[page].tokens = tokens
            self.applied.append(page)

        def show_error(self, message, page=None):
            pass

    page0_entered = Event()
    release_page0 = Event()

    def fake_analyze(image, results=None, on_stage=None, tokens=None, regions=None,
                     on_results=None, *, cancelled=None, foreground=False, should_yield=None, resume=None):
        if not page0_entered.is_set():
            page0_entered.set()
            release_page0.wait(timeout=5)
        if on_results is not None:
            on_results(())
        return (), ()

    service = table_ctrl._Service(app)
    dialog = MultiPageDialog(10)
    table_ctrl._connect_workbench(dialog)
    try:
        with (patch.object(table_ctrl, "analyze", side_effect=fake_analyze),
              patch.object(table_ctrl, "_service", service)):
            # 第 0 页先占住 worker，随后用户快速连翻 1..9 页。
            dialog.analysisRequested.emit()
            _wait_for(app, page0_entered.is_set, "第 0 页未启动")
            for page in range(1, 10):
                dialog.session.index = page
                dialog.analysisRequested.emit()

            # 队列中不得积压 9 个旧前台页，仅保留最终停下的第 9 页。
            assert [req.page for req in service._fg_queue] == [9]
            assert all(not dialog.session.states[i].queued for i in range(1, 9))

            release_page0.set()
            _wait_for(app, lambda: len(dialog.applied) == 10, "全部 10 页未完成")

        # 第 9 页必须在任何未开始的旧页（1..8）之前完成。
        assert dialog.applied[0] == 0
        assert dialog.applied[1] == 9
    finally:
        release_page0.set()
        dialog.finished.emit()
        service.shutdown()


def test_multi_table_yield_resumes_without_recomputing_first_table():
    app = _app()
    fg_pending = Event()
    slanet_calls = []
    yielded = []
    finished = []

    class RecordingSlanet:
        model_id = "rec"

        def suggest_grid(self, image, *, cancelled=None, foreground=False):
            slanet_calls.append(image.shape[:2])
            if len(slanet_calls) == 1:
                # 第 1 张表完成后触发前台等待，使第 2 张表前发生让路。
                fg_pending.set()
            return GridSpec((0, image.shape[0]), (0, image.shape[1]))

    from table.session import WorkbenchSession
    dialog = SimpleNamespace(session=WorkbenchSession(1))
    tokens = (Token("甲", 0.99, Rect(10, 10, 40, 30)),)
    rects = [QRect(0, 0, 80, 40), QRect(90, 0, 80, 40), QRect(0, 50, 80, 40)]
    request = table_ctrl._Request(
        _blank_image(240, 120), (), dialog, 0,
        tokens=tokens, regions=rects, state=dialog.session.states[0], foreground=False,
    )
    worker = table_ctrl._Worker(fg_pending)
    worker.yielded.connect(yielded.append)
    worker.finished.connect(lambda req, result, err: finished.append((result, err)))

    with patch.object(table_analysis, "SlanetPlus", return_value=RecordingSlanet()):
        worker.run(request)
        app.processEvents()
        assert len(yielded) == 1
        assert len(slanet_calls) == 1
        assert request.resume is not None and len(request.resume.completed_tables) == 1

        # 恢复执行后应从第 2 张表继续，总调用次数严格等于 3（首表零重算）。
        fg_pending.clear()
        worker.run(request)
        app.processEvents()

    assert len(slanet_calls) == 3
    assert len(finished) == 1 and finished[0][1] == ""
    assert len(finished[0][0][1]) == 3


def test_viewing_failed_page_does_not_strand_background_queue_with_other_window():
    # 双窗回归：窗口 A（4 页，第 1 页失败）在窗口 B 占住 worker 且 A 的第 3 页排队时回看失败页 1，
    # 不得误删 A 的后台队列，窗口 B 结束后 A 必须完整跑完其余页（第 2、3、4 页）。
    app = _app()
    from table.session import WorkbenchSession
    from PySide6.QtCore import QObject, Signal

    class StubDialog(QObject):
        analysisRequested = Signal()
        finished = Signal()
        filesRequested = Signal(object)

        def __init__(self, count):
            super().__init__()
            self.session = WorkbenchSession(count)
            self.pages = [SimpleNamespace(results=None, render=lambda: _blank_image()) for _ in range(count)]
            self.applied = []
            self.errors = []

        def take_next_page(self):
            return self.session.take_next_page()

        def page_request(self, index):
            return self.session.page_request(index)

        def set_stage(self, stage, page):
            self.session.set_stage(stage, page)

        def apply_text_results(self, results, page, image):
            self.pages[page].results = results

        def apply_analysis(self, tokens, tables, page=None, *, page_height=0):
            self.session.states[page].tokens = tokens
            self.applied.append(page)

        def show_error(self, message, page=None):
            self.session.states[page].error = message
            self.errors.append(page)

    b_entered = Event()
    release_b = Event()

    def fake_analyze(image, results=None, on_stage=None, tokens=None, regions=None,
                     on_results=None, *, cancelled=None, foreground=False, should_yield=None, resume=None):
        if image.width() == 111:
            b_entered.set()
            release_b.wait(timeout=5)
        if on_results is not None:
            on_results(())
        return (), ()

    service = table_ctrl._Service(app)
    dialog_a = StubDialog(4)
    dialog_b = StubDialog(1)
    dialog_b.pages[0].render = lambda: _blank_image(111, 100)
    table_ctrl._connect_workbench(dialog_a)
    table_ctrl._connect_workbench(dialog_b)
    try:
        with (patch.object(table_ctrl, "analyze", side_effect=fake_analyze),
              patch.object(table_ctrl, "_service", service)):
            # 模拟窗口 A：第 1 页（索引 0）已失败且 queued=True；第 2 页（索引 1）已完成。
            dialog_a.session.states[0].error = "识别失败"
            dialog_a.session.states[0].queued = True
            dialog_a.session.states[1].tokens = ()
            dialog_a.session.states[1].queued = True
            dialog_a.applied.append(1)

            # 窗口 B 占住 worker。
            dialog_b.analysisRequested.emit()
            _wait_for(app, b_entered.is_set, "窗口 B 未启动")

            # 窗口 A 的第 3 页（索引 2）排入后台队列。
            dialog_a.session.states[2].queued = True
            req_a2 = table_ctrl._Request(_blank_image(), None, dialog_a, 2,
                                         state=dialog_a.session.states[2], foreground=False)
            service.requested.emit(req_a2)
            assert [req.page for req in service._bg_queue] == [2]

            # 用户回看失败页 1（索引 0），即使直接触发 analysisRequested 也不得清掉 A 的后台页 2。
            dialog_a.session.index = 0
            dialog_a.analysisRequested.emit()
            assert [req.page for req in service._bg_queue] == [2]
            assert dialog_a.session.states[2].queued is True

            # 释放窗口 B，窗口 A 必须继续跑完第 3、4 页（索引 2、3），总计处理 4/4 页。
            release_b.set()
            _wait_for(app, lambda: dialog_b.session.states[0].analyzed
                      and dialog_a.session.states[2].analyzed
                      and dialog_a.session.states[3].analyzed,
                      "窗口 A 后台队列断链停排")

        assert set(dialog_a.applied) == {1, 2, 3}
        assert dialog_a.session.states[0].error == "识别失败"
        assert all(s.queued for s in dialog_a.session.states)
    finally:
        release_b.set()
        dialog_a.finished.emit()
        dialog_b.finished.emit()
        service.shutdown()
