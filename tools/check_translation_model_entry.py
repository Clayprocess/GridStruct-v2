"""试用构建普通入口 + 真实服务 + 合成包验收；不代表模型质量或 Windows 验收。"""

from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ocr import OCRDocument, OCRResult, OCRReviewPane
from styles import apply_theme
from translation import TranslationDialog, TranslationService
from translation import service as service_module
from translation.package import CANDIDATE, ModelPackage
from tools.check_translation_package import fixture, zip_bytes

OUTPUT = ROOT / ".scratch" / "translation-model-entry"
OLD_QWEN_ID = "qwen3-0.6b-q8_0-llama-b12927-win-x64-v1"
COUNT = 0


def check_candidate():
    expected = ModelPackage(
        "hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v1",
        "41d295931796d3f82a24268646f87911b9dc360ebc1dc06fa310f0453e3a5a66",
        951023424,
        "b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d",
        25565576,
        "llama-completion.exe",
        "win32-x86_64",
        "974b62424d5627567283a4808181293e3ea53894cea7e75341d8e9f5f1b874cc",
        "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d",
    )
    check(CANDIDATE == expected, "固定 Hy-MT3 社区 i1-Q3_K_M ID/大小/权重哈希/许可证/运行时契约一致")
    check(TranslationService().package == expected, "默认服务绑定固定 Hy 候选；没有旧 Qwen 自动回退")


def check(value, message):
    global COUNT
    assert value, message
    COUNT += 1
    print(f"PASS {COUNT}: {message}")


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def wait(app, condition):
    deadline = monotonic() + 8
    while not condition() and monotonic() < deadline:
        QTest.qWait(10)
        flush(app)
    check(condition(), "后台真实服务任务已结束")


def click_operation(app, dialog, button, source=None):
    if source is None:
        QTest.mouseClick(button, Qt.LeftButton)
    else:
        with patch("translation.dialog.QFileDialog.getOpenFileName", return_value=(str(source), "")) as chooser:
            QTest.mouseClick(button, Qt.LeftButton)
        check(chooser.call_count == 1, "实点导入按钮调用文件选择器；仅替换所选路径")
    wait(app, lambda: dialog._worker is None)


def open_from_pane(app, pane):
    before = set(pane.findChildren(TranslationDialog))
    QTest.mouseClick(pane._translate, Qt.LeftButton)
    flush(app)
    opened = set(pane.findChildren(TranslationDialog)) - before
    check(len(opened) == 1, "实点 OCR 正式翻译入口打开一个真实 TranslationDialog")
    return opened.pop()


def package_with_id(package, entries, package_id, path):
    package = replace(package, package_id=package_id)
    updated = [(name, json.dumps({"schema": 1, "package_id": package_id}).encode()
                if name == "package.json" else content) for name, content in entries]
    path.write_bytes(zip_bytes(updated))
    return package, updated


def files(directory):
    return {str(path.relative_to(directory)): path.read_bytes()
            for path in directory.rglob("*") if path.is_file()}


