"""跨视图计算复用与 6 类缓存失效确定性门禁（离线计数桩，零真实模型依赖）。"""

from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QRect, QSettings, SIGNAL, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

from annotate import AnnotationWindow
from ocr import OCREngine, OCRResult, OCRState, controller as ocr_controller
from styles import apply_theme, tokens as T
from table import (
    TableDialog,
    analysis,
    build_page_layout,
    controller as table_controller,
    open_table,
)
from table.document_reference import DocumentReference
from table.document_view import DocumentPane
from table.model import GridSpec
from table.pages import ImagePage
from table.reference import TableReference, TextReference
from table.review import TableReview
from tools.check_recognition_workbench import flush, wait


def _plain_text_sample():
    image = QImage(640, 240, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    results = [
        OCRResult(QRect(30, 30, 360, 24), "First summary paragraph", 0.99, item_id="p1"),
        OCRResult(QRect(30, 90, 360, 24), "Second detail paragraph", 0.99, item_id="p2"),
    ]
    return image, results


def _ruled_table_sample():
    image = QImage(560, 280, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    rows = [
        ("Item name", "Amount"),
        ("Blue tiles", "100"),
        ("Green tiles", "200"),
    ]
    results = [OCRResult(QRect(30, 12, 320, 24), "Quarterly report header", 0.99, item_id="hdr")]
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                x, y = 30 + c * 220, 60 + r * 52
                painter.drawRect(x, y, 220, 52)
                results.append(OCRResult(QRect(x + 12, y + 14, 150, 22), text, 0.99, item_id=f"c{r}{c}"))
    results.append(OCRResult(QRect(30, 232, 320, 24), "Closing summary note", 0.99, item_id="ftr"))
    return image, results


def _wait_dialog_analyzed(app, dialog, page=0, timeout=5.0):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        state = dialog.session.states[page]
        if state.analyzed or state.error:
            return state
        sleep(0.005)
    raise AssertionError("等待工作台分析完成超时")


def _wait_service_idle(app, service, timeout=5.0):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if service.active is None and not service._fg_queue and not service._bg_queue:
            return
        sleep(0.005)
    raise AssertionError("等待后台服务空闲超时")


def _wait_ref_done(app, panel, timeout=5.0):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if panel.task is None and not panel._stream._timer.isActive():
            return
        sleep(0.005)
    raise AssertionError("等待译文任务完成超时")


@pytest.fixture
def env(qapp, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    monkeypatch.setattr("settings.get_settings", lambda: settings)
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    apply_theme(qapp, "light")

    ocr_svc = ocr_controller._Service(qapp)
    table_svc = table_controller._Service(qapp)
    monkeypatch.setattr(ocr_controller, "_get_service", lambda: ocr_svc)
    monkeypatch.setattr(table_controller, "_service", table_svc)
    # 测试结束时确保不会遗留跨用例窗口引用。
    created = []
    monkeypatch.setattr(table_controller, "_documents", set())

    def track(dialog):
        created.append(dialog)
        return dialog

    try:
        yield qapp, ocr_svc, table_svc, track
    finally:
        for dialog in list(created):
            try:
                dialog.close()
                dialog.deleteLater()
            except RuntimeError:
                pass
        flush(qapp)
        table_svc.shutdown()
        ocr_svc.shutdown()
        flush(qapp)


def _fake_slanet(counter):
    def suggest_grid(self, pixels, **_kw):
        counter["slanet"] += 1
        return GridSpec((0, pixels.shape[0]), (0, pixels.shape[1]))
    return suggest_grid


def test_path1_capture_completed_to_workbench_reuses_ocr(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    image, raw = _plain_text_sample()
    counts = {"ocr": 0, "slanet": 0}

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        return list(raw)

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))

    window = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    window.show()
    window.trigger_action("ocr")
    wait(qapp, lambda: not window._ocr.running, "O 识别未完成")
    assert window._ocr.state is OCRState.COMPLETED
    assert counts["ocr"] == 1

    window.trigger_action("table")
    dialog = track(next(iter(table_controller._documents)))
    state = _wait_dialog_analyzed(qapp, dialog)
    _wait_service_idle(qapp, table_svc)
    assert state.analyzed and dialog.mode == "text"
    assert counts == {"ocr": 1, "slanet": 0}


def test_path1_capture_in_progress_to_workbench_relays_ocr(env, monkeypatch):
    qapp, ocr_svc, table_svc, track = env
    image, raw = _plain_text_sample()
    counts = {"ocr": 0, "slanet": 0, "prepare": 0}
    entered = Event()
    release = Event()

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        if on_stage:
            on_stage("recognizing")
        entered.set()
        release.wait(timeout=5)
        return list(raw)

    def fake_prepare(img, results, cancelled):
        counts["prepare"] += 1
        return None

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))
    monkeypatch.setattr("annotate.ocr_card.prepare_capture", fake_prepare)

    window = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    window.show()
    window.trigger_action("ocr")
    assert entered.wait(timeout=5), "OCR 后台未启动"
    assert window._ocr.running

    # O 尚在运行时按 T 转入工作台：接力同一个请求，不另起第二次 OCR。
    QTest.keyClick(window._canvas, Qt.Key_T)
    dialog = track(next(iter(table_controller._documents)))
    assert dialog.session.states[0].queued
    assert not dialog.session.states[0].analyzed
    assert not window.isVisible()

    release.set()
    state = _wait_dialog_analyzed(qapp, dialog)
    _wait_service_idle(qapp, ocr_svc)
    _wait_service_idle(qapp, table_svc)
    assert state.analyzed and not state.error
    assert state.fallback_deferred
    assert counts["ocr"] == 1
    assert counts["slanet"] == 0
    assert counts["prepare"] == 0
    assert "First summary paragraph" in dialog.text_pane._document.text()


