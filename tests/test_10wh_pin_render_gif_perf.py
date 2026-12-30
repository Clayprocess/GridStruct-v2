"""10WH PR #5 全链路优化回归测试：贴图恢复保存、阴影与 Toast、模糊、图标/选项、OCR 编辑、GIF 与词典缓存。"""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageSequence
import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QToolButton

from annotate import AnnotationCanvas
from annotate.items import _mosaic, _mosaic_tile
from annotate.options import ToolOptions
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


def test_restore_hashes_once_and_shares_cow_buffer(qapp, tmp_path, monkeypatch):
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
            assert calls == 1
            assert qr_mock.call_count == 0
            assert table_mock.call_count == 0
            restored, = pin._open_pins
            # 写时复制：OCRDocument._image 与底图共用像素缓冲；外部改图后自动分离。
            assert restored._document._image.cacheKey() == restored._base.toImage().cacheKey()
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


def test_pin_save_caches_backups_skips_persisted_stat_and_debounces_close(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("pin.data_directory", lambda: tmp_path)
    monkeypatch.setattr("pin.show_message", Mock())
    monkeypatch.setattr("pin._auto_recognize", Mock())
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("ocr.controller._get_service", Mock())

    pins_dir = tmp_path / "pins"
    pins_dir.mkdir()
    src = QPixmap.fromImage(_sample_image(120, 80))
    orphan = pins_dir / f"{'b' * 32}.png"
    kept = pins_dir / f"{'c' * 32}.png"
    assert src.save(str(orphan), "PNG")
    assert src.save(str(kept), "PNG")
    backup_state = {
        "id": "c" * 32, "kind": "image", "x": 0, "y": 0, "scale": 1.0,
        "opacity": 1.0, "topmost": True, "click_through": False, "locked": False,
        "dpr": 1.0, "rotation": 0,
    }
    backup = pins_dir / "session-backup-20261230-000001.json"
    backup.write_text(json.dumps({"version": 1, "pins": [backup_state]}), encoding="utf-8")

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
            assert pin.save_pins()
            assert not orphan.exists() and kept.exists()
            assert read_count == 1
            # 拖动等普通保存不重复扫描目录或重读备份。
            assert pin.save_pins()
            assert pin.save_pins()
            assert read_count == 1

            # 关闭贴图走防抖，不阻塞同步多次 save_pins。
            with patch.object(pin, "save_pins", wraps=pin.save_pins) as spy_save:
                w1._allow_close = True
                w1.close()
                qapp.processEvents()
                assert spy_save.call_count == 0
                assert pin._save_timer is not None and pin._save_timer.isActive()

            # 退出冲刷仍同步保存，且备份命中 (name, mtime_ns, size) 缓存不重读磁盘。
            assert pin.shutdown_pins()
            assert read_count == 1
            assert not (pins_dir / f"{w1.pin_id}.png").exists()
            assert (pins_dir / f"{w2.pin_id}.png").exists()
            saved = json.loads((pins_dir / "session.json").read_text(encoding="utf-8"))
            assert [item["id"] for item in saved["pins"]] == [w2.pin_id]
    finally:
        _clear_pins(qapp)


def test_adopt_document_trusted_and_untrusted(qapp, monkeypatch):
    monkeypatch.setattr("ocr.controller._get_service", Mock())
    img = _sample_image(120, 80)
    pm = QPixmap.fromImage(img)
    doc = OCRDocument([OCRResult(QRect(5, 5, 40, 16), "hello", 0.9)], pm)
    ctrl = OCRController()
    assert ctrl.adopt_document(doc, pm)
    assert ctrl.document is doc
    other = _sample_image(120, 80, fill=T.LIGHT["foreground"])
    assert not ctrl.adopt_document(doc, QPixmap.fromImage(other))
    assert ctrl.adopt_document(doc, QPixmap.fromImage(other), trusted=True)


def test_pin_shadow_clip_preserves_border_and_shadow_pixels(qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    apply_theme(qapp, "light")
    source = QPixmap.fromImage(_sample_image(180, 110, dpr=1.0))
    win = PinWindow(source)
    try:
        win.show()
        qapp.processEvents()
        canvas = QImage(win.size(), QImage.Format_RGBA8888)
        canvas.fill(Qt.transparent)
        with QPainter(canvas) as painter:
            win.render(painter, QPoint())
        # 阴影环像素应保持半透明纯黑，且图像本体一像素不缺。
        shadow_px = canvas.pixelColor(2, win.height() // 2)
        assert 0 < shadow_px.alpha() < 255
        assert shadow_px.red() == shadow_px.green() == shadow_px.blue() == 0
        box = QRect(QPoint(7, 7), source.size())
        actual = canvas.copy(box).convertToFormat(QImage.Format_RGBA8888)
        expected = source.toImage().convertToFormat(QImage.Format_RGBA8888)
        assert actual == expected
    finally:
        win._allow_close = True
        win.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_toast_reuses_visible_anchor_and_separates_persistent(qapp, monkeypatch):
    monkeypatch.setattr("ui.motion.motion_enabled", lambda: False)
    monkeypatch.setattr("pin.window.scan_qr", Mock())
    apply_theme(qapp, "light")
    win = PinWindow(QPixmap.fromImage(_sample_image(180, 110)))
    try:
        win.show()
        qapp.processEvents()
        first = show_toast("110%", anchor=win, duration=80)
        assert first.isVisible() and first.findChild(QLabel).text() == "110%"
        QTest.qWait(40)
        second = show_toast("121%", anchor=win, duration=160)
        assert second is first
        assert first.findChild(QLabel).text() == "121%"
        # 重启后的定时器未过期，原第 1 次 80ms 定时不会提前关闭。
        QTest.qWait(60)
        assert first.isVisible()
        # 持久提示 (duration=0) 切换到限时提示必须创建新实例，符合 check_pin_interactions 契约。
        pending = show_toast("正在识别文字…", anchor=win, duration=0)
        assert pending is not first
        finished = show_toast("已识别 1 处文字", anchor=win, duration=80)
        assert finished is not pending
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


def test_painted_icon_is_lazy_and_palette_is_reused(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("settings.storage.data_directory", lambda: tmp_path)
    apply_theme(qapp, "light")
    draws = []

    def draw(p, r):
        draws.append((r.width(), r.height()))
        p.fillRect(r, QColor(T.ANNOTATION_COLORS[0]))

    icon = painted_icon(QSize(16, 16), draw)
    assert draws == []
    pm1 = icon.pixmap(QSize(16, 16), 1.5)
    assert len(draws) == 1 and pm1.devicePixelRatio() == pytest.approx(1.5)
    # 同一尺寸与缩放命中引擎缓存，不再重绘。
    pm2 = icon.pixmap(QSize(16, 16), 1.5)
    assert len(draws) == 1 and pm2.size() == pm1.size()

    canvas = AnnotationCanvas(QPixmap.fromImage(_sample_image(200, 120)))
    options = ToolOptions(canvas)
    try:
        options.set_tool("rect")
        palette_row = options._palette_row
        swatches = tuple(palette_row.findChildren(QToolButton))
        assert len(swatches) == 7 and not palette_row.isHidden()
        options.set_tool("mosaic")
        assert palette_row.isHidden()
        options.fit_width(400)
        options.set_tool("arrow")
        assert options._palette_row is palette_row
        assert tuple(options._palette_row.findChildren(QToolButton)) == swatches
        assert not palette_row.isHidden()
    finally:
        options.close()
        canvas.close()


def test_ocr_editor_bmp_astral_bisect_and_split_marks(qapp):
    # 覆盖 BMP 快路径、扩展区代理对、相邻 span 边界与低置信度/聚焦选区拆分。
    assert _index("你好世界", 2) == 2
    assert _utf16("你好世界")(3) == 3
    astral = "A😀B𠀀C"
    pos = _utf16(astral)
    assert [pos(i) for i in range(len(astral) + 1)] == [0, 1, 3, 4, 6, 7]
    assert [_index(astral, u) for u in (0, 1, 3, 4, 6, 7, 99)] == [0, 1, 2, 3, 4, 5, 5]

    r1 = OCRResult(QRect(0, 0, 40, 14), "甲乙", 0.5)
    r2 = OCRResult(QRect(42, 0, 40, 14), "丙丁", 0.95)
    r3 = OCRResult(QRect(0, 24, 40, 14), "戊己", 0.6)
    spans = [(0, 2, r1), (2, 4, r2), (5, 7, r3)]
    assert span_at(spans, 0) == spans[0]
    assert span_at(spans, 2) == spans[1]  # 起点优先归下一条
    assert span_at(spans, 4) == spans[1]  # 仅贴前一条末尾时归前一条
    assert span_at(spans, 8) is None

    img = _sample_image(200, 100)
    doc = OCRDocument([r1, r2, r3], img)
    t1 = doc.recognized_text()
    assert doc._recognized_text == t1
    b1 = doc._cached_base_spans()
    assert doc._base_spans is b1
    doc.set_layout("single")
    assert doc._recognized_text is None and doc._base_spans is None
    assert doc.recognized_text() == "甲乙 丙丁戊己"
    assert find_spans("甲乙 丙丁戊己", doc.recognized_text(), doc.results) == doc.spans()

    editor = OCRTextEdit("light")
    editor.set_document(doc, restore_layout=False)
    try:
        assert len(editor._pending_selections) == 2
        doc.focus((r2.item_id,))
        assert len(editor.extraSelections()) == 3
        # 光标移动仅更新聚焦选区，复用既有低置信度波浪线列表。
        pending_ref = editor._pending_selections
        doc.focus((r1.item_id,))
        assert editor._pending_selections is pending_ref
        assert len(editor.extraSelections()) == 3
    finally:
        editor.close()


def test_gif_writer_merges_static_crops_dirty_and_handles_scene_switch(tmp_path, monkeypatch):
    w, h = 96, 96
    dur = SECOND // 15
    f0 = np.full((h, w, 4), [240, 240, 240, 255], dtype=np.uint8)
    f0[10:30, 10:30, :3] = [40, 80, 200]  # BGR -> RGB (200, 80, 40)
    # 帧 1、2 与帧 0 完全静止 -> 合并为 3 帧总时长
    # 帧 3 仅改右下角 16×16 脏矩形
    f3 = f0.copy()
    f3[60:76, 60:76, :3] = [40, 80, 200]
    # 帧 4 大场景切换为深蓝+亮绿，测试局部调色板防偏色
    f4 = np.full((h, w, 4), [90, 20, 15, 255], dtype=np.uint8)  # BGR -> RGB (15, 20, 90)
    f4[20:70, 20:70, :3] = [60, 220, 30]  # BGR -> RGB (30, 220, 60)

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
        assert gif.n_frames == 3  # 3 个静帧合并为 1 帧 + 脏矩形帧 + 大切屏帧
        assert gif.info["loop"] == 0
        durations = []
        composites = []
        for idx in range(gif.n_frames):
            gif.seek(idx)
            durations.append(gif.info["duration"])
        for frame in ImageSequence.Iterator(gif):
            composites.append(np.asarray(frame.convert("RGB")))
        # 前 3 帧合并为 200 ms (3/15 s)
        assert durations[0] == 200
        assert sum(durations) == round(5 * dur * 100 / SECOND) * 10
        assert tuple(composites[0][15, 15]) == (200, 80, 40)
        assert tuple(composites[0][68, 68]) == (240, 240, 240)
        assert tuple(composites[1][15, 15]) == (200, 80, 40)
        assert tuple(composites[1][68, 68]) == (200, 80, 40)
        # 切屏后亮绿色块与深蓝背景无明显偏色
        assert np.max(np.abs(composites[2][45, 45].astype(int) - np.array([30, 220, 60]))) <= 4
        assert np.max(np.abs(composites[2][5, 5].astype(int) - np.array([15, 20, 90]))) <= 4


def test_dictionary_bucket_lru_cache(tmp_path, monkeypatch):
    dictionary._read_bucket.cache_clear()
    first = dictionary.lookup("receivables")
    assert first is not None and first["headword"] == "receivable"
    misses = dictionary._read_bucket.cache_info().misses
    assert misses >= 1
    for _ in range(20):
        again = dictionary.lookup("receivables")
        assert again == first
    info = dictionary._read_bucket.cache_info()
    assert info.misses == misses and info.hits >= 20
    # 替换为临时坏词库时绕过内置只读缓存，不返回旧词条。
    broken = tmp_path / "broken.zdict"
    broken.write_bytes(b"bad")
    monkeypatch.setattr(dictionary, "_PATH", broken)
    assert dictionary.lookup("receivables") is None
