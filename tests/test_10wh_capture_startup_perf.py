"""10WH PR #6 回归与性能契约测试：4K 长截图提速、TeamsProbe 零 Qt 隔离与协作取消、托盘 PEP 562 惰性导入。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRect

from capture import _accessibility, longshot_engine, teams
from capture.longshot_canvas import StripCanvas
from capture.longshot_engine import Frame, ScrollSequence
from capture.longshot_match import MatchVerdict, _key_offsets, locate_in_history, row_keys
from tests.test_longshot_torture import document, watermark

ROOT = Path(__file__).resolve().parents[1]


def _cooperative_teams_server(pipe):
    """支持 interrupted 的模拟 Teams 无障碍服务（供 spawn 子进程导入）。"""
    from capture._accessibility import _Rect

    class CooperativeProvider:
        control = _Rect(100, 90, 35, 25)
        weak = False
        siblings = (_Rect(100, 90, 35, 25), _Rect(0, 0, 800, 600))
        has_parents = False
        interrupted = staticmethod(lambda: False)

        def warm(self, hwnd, cursor):
            return None

        def hit_path(self, hwnd, x, y):
            if x == 999:
                deadline = time.monotonic() + 0.25
                while time.monotonic() < deadline:
                    if self.interrupted():
                        return []
                    time.sleep(0.002)
                return []
            return [_Rect(100, 90, 35, 25)]

        def ancestors(self, interrupted, first_parent=None):
            return None

        def close(self):
            return None

    provider = CooperativeProvider()
    with patch.object(teams, "_load_accessibility", return_value=lambda: provider):
        teams._serve(pipe)


def _make_4k_page(height: int, width: int = 3840) -> np.ndarray:
    rng = np.random.default_rng(106)
    gray = np.full((height, width), 249, np.uint8)
    words = "Invoice Assets Balance Credit Debit Reference Account Summary Monthly Tax".split()
    y, row_idx = 24, 0
    while y < height - 10:
        for x in range(24, width - 180, 285):
            label = f"{rng.choice(words)} {row_idx:04d}-{int(rng.integers(10000, 999999))}"
            cv2.putText(gray, label, (x + int(rng.integers(24)), y), cv2.FONT_HERSHEY_SIMPLEX,
                        float(rng.choice([0.52, 0.62, 0.72])), 32, 1, cv2.LINE_AA)
            cv2.rectangle(gray, (x, y + 3), (x + int(rng.integers(35, 235)), y + 6), 145, -1)
        y += int(rng.integers(25, 36))
        row_idx += 1
    return gray


# ---------- 1. 4K 长截图提速与零退化不变量 ----------


def test_exact_match_skips_plan_overlay_patches_and_tolerant_keeps_it():
    page = document(75, 960)
    exact_a = cv2.cvtColor(page[:640], cv2.COLOR_GRAY2BGRA)
    exact_b = cv2.cvtColor(page[153:793], cv2.COLOR_GRAY2BGRA)
    with patch.object(longshot_engine, "plan_overlay_patches", wraps=longshot_engine.plan_overlay_patches) as spy:
        seq = ScrollSequence(exact_a)
        res = seq.advance(Frame(exact_b))
        assert res.verdict == MatchVerdict.EXACT and res.delta == 153
        spy.assert_not_called()

    wm = watermark((640, 960), True, 0.25)
    tol_a = cv2.cvtColor(cv2.multiply(page[:640], wm, scale=1 / 255), cv2.COLOR_GRAY2BGRA)
    tol_b = cv2.cvtColor(cv2.multiply(page[153:793], wm, scale=1 / 255), cv2.COLOR_GRAY2BGRA)
    with patch.object(longshot_engine, "plan_overlay_patches", wraps=longshot_engine.plan_overlay_patches) as spy:
        seq = ScrollSequence(tol_a)
        res = seq.advance(Frame(tol_b))
        assert res.verdict == MatchVerdict.TOLERANT and res.delta == 153
        spy.assert_called_once()


def test_render_preview_4k_fast_path_preserves_materialize_pixels():
    h, w, step = 2160, 3840, 340
    gray = _make_4k_page(h + 3 * step, w)
    bgra = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGRA)
    seq = ScrollSequence(bgra[:h])
    for i in range(1, 4):
        res = seq.advance(Frame(bgra[i * step:i * step + h]))
        assert res.verdict == MatchVerdict.EXACT and res.delta == step
        preview = seq.canvas.render_preview(400, 180, 1.5)
        assert not preview.isNull() and preview.width() > 0 and preview.height() > 0
        assert preview.devicePixelRatio() == 1.5

    materialized = seq.canvas.materialize()
    actual = np.frombuffer(materialized.constBits(), np.uint8).reshape(
        materialized.height(), materialized.width(), 4,
    )
    assert np.array_equal(actual, bgra[:h + 3 * step])


def test_locate_in_history_4k_coarse_to_fine_unique_periodic_and_conflict():
    h, w, step = 2160, 3840, 340
    gray = _make_4k_page(h + 5 * step, w)
    wm = watermark((h, w), True, 0.25)

    def wm_frame(pos):
        g = cv2.multiply(gray[pos:pos + h], wm, scale=1 / 255)
        return cv2.cvtColor(g, cv2.COLOR_GRAY2BGRA)

    # 唯一容错命中
    seq = ScrollSequence(wm_frame(0))
    for i in range(1, 6):
        res = seq.advance(Frame(wm_frame(i * step)))
        assert res.verdict == MatchVerdict.TOLERANT
    idx = seq.canvas.history_index()
    probe = wm_frame(2 * step)
    found = locate_in_history(idx, probe)
    assert found.verdict == MatchVerdict.TOLERANT
    assert found.delta == 2 * step - idx.viewport_start

    # 半屏被替换时返回 CONFLICT，不得静默接受
    corrupted = probe.copy()
    corrupted[:h // 2, :, :3] = 249
    conflict = locate_in_history(idx, corrupted)
    assert conflict.verdict == MatchVerdict.CONFLICT

    # 周期重复历史返回 AMBIGUOUS，保持周期零误拼硬不变量
    tile = gray[:h]
    periodic = np.vstack((tile, tile))
    canvas = StripCanvas()
    canvas.seed(cv2.cvtColor(cv2.multiply(periodic[:h], wm, scale=1 / 255), cv2.COLOR_GRAY2BGRA))
    canvas._append(h, 0, cv2.cvtColor(cv2.multiply(periodic[h:2 * h], wm, scale=1 / 255), cv2.COLOR_GRAY2BGRA))
    ambiguous = locate_in_history(canvas.history_index(), wm_frame(0))
    assert ambiguous.verdict == MatchVerdict.AMBIGUOUS


def test_key_offsets_anchor_filter_preserves_exact_and_two_row_duplicates():
    # 大量纯白页边距行 + 末尾 2 行孤立副本：高方差锚点过滤不得漏掉任何真实偏移
    page = np.full((140, 120, 4), 255, np.uint8)
    rng = np.random.default_rng(55)
    page[30:90, 20:100, :3] = rng.integers(0, 250, (60, 80, 3), np.uint8)
    a, b = page[:100].copy(), page[15:115].copy()
    ka, kb = row_keys(a), row_keys(b)
    expected = [d for d in range(1, len(a)) if np.array_equal(ka[d:], kb[:-d])]
    assert list(_key_offsets(ka, kb)) == expected and 15 in expected

    # 孤立 2 行副本 (d = h - 2) 必须仍被提名
    dup = rng.integers(0, 256, (110, 120, 4), np.uint8)
    dup[98:100] = dup[10:12]
    kd_a, kd_b = row_keys(dup[:100]), row_keys(dup[10:])
    assert 98 in list(_key_offsets(kd_a, kd_b))


# ---------- 2. TeamsProbe 零 Qt 隔离与协作取消 ----------


def test_capture_teams_subprocess_imports_no_qt_numpy_cv2():
    code = f"""
