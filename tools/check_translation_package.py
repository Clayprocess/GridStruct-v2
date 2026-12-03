"""微型合成包与假运行时的边界验收；不代表模型翻译质量或 Windows 实机验收。"""

from contextlib import ExitStack
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from translation import TranslationCancelled, TranslationError, TranslationService
from translation.package import ModelPackage, _members, verify_install
from translation import service as module


COUNT = 0


def expect_error(operation, kind=TranslationError):
    global COUNT
    try:
        operation()
    except kind:
        COUNT += 1
        return
    raise AssertionError(f"预期 {kind.__name__}，却接受了无效输入")


def check(value, message):
    global COUNT
    assert value, message
    COUNT += 1


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zip_bytes(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return stream.getvalue()


def fixture(base):
    script = (f"#!{sys.executable}\n" + r'''
import os
import hashlib
from pathlib import Path
import sys
import time
source = Path(sys.argv[sys.argv.index('-f') + 1]).read_text(encoding='utf-8')
assert 'SECRET_SYNTHETIC' not in ' '.join(sys.argv)
assert not any(key.startswith('LLAMA_ARG_') for key in os.environ)
assert '--offline' in sys.argv and '--no-display-prompt' in sys.argv
assert '--no-context-shift' in sys.argv and '--device' in sys.argv
assert 'none' == sys.argv[sys.argv.index('--device') + 1]
template = Path(sys.argv[sys.argv.index('--chat-template-file') + 1]).read_bytes()
assert hashlib.sha256(template).hexdigest() == 'b7491ec0e9c869dfce20f2176758099bf248d979dd05530ede99deb21698acee'
assert sys.argv[sys.argv.index('--override-kv') + 1] == 'tokenizer.ggml.eos_token_id=int:120020'
assert sys.argv[sys.argv.index('--top-p') + 1] == '0.6'
assert sys.argv[sys.argv.index('--repeat-penalty') + 1] == '1.05'
assert sys.argv[sys.argv.index('--repeat-last-n') + 1] == '8192'
assert '--presence-penalty' not in sys.argv and '--reasoning' not in sys.argv
assert source.startswith(('将以下文本翻译为英语，', '将以下文本翻译为中文，'))
assert '/no_think' not in source and '<source_text>' not in source
if 'CASE_WAIT' in source:
    time.sleep(20)
elif 'CASE_FAIL' in source:
    print('SECRET_SYNTHETIC_DIAGNOSTIC', file=sys.stderr)
    sys.exit(7)
elif 'CASE_TRUNCATE' in source:
    print('1. incomplete')
elif 'CASE_EMPTY' in source:
    print(' [end of text]')
elif 'CASE_THINK_EMPTY_ONLY' in source:
    print('<think>\n\n</think>\n\n [end of text]')
elif 'CASE_THINK_EMPTY' in source:
    print('<think>\n\n</think>\n\n1. Translation without thought. [end of text]')
elif 'CASE_THINK_NONEMPTY' in source:
    print('<think>Reasoning is not translation.</think>\n\n1. Translation. [end of text]')
elif 'CASE_UTF8' in source:
    sys.stdout.buffer.write(b'\xff [end of text]')
else:
    print('1. Synthetic translation -1,250.00; do not approve. [end of text]')
''').encode()
    model = b"SYNTHETIC GGUF FOR INTERFACE CHECKS ONLY"
    model_license, runtime_license = b"SYNTHETIC MODEL LICENSE", b"SYNTHETIC RUNTIME LICENSE"
    runtime = zip_bytes([("fake-completion", script), ("synthetic.dll", b"runtime dependency")])
    package = ModelPackage("synthetic-v1", sha(model), len(model), sha(runtime), len(runtime),
                           "fake-completion", module._host_platform(), sha(model_license), sha(runtime_license))
    entries = [("package.json", json.dumps({"schema": 1, "package_id": package.package_id}).encode()),
               ("model.gguf", model), ("runtime.zip", runtime),
               ("LICENSE-MODEL.txt", model_license), ("LICENSE-RUNTIME.txt", runtime_license)]
    source = base / "synthetic.zip"
    source.write_bytes(zip_bytes(entries))
    return package, source, entries


def check_install(base):
    package, source, entries = fixture(base)
    root = base / "installed"
    service = TranslationService(root, package=package, evaluation=True)
    check("未安装" in service.status(), "空目录必须报告未安装")
    check("完成" in service.install(source, threading.Event()), "完整包安装失败")
    directory = root / package.package_id
    check((directory / "model.gguf").read_bytes() == dict(entries)["model.gguf"], "模型内容发生改变")
    check("已发现" in TranslationService(root, package=package, evaluation=True).status(), "重建服务后未发现安装")
    check("复用" in service.install(source, threading.Event()), "同版本没有复用")
    check(not list(root.glob(".install-*")), "安装后残留暂存目录")
    before = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}

    for name, edit in (
        ("unknown", lambda es: [(key, b'{"schema":1,"package_id":"unknown"}' if key == "package.json" else value) for key, value in es]),
        ("corrupt-model", lambda es: [(key, b"x" * len(value) if key == "model.gguf" else value) for key, value in es]),
        ("corrupt-runtime", lambda es: [(key, b"x" * len(value) if key == "runtime.zip" else value) for key, value in es]),
        ("license", lambda es: [(key, b"unknown license" if key == "LICENSE-MODEL.txt" else value) for key, value in es]),
        ("zip-slip", lambda es: es + [("../escaped", b"bad")]),
        ("extra-file", lambda es: es + [("other.exe", b"bad")]),
    ):
        bad = base / f"{name}.zip"
        bad.write_bytes(zip_bytes(edit(entries)))
        separate = base / name
        invalid = TranslationService(separate, package=package, evaluation=True)
        expect_error(lambda: invalid.install(bad, threading.Event()))
        check(not (separate / package.package_id).exists(), f"{name} 暴露了不完整安装")
        check(not list(separate.glob(".install-*")), f"{name} 没有清理暂存目录")
        expect_error(lambda: service.install(bad, threading.Event()))
        check(before == {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()},
              f"导入 {name} 改变了已有有效安装")
    check(not (base / "escaped").exists(), "ZIP traversal 写到了目标之外")
    check(before == {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}, "独立失败改变了有效安装")

    cancelled = threading.Event()
    cancelled.set()
    expect_error(lambda: TranslationService(base / "cancelled", package=package, evaluation=True).install(source, cancelled), TranslationCancelled)
    check(not (base / "cancelled").exists(), "预先取消仍写入安装目录")

    # 在真实复制边界中断，不能把已复制一半的包公布为安装成功。
    import translation.package as packages
    original_copy = packages._copy
    copy_count = 0
    during = threading.Event()
    def cancel_copy(*args):
        nonlocal copy_count
        original_copy(*args)
        copy_count += 1
        during.set()
    with patch.object(packages, "_copy", cancel_copy):
        expect_error(lambda: TranslationService(base / "during", package=package, evaluation=True).install(source, during), TranslationCancelled)
    check(copy_count > 0 and not (base / "during" / package.package_id).exists(), "中途取消留下已安装标记")
    check(not list((base / "during").glob(".install-*")), "中途取消残留暂存目录")

    with patch.object(packages, "_copy", side_effect=OSError("synthetic disk full")):
        expect_error(lambda: TranslationService(base / "diskfull", package=package, evaluation=True).install(source, threading.Event()))
    check(not (base / "diskfull" / package.package_id).exists(), "写入失败公布了安装")
    check(not list((base / "diskfull").glob(".install-*")), "写入失败残留暂存目录")
    check(before == {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}, "失败改变了已有有效安装")

    executable = directory / "runtime" / package.executable
    original = executable.read_bytes()
    executable.write_bytes(original + b"# changed")
    expect_error(lambda: service.translate("SECRET_SYNTHETIC", "en", threading.Event()))
    executable.write_bytes(original)
    (directory / "runtime" / "unexpected.dll").write_bytes(b"unapproved")
    expect_error(lambda: service.translate("SECRET_SYNTHETIC", "en", threading.Event()))
    (directory / "runtime" / "unexpected.dll").unlink()
    for member in ("model.gguf", "runtime.zip", "LICENSE-RUNTIME.txt"):
        path = directory / member
        old = path.read_bytes()
        path.write_bytes(old + b"changed")
        expect_error(lambda: verify_install(directory, package, threading.Event()))
        path.write_bytes(old)
    # 已校验的完整新包可以修复损坏安装；提交失败必须把旧目录放回。
    model_path = directory / "model.gguf"
    model_path.write_bytes(b"damaged existing installation")
    damaged = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    original_rename = Path.rename
    def fail_commit(path, destination):
        if path.name == "payload":
            raise OSError("synthetic replacement failure")
        return original_rename(path, destination)
    with patch.object(Path, "rename", fail_commit):
        expect_error(lambda: service.install(source, threading.Event()))
    check(damaged == {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()},
          "替换失败没有恢复原目录")
    check(not list(root.glob(".replaced-*")) and not list(root.glob(".install-*")), "回滚后残留半成品")
    check("完成" in service.install(source, threading.Event()), "完整包没有修复损坏安装")
    check(before == {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()},
          "修复结果不等于已审核的包")
    check(not list(root.glob(".replaced-*")), "修复完成后残留旧备份")
    executable.chmod(0o700)
    return service, directory


