"""翻译边界：本地独立进程、可取消、无 OCR 文档依赖、无下载代码。"""

import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from threading import Lock
import time
import zipfile

from .package import (
    CANDIDATE, TranslationError, check_cancel,
    install_package, verify_install,
)
from .package import TranslationCancelled as TranslationCancelled

QUALITY_APPROVED = False
# 仅独立试用构建显式改为 True；不读取用户设置/环境变量，不代表质量验收通过。
TRIAL_TRANSLATION_ENABLED = True
MAX_INPUT_CHARS = 3000
_TIMEOUT_SECONDS = 300
_END_MARKER = " [end of text]"
_INFERENCE_LOCK = Lock()

# 固定官方 tokenizer 模板；来源及 SHA 见 docs/hymt3-integration.md。
_CHAT_TEMPLATE = "{% if messages[0]['role'] == 'system' %}{% set loop_messages = messages[1:] %}{% set system_message = messages[0]['content'] %}<｜hy_begin▁of▁sentence｜>{{ system_message }}<｜hy_place▁holder▁no▁3｜>{% else %}{% set loop_messages = messages %}<｜hy_begin▁of▁sentence｜>{% endif %}{% for message in loop_messages %}{% if message['role'] == 'user' %}<｜hy_User｜>{{ message['content'] }}{% elif message['role'] == 'assistant' %}<｜hy_Assistant｜>{{ message['content'] }}<｜hy_place▁holder▁no▁2｜>{% endif %}{% endfor %}{% if add_generation_prompt %}<｜hy_Assistant｜>{% else %}<｜hy_place▁holder▁no▁8｜>{% endif %}"


def model_directory():
    if TRIAL_TRANSLATION_ENABLED:
        # 两个便携 EXE 共用旁置权重；不复制到用户目录，也不联网下载。
        root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        return root / ("translation" if getattr(sys, "frozen", False) else "translation-models")
    # 独立于便携程序位置，主程序换目录或升级后仍可发现同一用户的模型。
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise TranslationError("无法定位本机用户数据目录（LOCALAPPDATA）。")
        return Path(local) / "GridStruct" / "translation"
    return Path.home() / "Library" / "Application Support" / "GridStruct" / "translation"


def _host_platform():
    machine = platform.machine().lower()
    return f"{sys.platform}-{'x86_64' if machine in ('amd64', 'x86_64') else machine}"


def _prompt(text, target):
    # Hy-MT3 官方默认纯翻译任务；不要混用 Qwen 的 /no_think 或额外 system 指令。
    language = "英语" if target == "en" else "中文"
    return f"将以下文本翻译为{language}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"


def _run(executable, model, text, target, cancel):
    check_cancel(cancel)
    # 不将原文放进命令行；临时目录退出即清理，不启用 prompt cache 或持久日志。
    with tempfile.TemporaryDirectory(prefix="gridstruct-translation-") as temporary:
        prompt = Path(temporary) / "prompt.txt"
        prompt.write_text(_prompt(text, target), encoding="utf-8")
        template = Path(temporary) / "chat-template.jinja"
        template.write_bytes(_CHAT_TEMPLATE.encode("utf-8"))
        command = [str(executable), "-m", str(model), "-f", str(prompt),
                   "--offline", "--jinja", "--chat-template-file", str(template),
                   "--single-turn", "--simple-io",
                   # 指定社区权重误标 EOS=3（$）；按官方词表纠正，不改写权重。
                   "--override-kv", "tokenizer.ggml.eos_token_id=int:120020",
                   "--no-display-prompt", "--color", "off", "--log-colors", "off",
                   "--no-escape", "--device", "none",
                   "--no-op-offload", "--no-kv-offload", "--fit", "off", "-ngl", "0",
                   "--no-context-shift", "-c", "8192", "-n", "4096", "-t", "4",
                   "--temp", "0.7", "--top-p", "0.6", "--top-k", "20", "--min-p", "0",
                   # b12927 completion 拒绝 -1；用当前上下文大小明确覆盖重复惩罚窗口。
                   "--repeat-penalty", "1.05", "--repeat-last-n", "8192", "--seed", "42"]
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("LLAMA_", "GGML_"))}
        environment["LLAMA_CACHE"] = temporary
        # 清除开发环境的共享库覆盖；Windows frozen EXE 的 DLL 搜索顺序另需实机验收。
        environment.pop("LD_LIBRARY_PATH", None)
        environment.pop("DYLD_LIBRARY_PATH", None)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        process = subprocess.Popen(command, cwd=executable.parent, env=environment,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, creationflags=flags)
        deadline = time.monotonic() + _TIMEOUT_SECONDS
        try:
            while True:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise TranslationError("本机翻译超时。请缩短选中文字后重试。")
                try:
                    output, _diagnostics = process.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
        check_cancel(cancel)
        if process.returncode:
            raise TranslationError("本地翻译运行失败。请确认运行时与电脑兼容，并重新校验模型包。")
        result = output.decode("utf-8", errors="strict").rstrip()
        # completion 的预算耗尽也返回 0；只接收其 EOG 分支输出的终止标记。
        if not result.endswith(_END_MARKER):
            raise TranslationError("译文未完整生成，未提供复制结果。请缩短选中文字后重试。")
        result = result[:-len(_END_MARKER)].strip()
        # 纯翻译模型不应输出推理块；不要沿用 Qwen 的包装修补，掩盖模板不匹配。
        if result.startswith("<think>"):
            raise TranslationError("模型返回了额外推理内容，未提供译文。请重新尝试。")
        if not result:
            raise TranslationError("模型未生成译文，请缩短文字或重新尝试。")
        return result