import json, sys
sys.path.insert(0, {str(ROOT)!r})
import capture.teams
import capture._accessibility
print(json.dumps({{
    "pyside6": any(m.startswith("PySide6") for m in sys.modules),
    "numpy": "numpy" in sys.modules,
    "cv2": "cv2" in sys.modules,
    "snap": "capture.snap" in sys.modules,
    "modules": len(sys.modules),
}}))
"""
    out = subprocess.check_output([sys.executable, "-c", code], text=True)
    info = json.loads(out.strip())
    assert not info["pyside6"]
    assert not info["numpy"]
    assert not info["cv2"]
    assert not info["snap"]


def test_accessibility_rect_and_wide_index_match_qrect_contract():
    r = _accessibility._Rect(10, 20, 100, 50)
    q = QRect(10, 20, 100, 50)
    assert r.getRect() == q.getRect()
    assert r.getCoords() == q.getCoords()
    assert r.width() == q.width() and r.height() == q.height()
    assert r.contains(10, 20) and r.contains(109, 69)
    assert not r.contains(110, 20) and not r.contains(10, 70)
    assert r.contains(_accessibility._Rect(20, 30, 10, 10))
    assert not r.contains(_accessibility._Rect(5, 30, 10, 10))
    assert _accessibility._Rect(0, 0, 0, 10).isEmpty()
    assert _accessibility._same_box(r, _accessibility._Rect(11, 19, 100, 50))

    idx = _accessibility._WideIndex([r, _accessibility._Rect(200, 200, 40, 40), _accessibility._Rect(0, 0, 0, 0)])
    assert idx.indices(50, 40) == [0]
    assert idx.indices(210, 210) == [1]
    assert idx.indices(5, 5) == []


def test_teams_probe_cooperative_cancel_reuses_process_and_restores_qrect(monkeypatch):
    monkeypatch.setattr(teams, "_serve", _cooperative_teams_server)
    stopped = threading.Event()
    probe = teams.TeamsProbe(stopped.is_set)
    try:
        rects = probe.hit_path(1, 10, 10)
        assert rects == [QRect(100, 90, 35, 25)]
        assert isinstance(rects[0], QRect) and isinstance(probe.control, QRect)
        assert probe.siblings == (QRect(100, 90, 35, 25), QRect(0, 0, 800, 600))
        pid = probe._process.pid

        for _ in range(3):
            stopped.clear()
            trigger = threading.Timer(0.01, stopped.set)
            trigger.start()
            try:
                assert probe.hit_path(1, 999, 10) == []
            finally:
                trigger.cancel()
                trigger.join()
            stopped.clear()
            # 协作取消后不杀进程，且过期回包不会污染下一次命中结果。
            assert probe._process is not None and probe._process.pid == pid
            assert probe.hit_path(1, 10, 10) == [QRect(100, 90, 35, 25)]
    finally:
        probe.close()


# ---------- 3. 托盘冷启 PEP 562 惰性导入 ----------


@pytest.mark.parametrize("entry_module", ["main", "document_main"])
def test_entry_import_skips_heavy_runtime_modules(entry_module):
    code = f"""