def check_zip_paths():
    names = ["../outside", "/outside", "C:/outside", "file:ads", "folder\\file", "folder./file"]
    link = zipfile.ZipInfo("symlink")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for name in names + [link]:
        with zipfile.ZipFile(io.BytesIO(zip_bytes([(name, b"x")]))) as archive:
            expect_error(lambda: _members(archive, 100))
    with zipfile.ZipFile(io.BytesIO(zip_bytes([("A.dll", b"x"), ("a.dll", b"y")]))) as archive:
        expect_error(lambda: _members(archive, 100))


def check_process(service, directory):
    if os.name == "nt":
        print("SKIP: 合成 shebang 进程仅在 POSIX 执行；Windows 真实 EXE 仍待目标机验收")
        return
    real_popen = subprocess.Popen
    calls = []
    def capture(command, **kwargs):
        process = real_popen(command, **kwargs)
        calls.append((command, kwargs, process))
        return process
    with patch.object(module.subprocess, "Popen", capture), patch.dict(os.environ, {"LLAMA_ARG_LOG_FILE": "unwanted.log"}):
        result = service.translate("SECRET_SYNTHETIC", "en", threading.Event())
        check(result == "1. Synthetic translation -1,250.00; do not approve.", "结果没有移除运行时结束标记")
        command, kwargs, process = calls[-1]
        prompt = Path(command[command.index("-f") + 1])
        check("SECRET_SYNTHETIC" not in " ".join(command), "原文进入了 argv")
        check(not prompt.parent.exists(), "成功后没有清理原文临时目录")
        check(process.poll() == 0 and "LLAMA_ARG_LOG_FILE" not in kwargs["env"], "继承了运行时日志配置")

        for case in ("CASE_FAIL", "CASE_TRUNCATE", "CASE_EMPTY", "CASE_UTF8", "CASE_THINK_EMPTY",
                     "CASE_THINK_NONEMPTY", "CASE_THINK_EMPTY_ONLY"):
            expect_error(lambda: service.translate(case, "en", threading.Event()))
            command, _, process = calls[-1]
            prompt = Path(command[command.index("-f") + 1])
            check(process.poll() is not None and not prompt.parent.exists(), f"{case} 未完整收尾")

        with patch.object(module, "_TIMEOUT_SECONDS", .15):
            started = time.monotonic()
            expect_error(lambda: service.translate("CASE_WAIT", "en", threading.Event()))
            check(time.monotonic() - started < 2 and calls[-1][2].poll() is not None, "超时未终止进程")
            command = calls[-1][0]
            check(not Path(command[command.index("-f") + 1]).parent.exists(), "超时残留原文")

        cancel = threading.Event()
        timer = threading.Timer(.2, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            expect_error(lambda: service.translate("CASE_WAIT", "en", cancel), TranslationCancelled)
        finally:
            timer.cancel()
        check(time.monotonic() - started < 2 and calls[-1][2].poll() is not None, "取消未终止进程")
        command = calls[-1][0]
        check(not Path(command[command.index("-f") + 1]).parent.exists(), "取消残留原文")

    for text, target in (("", "en"), ("x", "de"), (None, "en"), ("x" * 3001, "en"), ("字" * 2000, "zh")):
        expect_error(lambda: service.translate(text, target, threading.Event()))
    check(not (directory / "runtime" / "unwanted.log").exists(), "落地了运行时日志")


def check_concurrency(service, directory):
    entered, release = threading.Event(), threading.Event()
    results = []
    def waiting_run(*args):
        entered.set()
        assert release.wait(2)
        return "synthetic waiting result"
    def translate():
        results.append(service.translate("Synthetic source", "en", threading.Event()))
    with patch.object(module, "_run", waiting_run):
        thread = threading.Thread(target=translate)
        thread.start()
        try:
            check(entered.wait(2), "翻译任务没有进入运行阶段")
            started = time.monotonic()
            expect_error(lambda: service.translate("Another source", "zh", threading.Event()))
            expect_error(lambda: service.install(directory / "unused.zip", threading.Event()))
            check(time.monotonic() - started < .5, "另一个窗口被阻塞等待锁")
        finally:
            release.set()
            thread.join(2)
        check(not thread.is_alive() and results == ["synthetic waiting result"], "第一个窗口任务被竞争操作影响")
    check(not module._INFERENCE_LOCK.locked(), "任务完成后未释放进程锁")


def check_disabled(service, directory):
    # 已装好合成包也不能绕过质量门槛；默认构造不得触发用户目录发现。
    root = directory.parent
    check((directory / "model.gguf").is_file(), "关闭边界验收需要先存在完整安装")
    boundaries = ((module, "model_directory"), (module, "verify_install"),
                  (module, "install_package"), (module, "_run"),
                  (module, "_host_platform"), (module.subprocess, "Popen"),
                  (Path, "exists"), (Path, "is_file"))
    with ExitStack() as stack:
        mocks = []
        for owner, name in boundaries:
            mocks.append(stack.enter_context(patch.object(
                owner, name, side_effect=AssertionError(f"关闭状态触发了 {name}"))))
        defaults = (TranslationService(),
                    TranslationService(root, package=service.package),
                    TranslationService(root, package=service.package, evaluation=False))
        for disabled in defaults:
            check(disabled.enabled is False, "普通入口默认开启了候选翻译")
            check("不开放" in disabled.status(), "普通入口没有说明功能未开放")
            expect_error(lambda: disabled.install(root / "synthetic.zip", threading.Event()))
            expect_error(lambda: disabled.translate("Existing installed model", "en", threading.Event()))
        for boundary in mocks:
            check(not boundary.called, "关闭状态仍调用了外部边界")
    check(service.enabled is True, "显式开发验收未开启")


def main():
    with tempfile.TemporaryDirectory(prefix="gridstruct-translation-check-") as temporary:
        base = Path(temporary)
        service, directory = check_install(base)
        check_zip_paths()
        check_process(service, directory)
        check_concurrency(service, directory)
        # 联合试用分支默认开启；另在同一测试中验证正式关闭门仍有效。
        with patch.object(module, "TRIAL_TRANSLATION_ENABLED", False):
            check_disabled(service, directory)
    print(f"PASS: {COUNT} 项安装、完整性、取消、超时与进程边界断言；合成接口测试，不代表翻译质量。")


if __name__ == "__main__":
    main()