def test_path1_capture_in_progress_failure_and_cancel_cleanup(env, monkeypatch):
    qapp, ocr_svc, table_svc, track = env
    image, _ = _plain_text_sample()

    # 子场景 A：接力中的 OCR 失败 -> 工作台干净进入可重试错误态，不悬挂。
    entered_a = Event()
    release_a = Event()

    def failing_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        entered_a.set()
        release_a.wait(timeout=5)
        raise RuntimeError("模拟 OCR 崩溃")

    monkeypatch.setattr(OCREngine, "recognize_image", failing_ocr)
    win_a = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    win_a.show()
    win_a.trigger_action("ocr")
    assert entered_a.wait(timeout=5)
    win_a.trigger_action("table")
    dialog_a = track(next(iter(table_controller._documents)))
    release_a.set()
    state_a = _wait_dialog_analyzed(qapp, dialog_a)
    _wait_service_idle(qapp, ocr_svc)
    assert state_a.error and not state_a.queued and not state_a.analyzed
    dialog_a.close()
    flush(qapp)

    # 子场景 B：接力期间关闭工作台 -> 取消原请求，不悬挂不泄漏回调。
    entered_b = Event()
    release_b = Event()

    def slow_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        entered_b.set()
        release_b.wait(timeout=5)
        return []

    monkeypatch.setattr(OCREngine, "recognize_image", slow_ocr)
    win_b = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    win_b.show()
    win_b.trigger_action("ocr")
    assert entered_b.wait(timeout=5)
    sig = SIGNAL("finished(PyObject,PyObject,QString)")
    before_receivers = ocr_svc.receivers(sig)
    pending = win_b._ocr.detach_pending(QPixmap.fromImage(image))
    assert pending is not None
    dialog_b = track(open_table(image, pending_ocr=pending))
    assert ocr_svc.receivers(sig) == before_receivers + 1
    dialog_b.close()
    flush(qapp)
    assert pending[1].cancelled.is_set()
    assert ocr_svc.receivers(sig) == before_receivers
    release_b.set()
    _wait_service_idle(qapp, ocr_svc)
    _wait_service_idle(qapp, table_svc)
    win_b.close()
    flush(qapp)

    # 子场景 C：原图已变更时 detach_pending 必须拒绝交接，避免脏读旧识别。
    win_c = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    entered_c = Event()
    release_c = Event()

    def slow_c(self, img, on_stage=None, *, cancelled=None, foreground=True):
        entered_c.set()
        release_c.wait(timeout=5)
        return []

    monkeypatch.setattr(OCREngine, "recognize_image", slow_c)
    win_c.show()
    win_c.trigger_action("ocr")
    assert entered_c.wait(timeout=5)
    modified = image.copy()
    modified.setPixelColor(0, 0, QColor(0, 0, 0))
    assert win_c._ocr.detach_pending(QPixmap.fromImage(modified)) is None
    release_c.set()
    win_c.close()
    _wait_service_idle(qapp, ocr_svc)

    # 子场景 D：接力期间旋转页面 -> 取消旧接力请求并干净断开回调。
    entered_d = Event()
    release_d = Event()

    def slow_d(self, img, on_stage=None, *, cancelled=None, foreground=True):
        entered_d.set()
        release_d.wait(timeout=5)
        return []

    monkeypatch.setattr(OCREngine, "recognize_image", slow_d)
    win_d = AnnotationWindow(QPixmap.fromImage(image), QPoint(10, 10))
    win_d.show()
    win_d.trigger_action("ocr")
    assert entered_d.wait(timeout=5)
    before_d = ocr_svc.receivers(sig)
    pending_d = win_d._ocr.detach_pending(QPixmap.fromImage(image))
    assert pending_d is not None
    dialog_d = track(open_table(image, pending_ocr=pending_d))
    assert ocr_svc.receivers(sig) == before_d + 1
    dialog_d.transform_page(90)
    assert pending_d[1].cancelled.is_set()
    assert ocr_svc.receivers(sig) == before_d
    release_d.set()
    _wait_service_idle(qapp, ocr_svc)
    _wait_service_idle(qapp, table_svc)
    dialog_d.close()
    win_d.close()
    flush(qapp)


