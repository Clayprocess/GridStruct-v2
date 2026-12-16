"""可见业务窗口 OCR 反馈回归；用服务信号替代模型，不操作桌面输入。"""

from pathlib import Path
import sys
import tempfile
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, QTimer, Signal, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QAbstractButton, QWidget, QPushButton, QVBoxLayout
from PySide6.QtTest import QTest

from ui import AppButton
from annotate import AnnotationWindow
from pin import PinWindow
from ocr import OCRResult, OCRState
from styles import apply_theme, tokens as T


def _check_tool_focus(app, service):
    import ctypes
    from ctypes import wintypes
    from capture import ScreenshotFlow, DesktopCapture, ScreenFrame
    foreground = ctypes.windll.user32.GetForegroundWindow
    foreground.restype = wintypes.HWND
    screen = app.primaryScreen()
    pixmap = QPixmap(screen.size())
    pixmap.fill(T.LIGHT["background"])
    capture = DesktopCapture([ScreenFrame(screen, screen.geometry(), pixmap, QPoint())])
    flow = ScreenshotFlow(app, "light")
    blocker = QWidget()
    blocker.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint)
    blocker.setWindowTitle("GridStruct 外部前台窗口")
    blocker.resize(240, 80)

    def check_foreground(expected, duration, stage):
        for elapsed in range(0, duration + 1, 10):
            if elapsed:
                QTest.qWait(10)
            hwnd = foreground()
            assert hwnd == expected, f"{stage}：前台为 {hwnd}，预期 {expected}"

    try:
        with patch("capture.flow.capture_virtual_desktop", return_value=capture):
            flow.start()
        flow._win._sel = QRect(120, 120, 640, 240)
        flow._win.confirm()
        owner = flow._ann
        QTest.qWait(160)
        assert owner.windowType() == Qt.Tool, "验收必须保留正式 Tool 类型"
        assert foreground() == int(owner.winId()), "进入标注后前台不是标注窗口"
        assert flow._win._frozen, "进入标注后遮罩未冻结"
        owner_hwnd = int(owner.winId())
        controller = owner._ocr
        for index in range(14):
            external = index >= 12
            stage = f"第 {index + 1} 轮 OCR" + ("取消" if index % 2 else "完成")
            controller.start(owner._canvas.render_to_pixmap())
            check_foreground(owner_hwnd, 30, stage + "前")
            expected = owner_hwnd
            if external:
                blocker.show()
                blocker.raise_()
                blocker.activateWindow()
                QTest.qWait(40)
                expected = int(blocker.winId())
                assert foreground() == expected, "未能激活外部窗口"
            assert controller.running, f"{stage}：任务未运行"
            if index % 2:
                controller.cancel()
            else:
                results = [OCRResult(QRect(20, 20, 120, 24), "Focus 123", .99)]
                service.finished.emit(controller._request, results, "")
            check_foreground(expected, 80, stage + "后")
            assert not controller.running and flow._win._frozen, f"{stage}：任务未结束或遮罩已解冻"
            if index % 2:
                assert controller.state is OCRState.CANCELLED, f"{stage}：终态为 {controller.state}"
            else:
                assert controller.state is OCRState.COMPLETED, f"{stage}：终态为 {controller.state}"
                assert controller.document, f"{stage}：缺少识别结果"
                if index == 0:
                    bar = owner._toolbar
                    editor = bar.ocr_editor
                    cursor = editor.textCursor()
                    cursor.setPosition(2)
                    point = editor.viewport().mapTo(bar, editor.cursorRect(cursor).center())
                    QTest.mouseMove(bar.windowHandle(), point)
                    check_foreground(expected, 440, "悬停查词")
                    assert bar.word_popup.isVisible(), "悬停 Focus 后未显示词典"
                    QTest.keyClick(owner, Qt.Key_Escape)
                    assert not bar.word_popup.isVisible() and owner.isVisible()
            if external:
                blocker.close()
                owner.raise_()
                owner.activateWindow()
                QTest.qWait(80)
                assert foreground() == int(owner.winId()), "关闭外部窗口后无法恢复标注前台"
    finally:
        blocker.close()
        flow.cancel()
    assert flow._ann is None and flow._win is None and flow._panel is None, "截图会话未清理"
    print("PASS: native Qt.Tool entry, 12 inline OCR rounds, external focus on completion/cancellation")


class _Service(QObject):
    requested = Signal(object)
    finished = Signal(object, object, str)
    stage = Signal(object, str)
    active = None


def _visible_text(window):
    return " ".join(child.text() for kind in (QLabel, QAbstractButton)
                    for child in window.findChildren(kind) if child.isVisible())