import json, sys
sys.path.insert(0, {str(ROOT)!r})
import {entry_module}
from settings import VERSION
print(json.dumps({{
    "version": VERSION,
    "numpy": "numpy" in sys.modules,
    "cv2": "cv2" in sys.modules,
    "qtquick": any(m.startswith(("PySide6.QtQuick", "PySide6.QtQml")) for m in sys.modules),
    "settings_dialog": "settings.dialog" in sys.modules,
    "annotate_window": "annotate.window" in sys.modules,
    "ocr_engine": "ocr.engine" in sys.modules,
    "pin": "pin" in sys.modules,
    "record_flow": "record.flow" in sys.modules,
    "longshot": "capture.longshot" in sys.modules,
}}))
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    out = subprocess.check_output([sys.executable, "-c", code], text=True, env=env)
    info = json.loads(out.strip())
    assert info["version"] == "0.5.4"
    for key in ("numpy", "cv2", "qtquick", "settings_dialog", "annotate_window",
                "ocr_engine", "pin", "record_flow", "longshot"):
        assert not info[key], f"{entry_module} eagerly imported {key}"


def test_pep562_submodules_stay_lazy_and_all_exports_resolve():
    code = f"""
import json, sys
sys.path.insert(0, {str(ROOT)!r})
import ocr.stamps
from tray import HOTKEY_DEFAULTS, parse_hotkey
from settings import VERSION
before = {{
    "stamps_numpy": "numpy" in sys.modules,
    "stamps_cv2": "cv2" in sys.modules,
    "tray_tray": "tray.tray" in sys.modules,
    "settings_dialog": "settings.dialog" in sys.modules,
    "version": VERSION,
    "has_hotkeys": bool(HOTKEY_DEFAULTS) and callable(parse_hotkey),
}}
import annotate, capture, ocr, record, settings, tray
for pkg in (annotate, capture, ocr, record, settings, tray):
    assert set(pkg.__all__).issubset(set(dir(pkg)))
    for sym in pkg.__all__:
        getattr(pkg, sym)
print(json.dumps(before))
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    out = subprocess.check_output([sys.executable, "-c", code], text=True, env=env)
    info = json.loads(out.strip())
    assert info["version"] == "0.5.4" and info["has_hotkeys"]
    assert not info["stamps_numpy"] and not info["stamps_cv2"]
    assert not info["tray_tray"] and not info["settings_dialog"]


def test_main_restore_and_save_pins_skip_pin_import_without_session(tmp_path):
    code = f"""
import json, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(ROOT)!r})
import main
empty = Path({str(tmp_path)!r})
with patch.object(main, "data_directory", return_value=empty):
    assert main.restore_pins() is True
    assert main.save_pins() is True
print(json.dumps({{"pin_loaded": "pin" in sys.modules}}))
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    out = subprocess.check_output([sys.executable, "-c", code], text=True, env=env)
    assert not json.loads(out.strip())["pin_loaded"]