def test_path1_plain_text_skips_fallback_slanet_then_runs_on_table_mode(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    image, raw = _plain_text_sample()
    counts = {"ocr": 0, "slanet": 0}

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        return list(raw)

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))

    dialog = track(open_table(image, raw))
    state = _wait_dialog_analyzed(qapp, dialog)
    _wait_service_idle(qapp, table_svc)
    assert dialog.mode == "text"
    assert state.analyzed and state.fallback_deferred and not state.tables
    assert counts == {"ocr": 0, "slanet": 0}

    # 切入表格模式：按需跑 fallback SLANet，但绝不重复 OCR。
    dialog.set_mode("table")
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        if state.tables and not state.fallback_deferred:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    assert len(state.tables) == 1 and state.tables[0].review is not None
    assert not state.fallback_deferred
    assert counts == {"ocr": 0, "slanet": 1}
    # 切入表格模式后查看/编辑能力完整。
    dialog._review.edit(0, 0, "Edited cell")
    assert dialog._review.document.cell(0, 0).text == "Edited cell"


def test_path2_and_path3_reuse_ocr_slanet_and_layout(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    image, raw = _ruled_table_sample()
    counts = {"ocr": 0, "slanet": 0, "layout": 0}

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        return list(raw)

    real_build_layout = build_page_layout

    def counted_layout(*args, **kwargs):
        counts["layout"] += 1
        return real_build_layout(*args, **kwargs)

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))
    monkeypatch.setattr("table.dialog.build_page_layout", counted_layout)

    dialog = track(open_table(image, raw))
    state = _wait_dialog_analyzed(qapp, dialog)
    _wait_service_idle(qapp, table_svc)
    assert state.analyzed and state.tables and not state.fallback_deferred
    assert isinstance(dialog.text_pane, DocumentPane)
    assert counts["ocr"] == 0 and counts["layout"] == 1

    # Path 2：无编辑的 文档↔表格 切换：OCR=0, SLANet=0, build_page_layout=0。
    counts["slanet"] = 0
    counts["layout"] = 0
    dialog.set_mode("table")
    flush(qapp)
    dialog.set_mode("text")
    flush(qapp)
    assert counts == {"ocr": 0, "slanet": 0, "layout": 0}

    # Path 3：拖网格线不重跑 OCR/SLANet。
    dialog.set_mode("table")
    flush(qapp)
    grid = dialog._review.document.grid
    new_v = (grid.vertical_lines[0], grid.vertical_lines[1] + 5, grid.vertical_lines[-1])
    dialog._grid_changed(GridSpec(grid.horizontal_lines, new_v), True)
    assert counts["ocr"] == 0 and counts["slanet"] == 0

    # 改过网格后回文档模式，build_page_layout 精准失效重建 1 次；再往返一次恢复 0 次。
    dialog.set_mode("text")
    flush(qapp)
    assert counts["layout"] == 1
    counts["layout"] = 0
    dialog.set_mode("table")
    flush(qapp)
    dialog.set_mode("text")
    flush(qapp)
    assert counts["layout"] == 0

    # Path 3：改表外框重算复用整页 state.tokens，OCR=0。
    dialog.set_mode("table")
    flush(qapp)
    rect = state.tables[0].rect
    resized = QRect(rect.left, rect.top, max(80, rect.width - 10), rect.height)
    dialog._apply_regions([(resized, 0)])
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        if state.regions is None and state.tables[0].review is not None:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    assert counts["ocr"] == 0


