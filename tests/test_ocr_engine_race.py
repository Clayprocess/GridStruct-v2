"""OCR 引擎锁竞态与取消检查回归测试。"""

from threading import Event, Lock, Thread
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtGui import QImage

from ocr.engine import OCREngine, _PriorityGate
from table.slanet import SlanetPlus, TableStructureError


def _isolated_engine():
    engine = object.__new__(OCREngine)
    engine._engine = None
    engine._lock = _PriorityGate()
    return engine


def _sample_image(width=100, height=40):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(0xFFFFFF)
    return image


def test_cancelled_request_skips_ensure_after_waiting_for_lock():
    engine = _isolated_engine()
    entered_ensure = Event()
    release_bg = Event()
    ensure_calls = 0
    stages = []

    def fake_ensure():
        nonlocal ensure_calls
        ensure_calls += 1
        entered_ensure.set()
        release_bg.wait(timeout=5)
        engine._engine = lambda arr, **kw: SimpleNamespace(boxes=None, txts=[], scores=[])

    engine._ensure = fake_ensure
    bg_result = []
    bg = Thread(target=lambda: bg_result.append(engine.recognize_image(_sample_image())))
    bg.start()
    assert entered_ensure.wait(timeout=5)

    cancelled = Event()
    fg_result = []
    fg = Thread(target=lambda: fg_result.append(
        engine.recognize_image(_sample_image(), on_stage=stages.append, cancelled=cancelled)
    ))
    fg.start()
    # 请求在等锁期间被取消；释放后台线程后不得再次调用 _ensure 或发出加载阶段。
    cancelled.set()
    release_bg.set()
    bg.join(timeout=5)
    fg.join(timeout=5)
    assert not bg.is_alive() and not fg.is_alive()
    assert fg_result == [[]]
    assert ensure_calls == 1
    assert stages == []


def test_cancelled_recognize_lines_skips_ensure():
    engine = _isolated_engine()
    ensure_called = False

    def fail_ensure():
        nonlocal ensure_called
        ensure_called = True
        raise AssertionError("已取消请求不应触发 _ensure()")

    engine._ensure = fail_ensure
    cancelled = Event()
    cancelled.set()
    assert engine.recognize_lines([np.zeros((10, 10, 3), dtype=np.uint8)], cancelled=cancelled) == ()
    assert not ensure_called


def test_isolated_mock_not_overwritten_by_concurrent_singleton_ensure():
    singleton = _isolated_engine()
    isolated = _isolated_engine()
    entered = Event()
    release = Event()

    def slow_ensure():
        entered.set()
        release.wait(timeout=5)
        singleton._engine = lambda arr, **kw: SimpleNamespace(boxes=None, txts=[], scores=[])

    singleton._ensure = slow_ensure
    bg = Thread(target=lambda: singleton.recognize_image(_sample_image()))
    bg.start()
    assert entered.wait(timeout=5)

    isolated._engine = lambda arr, **kw: SimpleNamespace(
        boxes=np.array([[[0, 0], [20, 0], [20, 10], [0, 10]]]),
        txts=["hello"],
        scores=np.array([0.95]),
    )
    try:
        result = isolated.recognize_image(_sample_image())
        assert len(result) == 1 and result[0].text == "hello"
    finally:
        release.set()
        bg.join(timeout=5)


def test_slanet_suggest_grid_respects_cancelled():
    model = object.__new__(SlanetPlus)
    model._session = None
    model._lock = Lock()
    cancelled = Event()
    cancelled.set()
    with pytest.raises(TableStructureError, match="已取消"):
        model.suggest_grid(np.zeros((40, 40, 3), dtype=np.uint8), cancelled=cancelled)
