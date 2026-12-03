"""仅 CI 合成一句的真实服务诊断；无 GUI/OCR，不改变子进程结果或失败门禁。"""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from translation import TranslationError, TranslationService
from translation import service
from tools.trial_translation_bundle import require_trial_event, sha256

SOURCE = "This is a synthetic translation test for $12."


@contextmanager
def observe_process(record):
    """只包裹真实 communicate；超时、原字节与退出码原样交还服务。"""
    original = subprocess.Popen

    class ObservedProcess(original):
        def __init__(self, command, **kwargs):
            prompt = Path(command[command.index("-f") + 1])
            if prompt.read_text(encoding="utf-8") != service._prompt(SOURCE, "zh"):
                raise RuntimeError("诊断只允许固定合成原文。")
            self._redactions = [str(value) for value in command
                                if str(value).endswith((".gguf", ".exe", ".txt", ".jinja"))]
            super().__init__(command, **kwargs)

        def communicate(self, *args, **kwargs):
            output, errors = super().communicate(*args, **kwargs)
            tail = (errors or b"")[-8192:].decode("utf-8", errors="replace")
            for value in self._redactions:
                tail = tail.replace(value, "<path omitted>")
            tail = re.sub(r"(?im)^.*(?:command line|command:|argv).*$", "<command omitted>", tail)
            record.update(returncode=self.returncode,
                          returncode_hex=f"0x{self.returncode & 0xffffffff:08X}",
                          stderr_tail=tail, stdout_bytes=len(output or b""))
            return output, errors

    with patch.object(service.subprocess, "Popen", ObservedProcess):
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    head = require_trial_event()
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise RuntimeError("CI 诊断必须在 Windows x64 运行；不能把 Mac 证据当成 Windows。")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result = {"source_sha": head, "platform": platform.platform(), "machine": platform.machine(),
              "synthetic_source": SOURCE, "gui_or_ocr": False, "quality_scored": False,
              "service_sha256": sha256(ROOT / "translation/service.py"), "process": {}}
    instance = TranslationService(root=args.model_root.resolve())
    runtime = instance.root / instance.package.package_id / "runtime"
    result["cpu_variants"] = sorted(path.name for path in runtime.glob("ggml-cpu-*.dll"))
    try:
        with observe_process(result["process"]):
            translated = instance.translate(SOURCE, "zh", Event())
        result.update(status="passed", translation_nonempty=bool(translated.strip()))
        if not translated.strip():
            raise RuntimeError("合成翻译为空。")
    except (TranslationError, OSError, RuntimeError) as error:
        result.update(status="failed", service_error=str(error))
        raise
    finally:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Process diagnostic: {result.get('status')}; exit={result['process'].get('returncode')}; {args.output}")


if __name__ == "__main__":
    main()