def test_path4_and_invalidation_6_translation_cache_across_views(env, monkeypatch):
    qapp, _ocr_svc, _table_svc, track = env
    image, raw = _ruled_table_sample()
    mapping = {
        "Quarterly report header": "季度报告标题",
        "Item name": "项目名称",
        "Amount": "金额",
        "Blue tiles": "蓝色砖",
        "Green tiles": "绿色砖",
        "Closing summary note": "结语说明",
    }
    calls = []

    def fake_translate(self, text, source, target, cancel, *, on_delta=None, on_stage=None):
        calls.append((source, target, text))
        result = mapping.get(text, f"[{source}->{target}]{text}")
        if on_delta:
            on_delta(result)
        return result

    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("translation.TranslationClient.translate", fake_translate)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet({"slanet": 0}))

    dialog = track(TableDialog([ImagePage(image, raw), ImagePage(image, raw)]))
    dialog.show()
    tokens = analysis.tokens_from_results(raw, image)
    _, tables = analysis.analyze(image, raw, tokens=tokens)
    dialog.apply_analysis(tokens, tables, page=0, page_height=image.height())
    dialog.apply_analysis(tokens, tables, page=1, page_height=image.height())
    flush(qapp)

    # 1) 文档模式首次翻译：2 段 + 4 个可译单元格（含单词表头 Amount）。
    dialog.translate()
    panel = dialog.space.panel
    assert isinstance(panel, DocumentReference)
    _wait_ref_done(qapp, panel)
    assert [c[2] for c in calls] == list(mapping)
    assert not hasattr(dialog.text_pane, "cache")

    # 2) 关/开译文栏 -> 0 次重复翻译
    dialog.space.dismiss()
    calls.clear()
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == []

    # 3) 翻到第 2 页再翻回第 1 页开译文 -> 0 次重复翻译
    dialog.show_page(1)
    flush(qapp)
    dialog.show_page(0)
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == []

    # 4) 切表格模式开 TableReference -> 跨模式 100% 命中，0 次重复翻译
    dialog.set_mode("table")
    flush(qapp)
    dialog.translate()
    table_panel = dialog.space.panel
    assert isinstance(table_panel, TableReference)
    _wait_ref_done(qapp, table_panel)
    assert calls == []
    assert table_panel.output.entries[0].text() == "项目名称"
    assert table_panel.output.entries[1].text() == "金额"

    # 表格模式关/开译文与翻页回看 -> 0 次重复翻译
    dialog.space.dismiss()
    dialog.show_page(1)
    dialog.show_page(0)
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == []

    # 5) 失效条件 ⑥：重建/移除 DocumentPane（模拟增删行列或改框重建面板）不误清未改段落译文缓存
    dialog.set_mode("text")
    flush(qapp)
    old_pane = dialog.text_pane
    dialog._remove_pane()
    dialog._show_text_page()
    flush(qapp)
    assert dialog.text_pane is not old_pane
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == []

    # 6) TextReference 与 DocumentReference/TableReference 共享同一会话级缓存
    text_dialog = track(TableDialog([ImagePage(image, raw)]))
    text_dialog.session.translation_cache = dialog.session.translation_cache
    text_dialog.show()
    text_dialog.apply_text_results(raw, 0, image)
    text_dialog.text_pane._text.setPlainText("Quarterly report header\n\nClosing summary note")
    flush(qapp)
    text_dialog.translate()
    text_panel = text_dialog.space.panel
    assert isinstance(text_panel, TextReference)
    _wait_ref_done(qapp, text_panel)
    assert calls == []
    assert "季度报告标题" in text_panel.output.toPlainText()
    assert "结语说明" in text_panel.output.toPlainText()
    text_dialog.space.dismiss()
    text_dialog.translate()
    _wait_ref_done(qapp, text_dialog.space.panel)
    assert calls == []


