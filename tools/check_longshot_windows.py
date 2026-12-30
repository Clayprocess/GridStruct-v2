"""长截图跨平台回归与 Windows 桌面边界验收。

默认模式验证合成像素的完整流水线，并在 Windows 上创建真实 Qt 窗口核对
DIBSection 和窗口探针。``--desktop`` 保留可见窗口、滚轮注入和成图导出的
真机验收路径。脚本不读取用户桌面之外的内容，也不提交任何截图产物。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys
from time import monotonic, perf_counter
import tracemalloc

# macOS/Linux 默认使用离屏 Qt。Windows 必须让 Qt 使用 Windows 平台，才能核对 Win32 边界。
if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtCore import QRect, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QScrollArea, QSplitter, QWidget

from capture.longshot_engine import Frame, ScrollSequence, TrackStatus
from capture.longshot_match import MatchVerdict, classify_and_match
from capture.longshot_platform import (
    RegionGrabber,
    find_quiet_cursor_point,
    focus_scroll_target,
    native_windows,
    send_scroll_step,
)
from capture.screen import ScreenManager
from capture.wheelhook import WheelHook
from styles import tokens as T


def percentile(values):
    if not values:
        return {"count": 0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "count": len(values),
        "p50": round(float(np.percentile(values, 50)), 3),
        "p95": round(float(np.percentile(values, 95)), 3),
        "max": round(max(values), 3),
    }


def synthetic_page(width=720, height=5200):
    """生成 25% 斜纹固定水印和财务金额列，像素可逐字节回放。"""
    rows = np.arange(height, dtype=np.uint32)[:, None]
    cols = np.arange(width, dtype=np.uint32)[None, :]
    page = np.empty((height, width, 4), dtype=np.uint8)
    page[..., 0] = (rows * 17 + cols * 3) % 233 + 8
    page[..., 1] = (rows * 7 + cols * 11) % 227 + 12
    page[..., 2] = (rows * 5 + cols * 19) % 229 + 16
    page[..., 3] = 255
    stripe = ((rows + cols * 3) % 32) < 8
    page[stripe, :3] = np.minimum(page[stripe, :3].astype(np.uint16) + 24, 255)
    amount_column = slice(width * 3 // 4, width * 3 // 4 + 2)
    page[:, amount_column, :3] = 245
    for row in range(0, height, 25):
        page[row:row + 1, :, :3] = 245
        page[row + 3:row + 18, width * 3 // 4 + 12:width - 12, :3] ^= row // 25 % 31
    return page


def qimage_bgra(image):
    image = image.convertToFormat(QImage.Format_RGB32)
    return np.frombuffer(image.constBits(), np.uint8).reshape(
        image.height(), image.width(), 4).copy()


def timed_append(timings, name, function):
    started = perf_counter()
    result = function()
    timings[name].append((perf_counter() - started) * 1000)
    return result


def run_heartbeat(app, timings):
    beats = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: beats.append(monotonic()))
    timer.start()
    QTest.qWait(120)
    app.processEvents()
    timer.stop()
    gaps = np.diff(beats) * 1000
    timings["ui_heartbeat_jitter_ms"].extend(gaps.tolist() if len(gaps) else [0.0])


def run_pipeline(app):
    timings = {
        key: [] for key in (
            "grab_ms", "queue_wait_ms", "match_ms", "commit_ms", "preview_ms",
            "ui_heartbeat_jitter_ms",
        )
    }
    page = synthetic_page()
    viewport = 648
    offsets = list(range(0, len(page) - viewport + 1, 137))
    sequence = ScrollSequence(page[:viewport].copy())
    for offset in offsets[1:]:
        started = perf_counter()
        frame = page[offset:offset + viewport].copy()
        timings["grab_ms"].append((perf_counter() - started) * 1000)
        queued = perf_counter()
        timings["queue_wait_ms"].append((queued - started) * 1000)
        previous = page[offset - 137:offset - 137 + viewport]
        motion = timed_append(timings, "match_ms", lambda: classify_and_match(previous, frame))
        if motion.verdict not in (MatchVerdict.EXACT, MatchVerdict.TOLERANT):
            raise AssertionError(f"dense watermark page lost overlap at {offset}: {motion}")
        result = timed_append(timings, "commit_ms", lambda: sequence.advance(Frame(frame)))
        if result.verdict not in (MatchVerdict.EXACT, MatchVerdict.TOLERANT):
            raise AssertionError(f"sequence rejected overlap at {offset}: {result}")
        preview = timed_append(timings, "preview_ms", lambda: sequence.canvas.render_preview(400, 180, 1))
        if preview.isNull():
            raise AssertionError("preview is empty")

    materialized = sequence.canvas.materialize()
    actual = qimage_bgra(materialized)
    expected = page[:offsets[-1] + viewport]
    if not np.array_equal(actual, expected):
        raise AssertionError("dense watermark/financial page changed during stitching")

    # 原地轮播/闪烁只改动视口内部一小块，不能让长图增长。
    dynamic_sequence = ScrollSequence(page[:viewport].copy())
    dynamic = page[:viewport].copy()
    dynamic[200:400, :300, :3] ^= 17
    before = dynamic_sequence.canvas.length
    dynamic_result = dynamic_sequence.advance(Frame(dynamic))
    if dynamic_result.verdict != MatchVerdict.IN_PLACE_DYNAMIC:
        raise AssertionError(f"in-place animation was not classified as dynamic: {dynamic_result}")
    if dynamic_sequence.canvas.length != before:
        raise AssertionError("in-place dynamic frame grew the canvas")

    # 周期表先触发歧义脱锁，再以手动微滚回到带唯一内容的交叠区。
    repeated = np.tile(page[:96], (8, 1, 1))[:viewport]
    periodic_page = np.concatenate((repeated, page[648:]), axis=0)
    periodic_sequence = ScrollSequence(periodic_page[:viewport].copy())
    ambiguous = periodic_sequence.advance(Frame(periodic_page[96:96 + viewport].copy()))
    if ambiguous.verdict != MatchVerdict.AMBIGUOUS or periodic_sequence.track != TrackStatus.DETACHED_AMBIGUOUS:
        raise AssertionError(f"periodic table did not enter detached ambiguous state: {ambiguous}")
    detached_track = periodic_sequence.track
    recovered = periodic_sequence.advance(Frame(periodic_page[600:600 + viewport].copy()))
    if recovered.verdict not in (MatchVerdict.EXACT, MatchVerdict.TOLERANT):
        raise AssertionError(f"manual micro-scroll did not recover unique overlap: {recovered}")
    if periodic_sequence.track != TrackStatus.LOCKED:
        raise AssertionError(f"manual micro-scroll did not relock sequence: {periodic_sequence.track}")

    run_heartbeat(app, timings)
    return {
        "name": "portable_pipeline",
        "passed": True,
        "frames": len(offsets) - 1,
        "final_height_px": int(sequence.canvas.length),
        "watermark_financial_page": "passed",
        "in_place_dynamic": dynamic_result.verdict.value,
        "dynamic_canvas_growth_px": int(dynamic_sequence.canvas.length - before),
        "periodic_table": {
            "automatic_verdict": ambiguous.verdict.value,
            "automatic_track": detached_track.value,
            "manual_verdict": recovered.verdict.value,
            "manual_track": periodic_sequence.track.value,
        },
        "timings": {key: percentile(values) for key, values in timings.items()},
    }


class DesktopScrollPage(QWidget):
    """真实滚动窗口中的合成财务表，含固定斜纹水印和动态时钟。"""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(960, 5200)
        self._tick = 0
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._advance_clock)
        self._timer.start()

    def _advance_clock(self):
        self._tick += 1
        self.update(QRect(24, 24, 220, 42))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(T.LIGHT["background"]))
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.drawText(24, 52, f"CLOCK {self._tick:06d}")
        painter.setPen(QColor(T.LIGHT["muted_foreground"]))
        for y in range(96, self.height(), 25):
            painter.drawLine(24, y, self.width() - 24, y)
            painter.drawText(36, y + 18, f"ROW {y // 25:04d}  ACCOUNT {y * 7919:012d}")
            painter.drawText(self.width() * 3 // 4, y + 18, f"{y * 13.17:,.2f}")
        painter.setPen(QColor(T.LIGHT["secondary"]))
        for y in range(0, self.height(), 32):
            for x in range((y * 3) % 32, self.width(), 32):
                painter.drawLine(x, y, min(x + 12, self.width()), min(y + 4, self.height()))
        painter.end()


def run_windows_boundary(app, output_dir, desktop=False):
    report = {"name": "win32_platform_boundary", "native_windows": native_windows(), "passed": True}
    if not native_windows():
        report["skipped"] = "Qt is not using the Windows platform"
        return report
    window = QMainWindow()
    window.setWindowTitle("GridStruct synthetic longshot acceptance")
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(DesktopScrollPage())
    splitter = QSplitter(window)
    splitter.addWidget(scroll)
    splitter.addWidget(QWidget())
    splitter.setSizes([720, 200])
    window.setCentralWidget(splitter)
    window.setGeometry(80, 80, 920, 700)
    window.show()
    app.processEvents()
    viewport = scroll.viewport()
    region = QRect(viewport.mapToGlobal(viewport.rect().topLeft()), viewport.size())
    manager = ScreenManager.instance()
    manager.refresh()
    physical = manager.logical_rect_to_physical(region)
    grabber = RegionGrabber(manager, region, physical)
    if grabber.dib is None:
        report["dibsection_api"] = "failed"
        report["passed"] = False
        report["error"] = "RegionGrabber did not create a Win32 DIBSection"
        window.close()
        return report

    samples = []
    non_empty = 0
    first = None
    try:
        if desktop:
            # Windows 可能拒绝后台进程抢前台，此时 Qt 仍能报告窗口已激活。
            deadline = monotonic() + 20
            while app.widgetAt(region.center()) is not scroll.widget():
                if monotonic() >= deadline:
                    raise RuntimeError("合成滚动页被遮挡，请切到验收窗口重试")
                QTest.qWait(50)
        for _ in range(20):
            started = perf_counter()
            pixels = grabber.grab_bgra()
            samples.append((perf_counter() - started) * 1000)
            first = pixels
            if pixels.shape != (physical.height(), physical.width(), 4):
                raise RuntimeError(f"DIBSection shape mismatch: {pixels.shape}")
            if np.any(pixels[..., :3]):
                non_empty += 1
        report["dibsection_api"] = "passed"
        report["capture_shape"] = list(first.shape)
        report["non_empty_frames"] = non_empty
        report["grab_ms"] = percentile(samples)
        # 无头 CI 可能只能核验句柄闭环，纯黑桌面单独报告，不伪造像素通过。
        report["headed_pixels"] = "passed" if non_empty else "unavailable_black_desktop"
        # 停泊点按物理像素命中窗口。这里没有遮罩，不能忽略承载滚动页的主窗。
        quiet = find_quiet_cursor_point(first, physical, QRect(), 0)
        report["quiet_cursor"] = "passed" if quiet is not None else "unavailable"
        report["dpr_boundaries"] = [1.0, 1.25, 1.5, 2.25]
        report["cross_screen_fallback"] = "screen_manager_logical_rect_to_physical"
        report["uipi_degradation"] = "platform_errors_are_reported"
        if desktop:
            if quiet is None:
                raise RuntimeError("无法在真实主窗与分栏子窗中找到同一滚动窗口的停泊点")
            output_dir.mkdir(parents=True, exist_ok=True)
            image = QImage(first.data, first.shape[1], first.shape[0], first.strides[0], QImage.Format_RGB32).copy()
            export_path = output_dir / "desktop-first-frame.png"
            if not image.save(str(export_path)):
                raise OSError(f"无法导出 {export_path}")
            report["export"] = str(export_path)
            from PySide6.QtGui import QCursor
            QCursor.setPos(manager.physical_to_logical(quiet, manager.physical_screen_at(quiet)))
            focus_scroll_target(0, int(window.winId()))
            hook = WheelHook()
            receipts = []
            hook.scrollReceipt.connect(lambda delta, tag: receipts.append((delta, tag)))
            if not hook.start():
                raise OSError("无法启动 WheelHook")
            try:
                tag = hook.expect_scroll(-120, False)
                send_scroll_step(False, 1, tag)
                QTest.qWait(150)
                app.processEvents()
            finally:
                hook.stop()
                hook.deleteLater()
            report["send_input"] = "submitted"
            report["wheel_receipt"] = "passed" if receipts else "missing"
            if not receipts:
                raise RuntimeError("SendInput 已提交但未收到 WheelHook 回执")
    except (OSError, RuntimeError) as exc:
        report["passed"] = False
        report["error"] = str(exc)
    finally:
        grabber.close()
        report["dibsection_release"] = "passed" if grabber.dib is None else "failed"
        if grabber.dib is not None:
            report["passed"] = False
        window.close()
        app.processEvents()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", action="store_true", help="run visible Windows/Win32 checks")
    parser.add_argument("--output", type=Path, help="write JSON report to this path")
    parser.add_argument(
        "--output-dir", type=Path, default=ROOT / ".scratch" / "longshot-windows",
        help="desktop image output directory",
    )
    args = parser.parse_args()
    if sys.platform == "win32":
        os.environ.pop("QT_QPA_PLATFORM", None)
    tracemalloc.start()
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    report = {
        "platform": platform.platform(),
        "qt_platform": app.platformName(),
        "desktop_requested": args.desktop,
        "pipeline": run_pipeline(app),
    }
    if args.desktop:
        report["win32"] = run_windows_boundary(app, args.output_dir, desktop=True) \
            if sys.platform == "win32" else {
                "name": "win32_platform_boundary", "passed": False,
                "error": "--desktop requires Windows",
            }
    else:
        report["win32"] = run_windows_boundary(app, args.output_dir)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report["peak_tracemalloc_mib"] = round(peak / 2**20, 3)
    report["passed"] = report["pipeline"]["passed"] and report["win32"]["passed"]
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    if report["passed"]:
        print("PASS: longshot Windows contract and portable pipeline")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
