"""冻结前检查两份 PYZ 的收集范围，冻结后由构建脚本实跑两个入口。"""

import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tools import build_portable as portable
from tools.check_architecture import sources

ROOT = portable.ROOT


def test_spec_covers_lazy_exports_in_both_analyses(monkeypatch):
    # CI 静态检查不安装 PyInstaller；按源码枚举包内容，检查实际传给两个 Analysis 的参数。
    def submodules(package, **kwargs):
        if package == "rapidocr":
            return []
        assert kwargs == {"on_error": "raise"}
        return [".".join(p.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
                for p in ROOT.joinpath(*package.split(".")).rglob("*.py")]

    hooks = SimpleNamespace(collect_submodules=submodules, collect_data_files=Mock(return_value=[]),
                            copy_metadata=Mock(return_value=[]), collect_dynamic_libs=Mock(return_value=[]))
    analysis = Mock(return_value=SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[]))
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setattr(sys, "argv", ["pyinstaller", str(ROOT)])
    with patch.dict(os.environ, SystemRoot=str(ROOT)):
        runpy.run_path(str(ROOT / "gridstruct-v2.spec"), init_globals={
            "SPECPATH": str(ROOT), "Analysis": analysis, "PYZ": Mock(), "EXE": Mock(), "COLLECT": Mock(),
        })
    required = set()
    for path in sources(ROOT):
        if path.name != "__init__.py":
            continue
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        package = ".".join(path.parent.parts)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
                required.update(f"{package}.{p.stem}" for p in (ROOT / path.parent).glob("*.py")
                                if p.name != "__init__.py")
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_EXPORTS" for t in node.targets):
                required.update(f"{package}.{module}" for module, _ in ast.literal_eval(node.value).values())
    assert "table.controller" in required
    assert {Path(c.args[0][0]).name for c in analysis.call_args_list} == {"main.py", "document_main.py"}
    for call in analysis.call_args_list:
        assert not required.difference(call.kwargs["hiddenimports"])


@pytest.mark.parametrize("entry", ["main.py", "document_main.py"])
def test_import_smoke_entry(entry, tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    subprocess.run([sys.executable, ROOT / entry, "--smoke-check-imports"], cwd=tmp_path,
                   env=env, timeout=30, check=True)
    assert not list(tmp_path.iterdir())

    # 模拟 v0.4.0 的 PYZ 漏装；不能仅 import table 后就误报成功。
    probe = ("import runpy,sys; sys.modules['table.controller']=None; "
             "runpy.run_path(sys.argv.pop(1), run_name='__main__')")
    report = tmp_path / "imports.log"
    if entry == "document_main.py":
        env["GRIDSTRUCT_SMOKE_ERROR"] = str(report)
    result = subprocess.run([sys.executable, "-c", probe, entry, "--smoke-check-imports"],
                            cwd=ROOT, env=env, timeout=30, capture_output=True)
    trace = report.read_bytes() if entry == "document_main.py" else result.stderr
    assert result.returncode == 1 and b"Traceback" in trace and b"table.controller" in trace


def test_build_runs_both_exes_and_reports_windowed_failure(tmp_path):
    bundle = tmp_path / "GridStruct-V2"
    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        portable.verify_frozen_imports(bundle, tmp_path)
    assert [c.args[0] for c in run.call_args_list] == [
        [bundle / name, "--smoke-check-imports"] for name in ("GridStruct-V2.exe", "GridStruct-Doc.exe")]
    for call in run.call_args_list:
        assert call.kwargs["timeout"] == 30 and call.kwargs["cwd"] == bundle
        assert call.kwargs["env"]["QT_QPA_PLATFORM"] == "offscreen"

    def missing_module(command, *, env, **kwargs):
        Path(env["GRIDSTRUCT_SMOKE_ERROR"]).write_text("ModuleNotFoundError: table.controller", encoding="utf-8")
        return SimpleNamespace(returncode=1)

    with patch.object(subprocess, "run", missing_module), pytest.raises(RuntimeError, match="table.controller"):
        portable.verify_frozen_imports(bundle, tmp_path)