def test_invalidation_rules_1_to_5(env, monkeypatch):
    qapp, _ocr_svc, _table_svc, track = env
    image, raw = _ruled_table_sample()
    page = ImagePage(image, raw)
    tokens = analysis.tokens_from_results(raw, image)
    grid = GridSpec((0, 80, 160), (0, 200, 400))
    review = TableReview(tokens[:2], grid, origin=(20, 50))
    layout = build_page_layout(page, image.size().toTuple(), tokens, [review],
                               engine_id="eng-v1", model_id="slanet-v1")
    assert layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")

    # ① 旋转 / 纠偏 / 彩章过滤
    page.rotation = 90
    assert not layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")
    page.rotation = 0
    page.correction = 1.5
    assert not layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")
    page.correction = 0.0
    page.stamp_removal = True
    assert not layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")
    page.stamp_removal = False
    assert layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")

    # ② 重试/重识别产生新 item_id 证据 -> PageLayout 失效
    new_raw = tuple(OCRResult(r.box, r.text, r.score, item_id=f"new-{i}") for i, r in enumerate(raw))
    page.results = new_raw
    assert not layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v1")
    page.results = raw

    # ③ OCR 引擎 / 结构模型指纹变更 -> PageLayout 失效
    assert not layout.is_current(page, [review], engine_id="eng-v2", model_id="slanet-v1")
    assert not layout.is_current(page, [review], engine_id="eng-v1", model_id="slanet-v2")

    # ④ & ⑤ & ③(翻译包版本)：精确失效单格、单段、方向与包版本
    calls = []

    def fake_translate(self, text, source, target, cancel, *, on_delta=None, on_stage=None):
        calls.append((source, target, text))
        result = f"{source}>{target}:{text}"
        if on_delta:
            on_delta(result)
        return result

    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("translation.TranslationClient.translate", fake_translate)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet({"slanet": 0}))

    dialog = track(TableDialog([ImagePage(image, raw)]))
    dialog.show()
    _, tables = analysis.analyze(image, raw, tokens=tokens)
    dialog.apply_analysis(tokens, tables, page=0, page_height=image.height(),
                          engine_id="eng-v1", model_id="slanet-v1")
    flush(qapp)

    # _page_layout 在 engine_id / model_id 变化时必须绕过短路重建。
    rebuilds = []
    real_build = build_page_layout
    with patch("table.dialog.build_page_layout", side_effect=lambda *a, **k: (rebuilds.append(1), real_build(*a, **k))[1]):
        dialog._show_text_page()
        assert rebuilds == []
        dialog.session.states[0].model_id = "slanet-v2"
        dialog._show_text_page()
        assert rebuilds == [1]

    # ③ 翻译包版本变更 -> 全部失效重译
    dialog.set_mode("table")
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    expected = ["Item name", "Amount", "Blue tiles", "Green tiles"]
    assert [c[2] for c in calls] == expected

    calls.clear()
    with patch("translation.PACKAGE_ID", "pkg-v999"):
        dialog.space.dismiss()
        dialog.translate()
        _wait_ref_done(qapp, dialog.space.panel)
        assert [c[2] for c in calls] == expected

    # ④ 人工改单格 -> 仅失效改动格，其余 3 格仍 100% 命中
    calls.clear()
    dialog.space.dismiss()
    dialog._review.edit(1, 0, "Yellow tiles")
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert [c[2] for c in calls] == ["Yellow tiles"]

    # ⑤ 切换目标语种/翻译方向 -> 精确失效重译
    calls.clear()
    dialog.space.panel.direction.set_current_value(("zh", "en"))
    _wait_ref_done(qapp, dialog.space.panel)
    assert [c[2] for c in calls] == ["Item name", "Amount", "Yellow tiles", "Green tiles"]
    assert all(c[:2] == ("zh", "en") for c in calls)

    # ④ 纯文模式手工改单段 -> 仅失效改动段，其余仍命中
    calls.clear()
    text_dialog = track(TableDialog([ImagePage(image, raw)]))
    text_dialog.show()
    text_dialog.apply_text_results(raw, 0, image)
    text_dialog.text_pane._text.setPlainText("Alpha paragraph\n\nBeta paragraph")
    flush(qapp)
    text_dialog.translate()
    _wait_ref_done(qapp, text_dialog.space.panel)
    assert len(calls) == 2

    calls.clear()
    text_dialog.space.dismiss()
    text_dialog.text_pane._text.setPlainText("Alpha paragraph\n\nGamma paragraph")
    flush(qapp)
    text_dialog.translate()
    _wait_ref_done(qapp, text_dialog.space.panel)
    assert [c[2] for c in calls] == ["Gamma paragraph"]
    assert "en>zh:Alpha paragraph" in text_dialog.space.panel.output.toPlainText()
    assert "en>zh:Gamma paragraph" in text_dialog.space.panel.output.toPlainText()

    # ⑤ 纯文模式切换方向 -> 精确失效重译
    calls.clear()
    text_dialog.space.panel.direction.set_current_value(("zh", "en"))
    _wait_ref_done(qapp, text_dialog.space.panel)
    assert len(calls) == 2 and all(c[:2] == ("zh", "en") for c in calls)


def test_p1_multipage_deferred_fallback_flip_and_xlsx_export(env, tmp_path, monkeypatch):
    import zipfile
    from table import export as table_export
    from table.export_plan import ExportPlan

    qapp, _ocr_svc, table_svc, track = env
    image1, _ = _plain_text_sample()
    image2, _ = _plain_text_sample()
    raw1 = [OCRResult(QRect(30, 30, 360, 24), "PAGE_ONE_ALPHA", 0.99, item_id="a1")]
    raw2 = [OCRResult(QRect(30, 30, 360, 24), "PAGE_TWO_BETA", 0.99, item_id="b1")]
    counts = {"ocr": 0, "slanet": 0}

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        return []

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))

    dialog = track(TableDialog([ImagePage(image1, raw1), ImagePage(image2, raw2)]))
    table_controller._connect_workbench(dialog)
    dialog.show()
    _wait_dialog_analyzed(qapp, dialog, page=0)
    _wait_dialog_analyzed(qapp, dialog, page=1)
    _wait_service_idle(qapp, table_svc)
    assert counts == {"ocr": 0, "slanet": 0}
    assert all(s.fallback_deferred for s in dialog.session.states)

    # 文档/Word 导出不依赖 fallback 表，可直接视为已完成。
    word_plan = ExportPlan.evaluate(dialog.session.states)
    assert word_plan.completed == (0, 1) and not word_plan.waiting

    # 表格导出要求延迟 fallback 页必须先补跑，否则处于 waiting，绝不静默漏页。
    table_plan_before = ExportPlan.evaluate(dialog.session.states, require_tables=True)
    assert table_plan_before.waiting == (0, 1) and not table_plan_before.completed

    # 切入表格模式并立即翻到第 2 页：两页都必须补跑 SLANet（0 重复 OCR）。
    dialog.set_mode("table")
    dialog.show_page(1)
    plan_during = ExportPlan.evaluate(dialog.session.states, require_tables=True)
    assert plan_during.waiting  # 在途期间仍不得标为已完成漏页。
    _wait_service_idle(qapp, table_svc)

    assert counts == {"ocr": 0, "slanet": 2}
    assert all(not s.fallback_deferred and len(s.tables) == 1 for s in dialog.session.states)
    plan_after = ExportPlan.evaluate(dialog.session.states, require_tables=True)
    assert plan_after.completed == (0, 1) and plan_after.table_pages == (0, 1) and not plan_after.waiting

    # 真实导出 XLSX 并解包核对两页内容都在。
    xlsx = tmp_path / "merged.xlsx"
    sheets = [(name, doc) for name, doc, _members in dialog._sheets(plan_after.table_pages)]
    assert len(sheets) == 2
    table_export.save(sheets, str(xlsx))
    with zipfile.ZipFile(xlsx) as zf:
        xml = "\n".join(zf.read(name).decode("utf-8", "ignore") for name in zf.namelist() if name.endswith(".xml"))
    assert "PAGE_ONE_ALPHA" in xml and "PAGE_TWO_BETA" in xml