def _workbench_button(window):
    button = window._toolbar._open_workbench
    assert button.isVisible() and button.isEnabled(), "识别完成后工作台入口不可见或不可用"
    assert isinstance(button, AppButton) and button.kind == "secondary" and button.text() == "工作台"
    image = button.grab().toImage()
    left, size = T.GEMINI_METRICS["buttonPadding"], T.ICON_SIZE
    icon = QRect(left, (button.height() - size) // 2, size, size)
    assert len({image.pixelColor(QPoint(x, y) * image.devicePixelRatio()).rgba()
                for x in range(icon.left(), icon.right()) for y in range(icon.top(), icon.bottom())}) > 2, "工作台图标未绘制"
    assert "打开识别工作台并结束截图" in button.toolTip(), button.toolTip()
    return button


def main():
    app = QApplication(sys.argv)
    if app.platformName() == "offscreen":
        raise RuntimeError("此验收必须使用可见 Windows 窗口。")
    service = _Service()
    errors = []
    settings = type("Settings", (), {"value": lambda self, key, default=None, **kw: default,
                                    "setValue": lambda self, key, value: None})()
    with (patch("ocr.controller._get_service", return_value=service),
          patch("settings.get_settings", return_value=settings),
          patch("settings.data_directory", return_value=Path(tempfile.mkdtemp()))):
        if "--focus-check" in sys.argv:
            anchor = QWidget()
            anchor.setWindowTitle("GridStruct 正式 Tool 焦点验收")
            layout = QVBoxLayout(anchor)
            layout.addWidget(QLabel("从可见按钮启动，核对正式 Tool 窗口的真实前台 HWND。"))
            button = QPushButton("运行焦点验收")
            layout.addWidget(button)
            result = 1

            def run_focus_check():
                nonlocal result
                button.setEnabled(False)
                try:
                    _check_tool_focus(app, service)
                except Exception as error:
                    print(f"FAIL native focus: {error}", flush=True)
                else:
                    result = 0
                app.quit()

            button.clicked.connect(run_focus_check)
            anchor.show()
            QTimer.singleShot(200, button.click)
            app.exec()
            return result
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            pixmap = QPixmap(640, 240)
            pixmap.fill(T.THEMES[mode]["background"])
            windows = [AnnotationWindow(pixmap, QPoint(120, 120), mode), PinWindow(pixmap)]
            for window in windows:
                window.show()
                app.processEvents()
                if isinstance(window, AnnotationWindow):
                    window.trigger_action("ocr")
                    controller = window._ocr
                else:
                    window._recognize()
                    controller = window._ocr_controller
                controller._request.started_at = monotonic()
                service.stage.emit(controller._request, "recognizing")
                app.processEvents()
                if isinstance(window, AnnotationWindow):
                    progress = window._toolbar._ocr_progress
                    assert progress.isVisible() and "正在识别文字" in progress.accessibleName()
                    assert "取消识别" in _visible_text(window) and "正在识别文字" not in _visible_text(window)
                elif "正在识别文字" not in _visible_text(window):
                    errors.append(f"{mode}/{type(window).__name__}: 无运行状态")
                controller.cancel()
                app.processEvents()
                if "已取消" not in _visible_text(window):
                    errors.append(f"{mode}/{type(window).__name__}: 无取消状态")
                controller.start(pixmap)
                service.finished.emit(controller._request, [], "验收用模型错误")
                app.processEvents()
                if "识别失败" not in _visible_text(window):
                    errors.append(f"{mode}/{type(window).__name__}: 无失败状态")
                controller.start(pixmap)
                controller._timer.timeout.emit()
                app.processEvents()
                if "文字识别响应超时" not in _visible_text(window):
                    errors.append(f"{mode}/{type(window).__name__}: 无超时状态")
                controller.start(pixmap)
                service.finished.emit(controller._request, [], "")
                app.processEvents()
                if "未识别到文字" not in _visible_text(window):
                    errors.append(f"{mode}/{type(window).__name__}: 无空结果状态")
                controller.start(pixmap)
                results = [OCRResult(QRect(20, 20, 180, 30), "识别反馈验收", 0.99)]
                service.finished.emit(controller._request, results, "")
                app.processEvents()
                text = _visible_text(window)
                # 截图里是可改的全文卡片（提示“点截图上的字”），贴图里是原图选字说明。
                if "已识别" not in text or not ("原图" in text or "截图" in text):
                    errors.append(f"{mode}/{type(window).__name__}: 识别完成后无可见提示：{text}")
                if isinstance(window, AnnotationWindow):
                    _workbench_button(window)
                    window.select_tool("arrow")
                    canvas = window._canvas
                    viewport = canvas.viewport()
                    QTest.mousePress(viewport, Qt.LeftButton, pos=QPoint(200, 80))
                    QTest.mouseMove(viewport, QPoint(300, 160))
                    QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(300, 160))
                    app.processEvents()
                    if controller.document is not None or window._text_layer is not None:
                        errors.append(f"{mode}/AnnotationWindow: 新标注未作废旧 OCR")
                    if canvas.tool_id != "arrow" or not window._options.isVisible():
                        errors.append(f"{mode}/AnnotationWindow: OCR 失效打断连续标注")
                    QTest.mousePress(viewport, Qt.LeftButton, pos=QPoint(400, 80))
                    QTest.mouseMove(viewport, QPoint(500, 160))
                    QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(500, 160))
                    marks = [item for item in canvas.scene().items() if getattr(item, "tool_id", "") == "arrow"]
                    if len(marks) != 2:
                        errors.append(f"{mode}/AnnotationWindow: OCR 后无法连续绘制两个图形")
                    # 同表格识别：打开全文复核后截图会话结束，复核窗口独立留下。
                    controller.start(window._render())
                    service.finished.emit(controller._request, results, "")
                    app.processEvents()
                    document = controller.document
                    closed = []
                    window.destroyed.connect(lambda: closed.append(True))
                    _workbench_button(window).click()
                    app.processEvents()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                    from ocr.controller import _windows as _detached
                    if not closed or not any(d.isVisible() and d.entry_document is document for d in _detached):
                        errors.append("全文按钮未打开独立复核窗口或未结束截图")
                    for dialog in list(_detached):
                        dialog.close()
                    app.processEvents()
                    continue
                window._allow_close = True
                window.close()
                app.processEvents()
    for error in errors:
        print("FAIL", error)
    print(f"OCR feedback: {'FAIL' if errors else 'PASS'}")
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
