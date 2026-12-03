"""Windows 最小真实 CPU smoke；只用预置模型与一条合成句，不做质量评分。

在独立、干净的试用 checkout 中运行；不下载、不安装/复制模型，不 mock 任何服务或推理。
默认 Qt offscreen 仅证明 Qt 复制动作；--qt-platform windows 才使用原生 Windows 剪贴板。
此脚本运行源码入口，不等于 frozen EXE 或完整截图/热键/可见桌面端到端验收。
记录线程受限的真实核心冷启动后，GUI 复用预热会话；不宣称默认配置的 GUI 冷启动通过。
"""

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import traceback

SOURCE = "This is a synthetic translation test for $12."
PACKAGE_ID = "hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v1"
MODEL_SHA = "41d295931796d3f82a24268646f87911b9dc360ebc1dc06fa310f0453e3a5a66"
RUNTIME_SHA = "b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d"

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, required=True)
parser.add_argument('--expected-sha', required=True)
parser.add_argument('--model-root', type=Path, required=True,
                    help='预置包的父目录，例如 portable/GridStruct-V2/translation')
parser.add_argument('--output', type=Path, required=True, help='必须尚不存在的新证据目录')
parser.add_argument('--qt-platform', choices=('offscreen', 'windows'), default='offscreen')
parser.add_argument('--require-default-discovery', action='store_true')
args = parser.parse_args()
args.repo = args.repo.resolve()
args.model_root = args.model_root.resolve()
args.output = args.output.resolve()
if sys.platform != 'win32' or platform.machine().lower() not in ('amd64', 'x86_64'):
    raise SystemExit('本 smoke 只允许 Windows x64 CPU，不在其他目标上替代执行。')
if not (args.repo / '.git').exists():
    raise SystemExit('需要独立 Git checkout；拒绝向上发现其他仓库。')
top = subprocess.check_output(['git', '-C', str(args.repo), 'rev-parse', '--show-toplevel'], text=True).strip()
if Path(top).resolve() != args.repo:
    raise SystemExit('Git 仓库根目录与 --repo 不一致。')
sha = subprocess.check_output(['git', '-C', str(args.repo), 'rev-parse', 'HEAD'], text=True).strip()
if sha != args.expected_sha:
    raise SystemExit(f'候选 SHA 不符：{sha}')
if subprocess.check_output(['git', '-C', str(args.repo), 'status', '--porcelain', '--untracked-files=no'], text=True).strip():
    raise SystemExit('候选有未提交的 tracked 改动，不能归属于固定 SHA。')
if (args.repo / 'user-data').exists():
    raise SystemExit('请使用没有 user-data 的独立 runner checkout；不访问已有用户设置。')
args.output.mkdir(parents=True, exist_ok=False)
os.environ['QT_QPA_PLATFORM'] = args.qt_platform
sys.path.insert(0, str(args.repo))

evidence = {
    'status': 'started', 'source_sha': sha, 'synthetic_source': SOURCE,
    'smoke_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    'platform': platform.platform(), 'machine': platform.machine(), 'python': sys.version,
    'qt_platform': args.qt_platform, 'quality_scored': False, 'frozen_exe_tested': False,
    'full_screenshot_hotkey_flow_tested': False, 'model_download_or_install_performed': False,
    'source_files_sha256': {name: hashlib.sha256((args.repo / name).read_bytes()).hexdigest()
                          for name in ('translation/service.py', 'translation/package.py', 'annotate/window.py')},
    'llama_processes': [],
}


def write_evidence():
    (args.output / 'result.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')


def windows_arguments(command):
    # Windows Popen 的审计事件给出拼接后的命令行，不能按 POSIX argv 处理。
    import ctypes
    from ctypes import wintypes
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    arguments = parse(command, ctypes.byref(count))
    if not arguments:
        raise ctypes.WinError()
    try:
        return [arguments[index] for index in range(count.value)]
    finally:
        free(arguments)


def audit(event, values):
    # 只观察真正的进程创建事件，不包装或替换 subprocess.Popen。
    if event == 'subprocess.Popen':
        executable, command, cwd, _environment = values
        arguments = windows_arguments(command) if isinstance(command, str) else list(command)
        program = str(executable or arguments[0])
        if Path(program).name.lower() == 'llama-completion.exe':
            evidence['llama_processes'].append({'executable': program,
                                               'command': arguments, 'cwd': str(cwd)})