def test_p1_ocr_in_progress_switch_to_table_completes_with_fallback(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    image, raw = _plain_text_sample()
    counts = {"ocr": 0, "slanet": 0}
    entered = Event()
    release = Event()

    def slow_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        entered.set()
        release.wait(timeout=5)
        return list(raw)

    monkeypatch.setattr(OCREngine, "recognize_image", slow_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))

    dialog = track(open_table(image, None))
    assert dialog.mode == "text"
    assert entered.wait(timeout=5), "OCR 后台未启动"

    # OCR 仍在途时切到表格模式：完成后不得停在 0 表，必须自动补跑 fallback SLANet（0 重复 OCR）。
    dialog.set_mode("table")
    release.set()
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        state = dialog.session.states[0]
        if state.analyzed and not state.fallback_deferred and state.tables:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    state = dialog.session.states[0]
    assert state.analyzed and not state.fallback_deferred
    assert len(state.tables) == 1 and state.tables[0].review is not None
    assert counts == {"ocr": 1, "slanet": 1}


def test_p1_text_reference_mixed_cjk_latin_auto_direction_cache_isolation(env, monkeypatch):
    qapp, _ocr_svc, _table_svc, track = env
    image, raw = _plain_text_sample()
    calls = []

    def fake_translate(self, text, source, target, cancel, *, on_delta=None, on_stage=None):
        calls.append((source, target, text))
        result = f"{source}->{target}:{text}"
        if on_delta:
            on_delta(result)
        return result

    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("translation.TranslationClient.translate", fake_translate)

    dialog = track(TableDialog([ImagePage(image, raw)]))
    dialog.show()
    dialog.apply_text_results(raw, 0, image)
    dialog.text_pane._text.setPlainText("Alpha paragraph\n中文段落")
    flush(qapp)

    # 自动模式下混合中英整任务按 zh->en 提交，两行缓存键必须同为 zh->en。
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == [("zh", "en", "Alpha paragraph"), ("zh", "en", "中文段落")]

    # 删除中文段后自动模式变为 en->zh，绝不能命中 zh->en 的旧译文。
    calls.clear()
    dialog.space.dismiss()
    dialog.text_pane._text.setPlainText("Alpha paragraph")
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == [("en", "zh", "Alpha paragraph")]
    assert dialog.space.panel.output.toPlainText() == "en->zh:Alpha paragraph"

    # 恢复混合中英文本时应直接命中先前的 zh->en 缓存（0 次调用）。
    calls.clear()
    dialog.space.dismiss()
    dialog.text_pane._text.setPlainText("Alpha paragraph\n中文段落")
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == []
    assert dialog.space.panel.output.toPlainText() == "zh->en:Alpha paragraph\nzh->en:中文段落"