def check_entry(app, base):
    fixture_package, _, entries = fixture(base)
    package, entries = package_with_id(fixture_package, entries, CANDIDATE.package_id, base / "candidate.zip")
    check(package.package_id != OLD_QWEN_ID, "新候选的安装标识与旧 Qwen 独立")
    check(package.model_size < 1024, "仅微型合成模型字节；没有真实权重下载或推理")
    installed = base / "installed"
    service = TranslationService(installed, package=package)
    check(service.enabled and not service_module.QUALITY_APPROVED,
          "试用构建常量开启普通构造；正式质量门仍未通过")
    document = OCRDocument([OCRResult(QRect(0, 0, 300, 24), "合成 OCR 原始证据，不得覆盖。", .99)])
    draft = "SECRET_SYNTHETIC：这是编辑草稿，不得覆盖；金额 -1250.00。"
    document.set_draft(draft)
    pane = OCRReviewPane(document, None, translation_service=service)
    pane.resize(1000, 600)
    pane.show()
    flush(app)
    check(pane._translate.isVisible(), "试用构建的普通 OCR 入口可见；未传 evaluation=True")
    dialog = open_from_pane(app, pane)
    check(dialog._service is service, "OCR 与翻译窗口复用同一真实服务")
    check(dialog._source.toPlainText() == draft, "正式入口读取当前草稿的不可变快照")
    check("未安装" in dialog._status.text(), "空模型目录显示未安装")
    click_operation(app, dialog, dialog._translate)
    check("未安装" in dialog._status.text(), "实点翻译经真实服务返回未安装提示")
    check(not dialog._result.toPlainText() and not dialog._copy.isEnabled(), "未安装不提供译文和复制")

    old_source = base / "old-qwen.zip"
    old_package, _ = package_with_id(fixture_package, entries, OLD_QWEN_ID, old_source)
    TranslationService(installed, package=old_package).install(old_source, Event())
    old_before = files(installed / OLD_QWEN_ID)
    check("未安装" in service.status(), "存在完整旧 Qwen 包仍不被发现为新 Hy 包")
    click_operation(app, dialog, dialog._import, old_source)
    check("不受当前版本支持" in dialog._status.text(), "实点导入旧 Qwen ID 明确拒绝")
    check(not (installed / package.package_id).exists(), "旧包拒绝后未产生新候选安装")

    damaged = base / "damaged.zip"
    damaged.write_bytes(zip_bytes([(name, b"x" * len(content) if name == "model.gguf" else content)
                                  for name, content in entries]))
    click_operation(app, dialog, dialog._import, damaged)
    check("校验失败" in dialog._status.text(), "相同大小的损坏模型经真实 SHA 校验拒绝")
    check(not (installed / package.package_id).exists(), "损坏包不暴露为已安装")
    click_operation(app, dialog, dialog._import, base / "candidate.zip")
    check("安装完成" in dialog._status.text(), "实点导入完成真实 staging/校验/发布")
    directory = installed / package.package_id
    check((directory / "model.gguf").read_bytes() == dict(entries)["model.gguf"], "安装内容等于已校验合成权重")
    check("已发现" in service.status(), "安装后同一服务发现模型")
    before = files(directory)
    inode = directory.stat().st_ino
    click_operation(app, dialog, dialog._import, base / "candidate.zip")
    check("复用" in dialog._status.text(), "再次实点导入校验后复用")
    check(files(directory) == before and directory.stat().st_ino == inode, "复用保持文件字节与目录身份")
    click_operation(app, dialog, dialog._import, damaged)
    check("校验失败" in dialog._status.text(), "已有安装也不能绕过新导入包的 SHA 校验")
    check(files(directory) == before, "损坏导入不影响已有有效安装")
    check(files(installed / OLD_QWEN_ID) == old_before, "新候选的安装/失败没有改写旧 Qwen")
    check(not list(installed.glob(".install-*")), "安装与拒绝流程均无暂存残留")

    restarted = TranslationService(installed, package=package)
    check("已发现" in restarted.status(), "重新构造真实服务仍发现同一安装")
    dialog.close()
    flush(app)
    pane.close()
    pane.deleteLater()
    flush(app)
    pane = OCRReviewPane(document, None, translation_service=restarted)
    pane.resize(1000, 600)
    pane.show()
    flush(app)
    dialog = open_from_pane(app, pane)
    check("已发现" in dialog._status.text(), "重建后的正式窗口展示共享安装状态")

    # 合成 POSIX shebang 需要执行位；不改变已校验字节，不模拟 Windows EXE。
    executable = directory / "runtime" / package.executable
    executable.chmod(0o700)
    calls = []
    real_popen = subprocess.Popen

    def capture(command, **kwargs):
        prompt = Path(command[command.index("-f") + 1])
        calls.append((command, prompt, prompt.read_text(encoding="utf-8")))
        return real_popen(command, **kwargs)

    with patch.object(service_module.subprocess, "Popen", capture):
        click_operation(app, dialog, dialog._translate)
    check(len(calls) == 1, "实点翻译只启动一次合成运行时子进程")
    command, prompt, prompt_text = calls[0]
    check(Path(command[0]) == executable, "运行的只是已校验合成包脚本")
    check(draft in prompt_text and "SECRET_SYNTHETIC" not in " ".join(command), "源文字通过临时提示文件传入，未进入 argv")
    check(not prompt.exists(), "翻译结束清理含合成文字的临时提示文件")
    expected = "1. Synthetic translation -1,250.00; do not approve."
    check(dialog._result.toPlainText() == expected, "真实进程输出经服务清理终止标记后显示；非真实翻译")
    check(dialog._copy.isEnabled(), "只有合成进程成功后允许复制")
    QTest.mouseClick(dialog._copy, Qt.LeftButton)
    check(app.clipboard().text() == expected, "实点复制仅复制译文")
    check(document.draft == draft and document.raw_results[0].text == "合成 OCR 原始证据，不得覆盖。", "导入/翻译/复制未改写草稿或 OCR 原始证据")
    dialog.close()
    pane.close()
    pane.deleteLater()
    flush(app)


def check_default_gate(app):
    def forbidden(*args, **kwargs):
        raise AssertionError("默认 gate 不应探测目录、校验安装或启动进程")

    with ExitStack() as patches:
        check(not service_module.TRIAL_TRANSLATION_ENABLED and not service_module.QUALITY_APPROVED,
              "退出试用构建模拟后，两项编译时常量均恢复 False")
        for name in ("model_directory", "verify_install", "install_package"):
            patches.enter_context(patch.object(service_module, name, forbidden))
        patches.enter_context(patch.object(service_module.subprocess, "Popen", forbidden))
        service = TranslationService()
        check(not service.enabled, "真实默认 QUALITY_APPROVED gate 保持关闭")
        pane = OCRReviewPane(OCRDocument([]), None, translation_service=service)
        pane.show()
        flush(app)
        check(not pane._translate.isVisible(), "默认 OCR 正式入口隐藏")
        dialog = TranslationDialog("合成默认关闭检查", service=service)
        dialog.show()
        check(not dialog._translate.isEnabled() and not dialog._import.isEnabled(), "默认翻译/导入按钮禁用")
        QTest.mouseClick(dialog._translate, Qt.LeftButton)
        QTest.mouseClick(dialog._import, Qt.LeftButton)
        check(dialog._worker is None and "尚未通过" in dialog._status.text(), "默认按钮不触碰模型目录、安装或推理")
        dialog.close()
        pane.close()
        pane.deleteLater()
        flush(app)


def main():
    if os.name == "nt":
        raise SystemExit("此合成脚本使用 POSIX shebang；Windows EXE 行为仍待目标机验收。")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    apply_theme(app, "light")
    with tempfile.TemporaryDirectory(prefix="run-", dir=OUTPUT) as folder:
        base = Path(folder)
        settings = QSettings(str(base / "settings.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings), patch.object(tempfile, "tempdir", folder):
            check_candidate()
            # 仅在验收进程模拟独立试用构建；不修改源码，也不提供环境变量入口。
            with patch.object(service_module, "TRIAL_TRANSLATION_ENABLED", True):
                check_entry(app, base)
            with patch.object(service_module, "TRIAL_TRANSLATION_ENABLED", False):
                check_default_gate(app)
    print(f"PASS {COUNT} assertions; real UI/service/install, synthetic package/process only; not Windows or model quality acceptance")


if __name__ == "__main__":
    main()