sys.addaudithook(audit)


def main():
    from PySide6.QtCore import QPoint, Qt, QThreadPool, QTimer, qVersion
    from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPixmap
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from annotate import AnnotationWindow
    from styles import apply_theme
    from translation import TranslationService
    from translation.package import CANDIDATE
    from translation import service as service_module

    assert service_module.TRIAL_TRANSLATION_ENABLED is True, '必须使用已提交的独立试用开关'
    assert service_module.QUALITY_APPROVED is False, 'smoke 不得升级为质量批准'
    assert CANDIDATE.package_id == PACKAGE_ID
    assert (CANDIDATE.model_sha256, CANDIDATE.model_size) == (MODEL_SHA, 951023424)
    assert (CANDIDATE.runtime_sha256, CANDIDATE.runtime_size) == (RUNTIME_SHA, 25565576)
    assert CANDIDATE.platform == 'win32-x86_64'
    directory = args.model_root / PACKAGE_ID
    assert directory.is_dir(), f'预置包不存在：{directory}'
    default_service = TranslationService()
    default_discovery = default_service.root.resolve() == args.model_root
    if args.require_default_discovery:
        assert default_discovery, f'默认目录为 {default_service.root}，与预置目录不一致'
    service = default_service if default_discovery else TranslationService(root=args.model_root)
    assert type(service) is TranslationService and service.enabled
    evidence.update(default_discovery=default_discovery,
                    explicit_model_root_injected=not default_discovery,
                    model_root=str(args.model_root), verified_contract=asdict(CANDIDATE), qt=qVersion())

    # 仅在已确认的新 checkout 创建运行数据，避免首次启动读取用户旧注册表设置。
    data = args.repo / 'user-data'
    data.mkdir()
    (data / 'settings.ini').write_text('[General]\nconfig_version=1\n\n[ocr]\ndirect_copy=false\nauto_pin=false\n', encoding='utf-8')
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, 'light')
    # Windows offscreen 不保证枚举系统字体；真实 OCR 需要真实字形。
    font_id = QFontDatabase.addApplicationFont(str(Path(os.environ['WINDIR']) / 'Fonts' / 'segoeui.ttf'))
    assert font_id >= 0, '无法加载 Windows Segoe UI 合成测试字体'
    font_family = QFontDatabase.applicationFontFamilies(font_id)[0]
    sample_argv = [r'C:\合成 测试\llama-completion.exe', '-m', r'C:\模型 文件\model.gguf']
    assert windows_arguments(subprocess.list2cmdline(sample_argv)) == sample_argv
    ann = None

    def wait_until(predicate, seconds, label):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(25)
            app.processEvents()
            # PySide 的原生等待不保证给 Python OCR/翻译 worker 让出 GIL。
            time.sleep(0.01)
        assert predicate(), f'{label}超时'

    try:
        pixmap = QPixmap(900, 150)
        pixmap.fill('white')
        painter = QPainter(pixmap)
        painter.setPen('black')
        font = QFont(font_family)
        font.setPixelSize(26)
        painter.setFont(font)
        painter.drawText(QPoint(30, 80), SOURCE)
        painter.end()
        assert pixmap.save(str(args.output / 'synthetic-source.png'))
        from tools.ocr_smoke_setup import warm_ocr
        from ocr import OCREngine
        warmed_engine = warm_ocr(pixmap.toImage(), evidence, write_evidence)
        if default_discovery:
            ann = AnnotationWindow(pixmap, QPoint(40, 40), 'light', longshot=False)
            assert type(ann._translation_service) is TranslationService
            assert ann._translation_service._root is None
        else:
            ann = AnnotationWindow(pixmap, QPoint(40, 40), 'light', longshot=False, translation_service=service)
            assert ann._translation_service is service
        ann.show()
        ann.activateWindow()
        QTest.qWait(250)
        ocr_button = ann._toolbar._buttons['ocr']
        assert ocr_button.isVisible() and ocr_button.isEnabled()
        def recognize(button, label):
            started = time.monotonic()
            QTest.mouseClick(button, Qt.LeftButton)
            wait_until(lambda: not ann._ocr.running, 180, label)
            evidence.setdefault('ocr_attempts', []).append({
                'action': label, 'state': str(ann._ocr.state),
                'elapsed_seconds': round(time.monotonic() - started, 2),
            })
            print(evidence['ocr_attempts'][-1], flush=True)

        recognize(ocr_button, '已预热真实 OCR（单次，不重试）')
        assert OCREngine()._engine is warmed_engine, 'GUI 必须复用已核实线程参数的真实会话'
        assert str(ann._ocr.state) == 'completed', f'预热后真实 GUI OCR 失败：{ann._ocr.state}'
        document = ann._toolbar.ocr_document
        assert document is not None and document.raw_results, str(ann._ocr.state)
        editor = ann._toolbar.ocr_editor
        assert editor.isVisible() and editor.toPlainText().strip()
        editor.setFocus()
        QTest.keyClick(editor, Qt.Key_A, Qt.ControlModifier)
        app.processEvents()
        source = editor.textCursor().selectedText().replace('\u2029', '\n')
        assert source.strip() and source == editor.toPlainText()
        assert ann._translation_selection[0] == 'editor'
        before_document = document.to_payload()
        before_pixels = ann._render().toImage()
        before_history = (ann._canvas._undo.index(), ann._canvas._undo.count())
        evidence['recognized_source'] = source
        translate_button = ann._toolbar.ocr_translate
        assert translate_button.isVisible() and translate_button.isEnabled()
        QTest.mouseClick(translate_button, Qt.LeftButton)
        wait_until(lambda: ann._translation_card is not None, 10, '原地翻译卡打开')
        card = ann._translation_card
        assert card._text == source and card._source.toPlainText() == source
        wait_until(lambda: card._worker is None, 420, '真实 Hy-MT3 CPU 翻译')
        translated = card._result.toPlainText()
        assert translated.strip() and card._copy.isEnabled() and card._copy.isVisible(), card._status.text()
        assert len(evidence['llama_processes']) == 1, evidence['llama_processes']
        invocation = evidence['llama_processes'][0]
        assert Path(invocation['executable']).resolve() == (directory / 'runtime' / CANDIDATE.executable).resolve()
        command = invocation['command']
        for option, value in (('--device', 'none'), ('-ngl', '0'), ('--fit', 'off'),
                              ('--override-kv', 'tokenizer.ggml.eos_token_id=int:120020')):
            assert command[command.index(option) + 1] == value, (option, command)
        for option in ('--offline', '--no-op-offload', '--no-kv-offload'):
            assert option in command, option
        assert Path(command[command.index('-m') + 1]).resolve() == (directory / 'model.gguf').resolve()
        assert SOURCE not in ' '.join(command) and source not in ' '.join(command)
        app.clipboard().setText('SYNTHETIC-SMOKE-SENTINEL')
        QTest.mouseClick(card._copy, Qt.LeftButton)
        app.processEvents()
        assert app.clipboard().text() == translated
        assert document.to_payload() == before_document and editor.toPlainText() == source
        assert card._source.toPlainText() == source
        assert ann._render().toImage() == before_pixels
        assert (ann._canvas._undo.index(), ann._canvas._undo.count()) == before_history
        assert ann.isVisible(), '翻译意外关闭原地截图窗口'
        assert card.grab().save(str(args.output / 'qt-translation-card.png'))
        evidence.update(status='passed', translated_text=translated,
                        copy_action_matches_result=True, source_document_unchanged=True,
                        source_pixels_unchanged=True, annotation_history_unchanged=True,
                        real_ocr_used=True, real_translation_service_used=True,
                        real_llama_cpu_process_observed=True,
                        clipboard_scope='Windows QPA system clipboard' if args.qt_platform == 'windows'
                                        else 'Qt offscreen clipboard only')
        print('PASS one synthetic sentence: real OCR button → OCR-card selection → translation button → real Hy-MT3 CPU → copy')
        print('LIMIT: source entry smoke only; no frozen EXE, physical desktop/hotkey acceptance, or translation quality scoring')
    finally:
        if ann is not None:
            ann._ocr.cancel()
            if ann._translation_card is not None:
                ann._translation_card.close()
            ann.close()
        assert QThreadPool.globalInstance().waitForDone(15000), '翻译取消后线程未结束'
        QTimer.singleShot(0, lambda: app.exit(0))
        app.exec()


try:
    main()
except Exception as error:
    evidence.update(status='failed', error=str(error), traceback=traceback.format_exc())
    write_evidence()
    raise
else:
    write_evidence()