def test_p1_text_reference_partial_cache_hit_preserves_numeric_warning(env, monkeypatch):
    qapp, _ocr_svc, _table_svc, track = env
    image, raw = _plain_text_sample()
    mapping = {
        "Total 100": "Total 999",
        "First note": "第一条",
        "Second note": "第二条",
    }
    calls = []

    def fake_translate(self, text, source, target, cancel, *, on_delta=None, on_stage=None):
        calls.append(text)
        result = mapping[text]
        if on_delta:
            on_delta(result)
        return result

    monkeypatch.setattr("translation.is_installed", lambda: True)
    monkeypatch.setattr("translation.TranslationClient.translate", fake_translate)

    dialog = track(TableDialog([ImagePage(image, raw)]))
    dialog.show()
    dialog.apply_text_results(raw, 0, image)
    dialog.text_pane._text.setPlainText("Total 100\n\nFirst note")
    flush(qapp)

    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == ["Total 100", "First note"]
    assert "数字" in dialog.space.panel.status.text()

    # 仅改第二段：第一段命中缓存且合并后必须保留数字核对警示。
    calls.clear()
    dialog.space.dismiss()
    dialog.text_pane._text.setPlainText("Total 100\n\nSecond note")
    flush(qapp)
    dialog.translate()
    _wait_ref_done(qapp, dialog.space.panel)
    assert calls == ["Second note"]
    assert dialog.space.panel.output.toPlainText() == "Total 999\n\n第二条"
    assert "数字" in dialog.space.panel.status.text()


def test_ocr_controller_invalidate_releases_old_request_and_image(qapp, monkeypatch):
    import gc
    import weakref
    from unittest.mock import Mock

    fake_service = Mock()
    fake_service.active = None
    monkeypatch.setattr(ocr_controller, "_get_service", lambda: fake_service)

    ctrl = ocr_controller.OCRController()
    refs = []
    try:
        for i in range(10):
            img = QImage(64, 64, QImage.Format_RGB32)
            img.fill(QColor(i * 10, 0, 0))
            ctrl.start(QPixmap.fromImage(img))
            refs.append(weakref.ref(ctrl._request))
            ctrl.invalidate("changed")
        fake_service.reset_mock()
        gc.collect()
        assert all(ref() is None for ref in refs), [r() for r in refs]
    finally:
        ctrl.deleteLater()
        flush(qapp)


def test_p1_wait_all_export_waits_for_page2_fallback_and_saves_both_pages(env, tmp_path, monkeypatch):
    import zipfile

    qapp, _ocr_svc, table_svc, track = env
    img1, raw1 = _ruled_table_sample()
    raw1 = [OCRResult(r.box, "PAGE_ONE_TABLE" if r.item_id == "c00" else r.text, r.score, item_id=r.item_id)
            for r in raw1]
    img2, _ = _plain_text_sample()
    raw2 = [OCRResult(QRect(30, 30, 360, 24), "PAGE_TWO_TEXT", 0.99, item_id="p2_only")]
    counts = {"ocr": 0, "slanet": 0}
    entered_p2 = Event()
    release_p2 = Event()

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        counts["ocr"] += 1
        entered_p2.set()
        release_p2.wait(timeout=5)
        return list(raw2)

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", _fake_slanet(counts))

    dialog = track(TableDialog([ImagePage(img1, raw1), ImagePage(img2, None)]))
    table_controller._connect_workbench(dialog)
    dialog.show()
    _wait_dialog_analyzed(qapp, dialog, page=0)
    assert entered_p2.wait(timeout=5), "第 2 页 OCR 未启动"

    dialog.set_mode("table")
    flush(qapp)
    xlsx = tmp_path / "wait_all.xlsx"
    saved = []

    def fake_save_dialog(*_args, **_kwargs):
        saved.append(len(dialog.session.states[1].tables))
        return str(xlsx), "Excel 工作簿 (*.xlsx)"

    monkeypatch.setattr(dialog, "_choose_export", lambda _plan, _can: "wait")
    monkeypatch.setattr("table.dialog.QFileDialog.getSaveFileName", fake_save_dialog)
    dialog._export_file()
    assert dialog._pending_export is not None

    # 放行第 2 页 OCR：导出必须等到第 2 页 fallback 补表完成后才落盘。
    release_p2.set()
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        if xlsx.is_file() and dialog._pending_export is None:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    assert saved == [1], f"保存时机过早，第 2 页表数量={saved}"
    assert xlsx.is_file()
    assert counts["ocr"] == 1
    with zipfile.ZipFile(xlsx) as zf:
        xml = "\n".join(zf.read(name).decode("utf-8", "ignore") for name in zf.namelist() if name.endswith(".xml"))
    assert "PAGE_ONE_TABLE" in xml and "PAGE_TWO_TEXT" in xml


