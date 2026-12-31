"""10WH PR #5 全链路优化回归测试：贴图恢复保存、阴影与 Toast、模糊、图标/选项、OCR 编辑、GIF 与词典缓存。"""

import inspect
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageSequence
import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QToolButton

from annotate import AnnotationWindow
from annotate.items import _mosaic, _mosaic_tile
import dictionary
from ocr import OCRController, OCRDocument, OCRResult
import ocr.model as ocr_model
from ocr.editor import OCRTextEdit, _index, _utf16, find_spans, span_at
import pin
from pin import PinWindow
from record import gif_writer
from record.mf_writer import SECOND
from styles import apply_theme, tokens as T
from ui import AppToast, painted_icon, show_toast


def _sample_image(width=240, height=160, dpr=1.0, fill=None):
    image = QImage(width, height, QImage.Format_RGBA8888)
    image.fill(QColor(fill or T.LIGHT["background"]))
    with QPainter(image) as painter:
        painter.fillRect(0, 0, width // 3, height, QColor(T.LIGHT["foreground"]))
    image.setDevicePixelRatio(dpr)
    return image


def _clear_pins(qapp):
    pin._shutting_down = True
    if pin._save_timer is not None:
        pin._save_timer.stop()
    for window in list(pin._open_pins):
        window._allow_close = True
        window.close()
    qapp.processEvents()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    pin._open_pins.clear()
    pin._hidden_pins.clear()
    pin._shutting_down = False
    pin._restore_failed = False


def test_restore_reduces_hashes_defers_scans_and_isolates_external_buffer(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("pin.data_directory", lambda: tmp_path)
    monkeypatch.setattr("pin.show_message", Mock())
    monkeypatch.setattr("pin.ask_confirmation", Mock(return_value=False))
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("ocr.controller._get_service", Mock())

    pins_dir = tmp_path / "pins"
    pins_dir.mkdir()
    img = _sample_image(320, 200, dpr=1.5)
    pid = "a" * 32
    assert img.save(str(pins_dir / f"{pid}.png"), "PNG")
    reloaded = QImage(str(pins_dir / f"{pid}.png"))
    reloaded.setDevicePixelRatio(1.5)
    results = [OCRResult(QRect(10, 10, 80, 20), "GridStruct", 0.95),
               OCRResult(QRect(10, 40, 80, 20), "1234567890", 0.98)]
    doc = OCRDocument(results, reloaded)
    state = {
        "id": pid, "kind": "image", "x": 20, "y": 20, "scale": 1.0,
        "px": [20, 20], "monitor": "default", "opacity": 1.0,
        "topmost": True, "click_through": False, "locked": False,
        "dpr": 1.5, "rotation": 0, "ocr": doc.to_payload(),
    }
    (pins_dir / "session.json").write_text(json.dumps({"version": 1, "pins": [state]}), encoding="utf-8")

    orig_key = ocr_model._image_key
    calls = 0

    def counted(image):
        nonlocal calls
        calls += 1
        return orig_key(image)

    qr_mock = Mock()
    table_mock = Mock()
    try:
        with (patch.object(ocr_model, "_image_key", side_effect=counted),
              patch("pin.window.scan_qr", qr_mock),
              patch("pin.window.scan_tables", table_mock)):
            assert pin.restore_pins()
            # from_payload 与 adopt_document 各自校验但不重复在 __init__ 计算（<=2 次，原为 3 次）。
            assert calls <= 2
            assert qr_mock.call_count == 0
            assert table_mock.call_count == 0
            restored, = pin._open_pins
            assert restored._document.matches(restored._base)
            # 首次交互触发按需扫码与表格扫描。
            restored._ensure_scans()
            assert qr_mock.call_count == 1
            assert table_mock.call_count == 1
            # 篡改像素后 matches 仍能识别失配。
            mutated = restored._base.toImage()
            mutated.setPixelColor(0, 0, QColor(T.ANNOTATION_COLORS[0]))
            assert not restored._document.matches(mutated)
    finally:
        _clear_pins(qapp)


@pytest.mark.parametrize("fmt", [QImage.Format_RGB32, QImage.Format_RGBA8888])
def test_ocr_document_snapshot_isolated_from_prefetched_raw_buffer(qapp, monkeypatch, fmt):
    monkeypatch.setattr("ocr.controller._get_service", Mock())
    img = QImage(64, 48, fmt)
    img.fill(QColor(20, 40, 60, 255))
    before = img.pixelColor(0, 0)
    # 预先获取可写内存视图，随后绕过 Qt 写时复制原地篡改像素。
    raw_view = np.frombuffer(img.bits(), dtype=np.uint8)
    doc = OCRDocument([OCRResult(QRect(4, 4, 30, 12), "hello", 0.95)], img)
    pm = QPixmap.fromImage(img)
    raw_view[0] ^= 0xFF
    assert doc.image.pixelColor(0, 0) == before
    assert not doc.matches(img)
    if pm.toImage().pixelColor(0, 0) != before:
        assert not doc.matches(pm)
    # YAGNI：不暴露绕过校验的 trusted 参数。
    assert "trusted" not in inspect.signature(OCRController.adopt_document).parameters


def test_pin_save_rewrites_deleted_png_and_protects_in_place_replaced_backup(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("pin.data_directory", lambda: tmp_path)
    monkeypatch.setattr("pin.show_message", Mock())
    monkeypatch.setattr("pin._auto_recognize", Mock())
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("ocr.controller._get_service", Mock())

    pins_dir = tmp_path / "pins"
    pins_dir.mkdir()
    src = QPixmap.fromImage(_sample_image(120, 80))
    id_a, id_b = "a" * 32, "b" * 32
    png_a = pins_dir / f"{id_a}.png"
    png_b = pins_dir / f"{id_b}.png"
    assert src.save(str(png_a), "PNG")
    assert src.save(str(png_b), "PNG")

    def make_backup_payload(pin_id):
        state = {
            "id": pin_id, "kind": "image", "x": 0, "y": 0, "scale": 1.0,
            "opacity": 1.0, "topmost": True, "click_through": False, "locked": False,
            "dpr": 1.0, "rotation": 0,
        }
        return json.dumps({"version": 1, "pins": [state]}, encoding="utf-8") if False else json.dumps(
            {"version": 1, "pins": [state]}, ensure_ascii=False)

    backup = pins_dir / "session-backup-20261230-000001.json"
    text_a = make_backup_payload(id_a)
    text_b = make_backup_payload(id_b)
    assert len(text_a) == len(text_b)
    backup.write_text(text_a, encoding="utf-8")
    stat_a = backup.stat()

    try:
        w1 = pin.show_pin(src)
        w2 = pin.show_pin(src)
        read_count = 0
        orig_read_text = Path.read_text

        def counted_read_text(self, *args, **kwargs):
            nonlocal read_count
            if self.name.startswith("session-backup-"):
                read_count += 1
            return orig_read_text(self, *args, **kwargs)

        with patch.object(Path, "read_text", counted_read_text):
            # 首次保存触发一次清理：保留备份引用的 A，尚未引用 B 则 B 先重新写回测下一场景。
            assert pin.save_pins()
            assert read_count == 1
            # 拖动等普通保存不触发 _prune_images，零备份重读。
            assert pin.save_pins()
            assert pin.save_pins()
            assert read_count == 1

            # P1-②：已落盘 PNG 被外部删除后，save_pins / shutdown_pins 必须补写，不能静默丢图。
            w2_png = pins_dir / f"{w2.pin_id}.png"
            assert w2_png.exists()
            w2_png.unlink()
            assert not w2_png.exists()
            assert pin.save_pins()
            assert w2_png.exists()

            # P1-③：同名、等长、同 mtime_ns 替换备份引用 A -> B，清理时不得误删 B.png。
            assert src.save(str(png_a), "PNG")
            assert src.save(str(png_b), "PNG")
            backup.write_text(text_b, encoding="utf-8")
            os.utime(backup, ns=(stat_a.st_atime_ns, stat_a.st_mtime_ns))

            # 关闭贴图走防抖，不阻塞同步多次 save_pins。
            with patch.object(pin, "save_pins", wraps=pin.save_pins) as spy_save:
                w1._allow_close = True
                w1.close()
                qapp.processEvents()
                assert spy_save.call_count == 0
                assert pin._save_timer is not None and pin._save_timer.isActive()

            # 再次删掉 w2 的 PNG，验证 shutdown_pins 同时补写 w2 并保护新备份引用的 B.png。
            w2_png.unlink()
            assert pin.shutdown_pins()
            assert w2_png.exists()
            assert png_b.exists()
            assert not png_a.exists()
            assert not (pins_dir / f"{w1.pin_id}.png").exists()
    finally:
        _clear_pins(qapp)


def test_pin_shadow_clip_preserves_border_and_shadow_pixels(qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    apply_theme(qapp, "light")
    source = QPixmap.fromImage(_sample_image(180, 110, dpr=1.0))
    win = PinWindow(source)
    try:
        win.show()
        qapp.processEvents()
        d = win.devicePixelRatioF()
        canvas = QImage(win.size() * d, QImage.Format_RGBA8888)
        canvas.setDevicePixelRatio(d)
        canvas.fill(Qt.transparent)
        with QPainter(canvas) as painter:
            win.render(painter, QPoint())
        # 阴影环像素应保持半透明纯黑，且图像本体按物理像素 1:1 保留（兼容 100% / 150% DPI）。
        shadow_px = canvas.pixelColor(2, canvas.height() // 2)
        assert 0 < shadow_px.alpha() < 255
        assert shadow_px.red() == shadow_px.green() == shadow_px.blue() == 0
        box = QRect(QPoint(7, 7), source.size())
        actual = canvas.copy(box).convertToFormat(QImage.Format_RGBA8888)
        actual.setDevicePixelRatio(1)
        expected = source.toImage().convertToFormat(QImage.Format_RGBA8888)
        expected.setDevicePixelRatio(1)
        assert actual == expected
    finally:
        win._allow_close = True
        win.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_toast_reuses_timed_only_and_isolates_persistent_handles(qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    apply_theme(qapp, "light")
    win = PinWindow(QPixmap.fromImage(_sample_image(180, 110)))
    try:
        win.show()
        qapp.processEvents()
        # P1-⑥：持久提示 (duration=0) 绝不复用旧句柄；关闭旧句柄不得关掉新提示。
        p1 = show_toast("步骤 1", anchor=win, duration=0)
        p2 = show_toast("步骤 2", anchor=win, duration=0)
        assert p2 is not p1
        assert not p1.isVisible() and p2.isVisible()
        p1.close()
        assert p2.isVisible() and p2.findChild(QLabel).text() == "步骤 2"
        p2.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)

        # 限时提示原地复用并重启计时器。
        first = show_toast("110%", anchor=win, duration=80)
        assert first.isVisible() and first.findChild(QLabel).text() == "110%"
        QTest.qWait(40)
        second = show_toast("121%", anchor=win, duration=160)
        assert second is first
        assert first.findChild(QLabel).text() == "121%"
        QTest.qWait(60)
        assert first.isVisible()

        # 限时提示切换到持久提示再切回限时提示，均独立实例，到期后销毁。
        pending = show_toast("正在识别文字…", anchor=win, duration=0)
        assert pending is not first and not first.isVisible()
        finished = show_toast("已识别 1 处文字", anchor=win, duration=80)
        assert finished is not pending and not pending.isVisible()
        QTest.qWait(140)
        qapp.processEvents()
        assert not win.findChildren(AppToast)
    finally:
        win._allow_close = True
        win.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_cv2_blur_matches_integral_reference_and_seams(qapp):
    rng = np.random.default_rng(123)
    arr = rng.integers(0, 256, (140, 180, 4), dtype=np.uint8)
    arr[:, :, 3] = 255
    img = QImage(arr.data, 180, 140, 180 * 4, QImage.Format_RGBA8888).copy()
    pm = QPixmap.fromImage(img)
    strength = 7
    actual = _mosaic(pm, "blur", strength).toImage().convertToFormat(QImage.Format_RGBA8888)
    actual_arr = np.frombuffer(actual.constBits(), dtype=np.uint8).reshape(140, 180, 4)

    padded = np.pad(arr.astype(np.float64), ((strength, strength), (strength, strength), (0, 0)), mode="edge")
    integral = np.pad(padded, ((1, 0), (1, 0), (0, 0))).cumsum(0).cumsum(1)
    size = strength * 2 + 1
    ref = ((integral[size:, size:] - integral[:-size, size:]
            - integral[size:, :-size] + integral[:-size, :-size]) / (size * size))
    # cv2.blur 做四舍五入，积分图截断取整，逐像素误差不超过 1 LSB。
    assert int(np.max(np.abs(actual_arr.astype(np.int16) - np.round(ref).astype(np.int16)))) <= 1

    # 分块接缝逐像素一致。
    wide = QPixmap(320, 320)
    wide.fill(QColor(T.PAPER_BACKGROUND))
    with QPainter(wide) as p:
        for i in range(0, 320, 7):
            p.fillRect(i, 0, 2, 320, QColor(T.LIGHT["foreground"]))
    whole = _mosaic(wide, "blur", 9)
    with patch("annotate.items._tiles", {}):
        for col in range(2):
            for row in range(2):
                tile = _mosaic_tile(wide, "blur", 9, col, row)
                expected = whole.copy(QRect(col * 256, row * 256, 256, 256).intersected(wide.rect()))
                assert tile.toImage() == expected.toImage()


def test_painted_icon_is_lazy_and_reparented_palette_keeps_control_size(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("settings.storage.data_directory", lambda: tmp_path)
    monkeypatch.setattr("ocr.controller._get_service", Mock())
    apply_theme(qapp, "light")
    draws = []

    def draw(p, r):
        draws.append((r.width(), r.height()))
        p.fillRect(r, QColor(T.ANNOTATION_COLORS[0]))

    icon = painted_icon(QSize(16, 16), draw)
    assert draws == []
    pm1 = icon.pixmap(QSize(16, 16), 1.5)
    assert len(draws) == 1 and pm1.devicePixelRatio() == pytest.approx(1.5)
    pm2 = icon.pixmap(QSize(16, 16), 1.5)
    assert len(draws) == 1 and pm2.size() == pm1.size()

    # 挂载到真实 AnnotationWindow / FloatPanel 后，明暗主题下全部色块与控件保持 32×32 且调色盘常驻复用。
    window = AnnotationWindow(QPixmap.fromImage(_sample_image(360, 220)), QPoint(20, 20), "light", longshot=False)
    try:
        window.show()
        options = window._options
        window.select_tool("rect")
        qapp.processEvents()
        palette_row = options._palette_row
        swatches = tuple(palette_row.findChildren(QToolButton))
        assert len(swatches) == 7
        for mode in ("light", "dark"):
            apply_theme(qapp, mode)
            for tool in ("rect", "ellipse", "line", "polyline", "arrow", "pencil", "highlight"):
                window.select_tool(tool)
                qapp.processEvents()
                visible = [b for b in options.findChildren(QToolButton) if b.isVisible()]
                assert all(b.width() == b.height() == T.GEMINI_METRICS["control"]
                           for b in visible if b.objectName() in ("Segment", "MoreOptions", "Swatch"))
        window.select_tool("mosaic")
        assert palette_row.isHidden()
        window.select_tool("arrow")
        assert options._palette_row is palette_row
        assert tuple(options._palette_row.findChildren(QToolButton)) == swatches
        assert not palette_row.isHidden()
    finally:
        window.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_ocr_editor_bmp_astral_bisect_and_exact_pending_ranges(qapp):
    # 覆盖 BMP 快路径、扩展区代理对、相邻 span 边界与低置信度/聚焦选区拆分。
    assert _index("你好世界", 2) == 2
    assert _utf16("你好世界")(3) == 3
    astral = "A😀B𠀀C"
    pos = _utf16(astral)
    assert [pos(i) for i in range(len(astral) + 1)] == [0, 1, 3, 4, 6, 7]
    assert [_index(astral, u) for u in (0, 1, 3, 4, 6, 7, 99)] == [0, 1, 2, 3, 4, 5, 5]

    r1 = OCRResult(QRect(0, 0, 40, 14), "ABC", 0.5)
    r2 = OCRResult(QRect(42, 0, 40, 14), "DEF", 0.95)
    r3 = OCRResult(QRect(0, 24, 40, 14), "GHI", 0.6)
    spans = [(0, 3, r1), (3, 6, r2), (7, 10, r3)]
    assert span_at(spans, 0) == spans[0]
    assert span_at(spans, 3) == spans[1]  # 起点优先归下一条
    assert span_at(spans, 6) == spans[1]  # 仅贴前一条末尾时归前一条
    assert span_at(spans, 11) is None

    img = _sample_image(200, 100)
    doc = OCRDocument([r1, r2, r3], img)
    t1 = doc.recognized_text()
    assert doc._recognized_text == t1
    b1 = doc._cached_base_spans()
    assert doc._base_spans is b1
    doc.set_layout("single")
    assert doc._recognized_text is None and doc._base_spans is None
    assert doc.recognized_text() == "ABC DEF GHI"
    assert find_spans("ABC DEF GHI", doc.recognized_text(), doc.results) == doc.spans()

    editor = OCRTextEdit("light")
    editor.set_document(doc, restore_layout=False)
    try:
        def pending_ranges():
            return [(s.cursor.selectionStart(), s.cursor.selectionEnd(), s.cursor.selectedText())
                    for s in editor._pending_selections]

        assert pending_ranges() == [(0, 3, "ABC"), (8, 11, "GHI")]

        # P1-⑤：低置信度 ABC 末尾插入 1、撤销、重做，波浪线绝不能错覆为 ABC1。
        cursor = editor.textCursor()
        cursor.setPosition(3)
        cursor.insertText("1")
        editor.setTextCursor(cursor)
        assert editor.toPlainText() == "ABC1 DEF GHI"
        assert pending_ranges() == [(0, 3, "ABC"), (9, 12, "GHI")]

        editor.undo()
        assert editor.toPlainText() == "ABC DEF GHI"
        assert pending_ranges() == [(0, 3, "ABC"), (8, 11, "GHI")]

        editor.redo()
        assert editor.toPlainText() == "ABC1 DEF GHI"
        assert pending_ranges() == [(0, 3, "ABC"), (9, 12, "GHI")]

        # P1-⑤：外部 set_draft 触发整篇 setPlainText 后，[0, 3] 不得塌缩为 [len, len]。
        doc.set_draft("ABC XYZ")
        assert editor.toPlainText() == "ABC XYZ"
        assert pending_ranges() == [(0, 3, "ABC")]

        # 光标聚焦移动仅刷新聚焦选区，复用精确的低置信度波浪线列表。
        pending_ref = editor._pending_selections
        doc.focus((r1.item_id,))
        assert editor._pending_selections is pending_ref
        assert len(editor.extraSelections()) == 2
    finally:
        editor.close()


def test_gif_writer_preserves_thin_odd_lines_small_new_colors_and_scene_switch(tmp_path, monkeypatch):
    w, h = 96, 96
    dur = SECOND // 15
    # P1-① 用例 1：96×96 黑底首帧仅奇列 x=15 有 1px 亮绿细线，不得因偶数抽样丢失。
    f0 = np.zeros((h, w, 4), dtype=np.uint8)
    f0[:, :, 3] = 255
    f0[:, 15, :3] = [0, 255, 0]  # BGR -> RGB (0, 255, 0)

    # 帧 1、2 静止 -> 合并 duration
    # P1-① 用例 2：帧 3 仅新增 16×16 红块（<3% 面积），远小于 50% 仍必须保留鲜红，不得变黑。
    f3 = f0.copy()
    f3[40:56, 40:56, :3] = [0, 0, 255]  # BGR -> RGB (255, 0, 0)

    # 帧 4 大场景切换为深蓝+亮黄
    f4 = np.full((h, w, 4), [120, 25, 15, 255], dtype=np.uint8)  # BGR -> RGB (15, 25, 120)
    f4[20:70, 20:70, :3] = [20, 230, 240]  # BGR -> RGB (240, 230, 20)

    raw_frames = [
        (0 * dur, dur, (w, h), f0.tobytes()),
        (1 * dur, dur, (w, h), f0.tobytes()),
        (2 * dur, dur, (w, h), f0.tobytes()),
        (3 * dur, dur, (w, h), f3.tobytes()),
        (4 * dur, dur, (w, h), f4.tobytes()),
    ]
    target = tmp_path / "out.gif"
    monkeypatch.setattr(gif_writer, "frames", lambda _src: (x for x in raw_frames))
    gif_writer.export_gif(Path("dummy.mp4"), target, lambda: False)

    with Image.open(target) as gif:
        assert gif.n_frames == 3  # 3 个静帧合并为 1 帧 + 小红块脏矩形帧 + 大切屏帧
        assert gif.info["loop"] == 0
        durations = []
        for idx in range(gif.n_frames):
            gif.seek(idx)
            durations.append(gif.info["duration"])
        composites = [np.asarray(frame.convert("RGB")) for frame in ImageSequence.Iterator(gif)]
        assert durations[0] == 200
        assert sum(durations) == round(5 * dur * 100 / SECOND) * 10
        # 首帧奇列 1px 绿线完整保留。
        assert tuple(composites[0][48, 15]) == (0, 255, 0)
        assert tuple(composites[0][48, 14]) == (0, 0, 0)
        # 次帧 16×16 小红块与奇列绿线同时保留。
        assert tuple(composites[1][48, 15]) == (0, 255, 0)
        assert tuple(composites[1][48, 48]) == (255, 0, 0)
        # 切屏后亮黄与深蓝背景无明显偏色。
        assert np.max(np.abs(composites[2][45, 45].astype(int) - np.array([240, 230, 20]))) <= 4
        assert np.max(np.abs(composites[2][5, 5].astype(int) - np.array([15, 25, 120]))) <= 4


def test_dictionary_bucket_lru_cache_is_isolated_from_caller_mutation(tmp_path, monkeypatch):
    dictionary._read_bucket.cache_clear()
    first = dictionary.lookup("receivables")
    assert first is not None and first["headword"] == "receivable"
    snapshot_senses = [list(pair) for pair in first["senses"]]
    snapshot_forms = list(first["forms"])
    # 调用方原地修改返回结果，不得污染全局桶缓存。
    first["senses"][0][0] = "MUTATED"
    first["senses"].append(["x", "polluted"])
    first["forms"].append("polluted")

    misses = dictionary._read_bucket.cache_info().misses
    assert misses >= 1
    for _ in range(20):
        again = dictionary.lookup("receivables")
        assert again["senses"] == snapshot_senses
        assert again["forms"] == snapshot_forms
    info = dictionary._read_bucket.cache_info()
    assert info.misses == misses and info.hits >= 20
    # 替换为临时坏词库时绕过内置只读缓存，不返回旧词条。
    broken = tmp_path / "broken.zdict"
    broken.write_bytes(b"bad")
    monkeypatch.setattr(dictionary, "_PATH", broken)
    assert dictionary.lookup("receivables") is None