class TranslationService:
    def __init__(self, root=None, *, package=CANDIDATE, evaluation=False):
        self._root = Path(root) if root is not None else None
        self.package = package
        # 正式版默认关闭；试用构建和开发验收均不改变质量结论，也不自动回退模型。
        self.enabled = QUALITY_APPROVED or TRIAL_TRANSLATION_ENABLED or evaluation

    @property
    def root(self):
        return self._root if self._root is not None else model_directory()

    def _check_enabled(self):
        if not self.enabled:
            raise TranslationError("离线翻译尚未通过质量验收，当前版本不开放。")

    def status(self):
        if not self.enabled:
            return "离线翻译尚未通过质量验收，当前版本不开放。"
        directory = self.root / self.package.package_id
        if (directory / "model.gguf").is_file():
            return "已发现 Hy-MT3 i1-Q3_K_M 离线模型；翻译前会校验。目标机验收尚未完成。"
        return "未安装离线翻译模型。请导入本版本支持的 Hy-MT3 i1-Q3_K_M 独立模型包。"

    def _check_platform(self):
        if _host_platform() != self.package.platform:
            raise TranslationError("当前离线模型包仅支持 Windows x64 CPU；此设备尚不支持安装或运行。")

    def install(self, package, cancel):
        self._check_enabled()
        self._check_platform()
        check_cancel(cancel)
        if not _INFERENCE_LOCK.acquire(blocking=False):
            raise TranslationError("另一个窗口正在安装或翻译，请待其结束或取消后重试。")
        try:
            return install_package(Path(package), self.root, self.package, cancel)
        except (OSError, zipfile.BadZipFile, ValueError, KeyError) as error:
            raise TranslationError("无法安装离线包：文件无效、空间不足或目录不可写。请检查后重试。") from error
        finally:
            _INFERENCE_LOCK.release()

    def translate(self, text, target, cancel):
        self._check_enabled()
        if not isinstance(text, str) or target not in ("en", "zh"):
            raise TranslationError("请提供文字并选择中英翻译方向。")
        if not text.strip():
            raise TranslationError("没有可翻译的文字。")
        if len(text) > MAX_INPUT_CHARS:
            raise TranslationError(f"文字超过 {MAX_INPUT_CHARS} 字，请选择较短片段。")
        # UTF-8 字节数是 tokenizer 输入 token 的保守上界，留足 4096 输出 token。
        if len(_prompt(text, target).encode("utf-8")) > 3800:
            raise TranslationError("本次文字超过模型上下文预算，请选择较短片段后重试。")
        check_cancel(cancel)
        self._check_platform()
        directory = self.root / self.package.package_id
        if not directory.exists():
            raise TranslationError("未安装离线翻译模型，请先导入经校验的独立模型包。")
        if not _INFERENCE_LOCK.acquire(blocking=False):
            raise TranslationError("另一个窗口正在翻译，请待其结束或取消后重试。")
        try:
            executable = verify_install(directory, self.package, cancel)
            return _run(executable, directory / "model.gguf", text, target, cancel)
        except (OSError, zipfile.BadZipFile, ValueError) as error:
            raise TranslationError("无法读取或运行离线模型，请检查安装目录和运行时。") from error
        finally:
            _INFERENCE_LOCK.release()