def test_p1_rapid_flip_fallback_no_duplicate_and_preserves_edit(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    img1, _ = _plain_text_sample()
    img2, _ = _plain_text_sample()
    raw1 = [OCRResult(QRect(30, 30, 360, 24), "ORIG_P1", 0.99, item_id="p1")]
    raw2 = [OCRResult(QRect(30, 30, 360, 24), "ORIG_P2", 0.99, item_id="p2")]
    slanet_calls = []
    entered_p2_ocr = Event()
    release_p2_ocr = Event()
    entered_p2_slanet = Event()
    release_p2_slanet = Event()

    def fake_ocr(self, img, on_stage=None, *, cancelled=None, foreground=True):
        entered_p2_ocr.set()
        release_p2_ocr.wait(timeout=5)
        return list(raw2)

    def counted_slanet(self, pixels, **_kw):
        idx = len(slanet_calls) + 1
        slanet_calls.append(idx)
        # 在第 2 次 SLANet（另一页）前放行主线程，验证已完成页的 queued 仍为 True 且不被重跑覆盖。
        if idx == 2:
            entered_p2_slanet.set()
            release_p2_slanet.wait(timeout=5)
        return GridSpec((0, pixels.shape[0]), (0, pixels.shape[1]))

    monkeypatch.setattr(OCREngine, "recognize_image", fake_ocr)
    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", counted_slanet)

    dialog = track(TableDialog([ImagePage(img1, raw1), ImagePage(img2, None)]))
    table_controller._connect_workbench(dialog)
    dialog.show()
    _wait_dialog_analyzed(qapp, dialog, page=0)
    assert entered_p2_ocr.wait(timeout=5)
    assert dialog.session.states[0].fallback_deferred

    # 切到表格 -> 翻 2（drop_stale_queued 清掉第 1 页 queued）-> 回 1（重新提交 fallback）。
    dialog.set_mode("table")
    dialog.show_page(1)
    dialog.show_page(0)
    assert dialog.session.states[0].queued
    release_p2_ocr.set()

    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        s0 = dialog.session.states[0]
        if s0.tables and s0.tables[0].review is not None and not s0.fallback_deferred:
            break
        sleep(0.005)
    assert dialog.session.states[0].queued
    dialog.session.states[0].tables[0].review.edit(0, 0, "USER_EDITED_P1")

    release_p2_slanet.set()
    _wait_service_idle(qapp, table_svc)
    assert len(slanet_calls) == 2, f"SLANet 重复触发: {slanet_calls}"
    assert dialog.session.states[0].tables[0].review.document.cell(0, 0).text == "USER_EDITED_P1"
    assert dialog.session.states[1].tables[0].review.document.cell(0, 0).text == "ORIG_P2"


def test_p1_fallback_error_retry_no_duplicate_and_preserves_edit(env, monkeypatch):
    qapp, _ocr_svc, table_svc, track = env
    img1, _ = _plain_text_sample()
    img2, _ = _plain_text_sample()
    raw1 = [OCRResult(QRect(30, 30, 360, 24), "ORIG_P1", 0.99, item_id="p1")]
    raw2 = [OCRResult(QRect(30, 30, 360, 24), "ORIG_P2", 0.99, item_id="p2")]
    slanet_calls = []

    def flaky_slanet(self, pixels, **_kw):
        slanet_calls.append(len(slanet_calls) + 1)
        if len(slanet_calls) == 1:
            raise RuntimeError("模拟 SLANet 首次崩溃")
        return GridSpec((0, pixels.shape[0]), (0, pixels.shape[1]))

    monkeypatch.setattr(analysis.SlanetPlus, "suggest_grid", flaky_slanet)

    dialog = track(TableDialog([ImagePage(img1, raw1), ImagePage(img2, raw2)]))
    table_controller._connect_workbench(dialog)
    dialog.show()
    _wait_dialog_analyzed(qapp, dialog, page=0)
    _wait_dialog_analyzed(qapp, dialog, page=1)
    _wait_service_idle(qapp, table_svc)

    # 切表格使第 1 页首次 fallback 抛 RuntimeError，第 2 页完成 fallback；随后重试第 1 页并人工改字。
    dialog.set_mode("table")
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        if dialog.session.states[0].error:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    assert dialog.session.states[0].error
    assert dialog.retry_page(0)
    assert dialog.session.states[0].queued
    deadline = monotonic() + 5
    while monotonic() < deadline:
        qapp.processEvents()
        s0 = dialog.session.states[0]
        if not s0.error and not s0.fallback_deferred and s0.tables and s0.tables[0].review is not None:
            break
        sleep(0.005)
    _wait_service_idle(qapp, table_svc)
    assert dialog.session.states[0].queued
    dialog.session.states[0].tables[0].review.edit(0, 0, "USER_RETRY_EDIT")

    # 再次触发后台队列扫描：不得重跑第 1 页 fallback 覆盖人工改字。
    table_controller._submit_next(dialog)
    _wait_service_idle(qapp, table_svc)
    assert len(slanet_calls) == 3, f"预期 1 次失败 + 第 2 页 1 次 + 第 1 页重试 1 次，实际: {slanet_calls}"
    assert dialog.session.states[0].tables[0].review.document.cell(0, 0).text == "USER_RETRY_EDIT"
    assert dialog.session.states[1].tables[0].review.document.cell(0, 0).text == "ORIG_P2"
