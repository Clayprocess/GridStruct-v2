"""路线 C 单用户安装包的跨平台构建契约，实际安装由 Windows runner 验收。"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from tools import build_installer as installer


@pytest.fixture
def bundle(tmp_path):
    bundle = tmp_path / "便携 源目录"
    icon = bundle / "_internal" / installer.ICON
    icon.parent.mkdir(parents=True)
    icon.write_bytes((installer.ROOT / installer.ICON).read_bytes())
    for name in installer.EXECUTABLES:
        (bundle / name).write_bytes(b"MZ")
    return bundle


def dry_run(bundle, output, *args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", Path(installer.__file__), "--dry-run",
         "--source-dir", bundle, "--output-dir", output, *args],
        capture_output=True, encoding="utf-8", check=False,
    )


def test_single_user_contract():
    script = installer.SCRIPT.read_text(encoding="utf-8")
    lines = script.splitlines()
    assert "AppId={{98DAB725-0C40-4465-BCD6-16E7E7FBBFCD}" in lines
    assert "PrivilegesRequired=lowest" in lines
    assert "PrivilegesRequiredOverridesAllowed" not in script
    assert r"DefaultDirName={localappdata}\GridStruct-V2" in lines
    assert "DisableDirPage=yes" in lines and "DisableProgramGroupPage=yes" in lines
    assert "CloseApplications=yes" in lines and "RestartApplications=no" in lines
    assert "[InstallDelete]" not in script and "[UninstallDelete]" not in script
    source, = [line for line in lines if line.startswith("Source:")]
    assert r'Excludes: "user-data,user-data\*"' in source and "recursesubdirs" in source
    assert r'Name: "{userprograms}\GridStruct V2"; Filename: "{app}\GridStruct-V2.exe"' in lines
    assert r'Name: "{userprograms}\GridStruct 文档识别"; Filename: "{app}\GridStruct-Doc.exe"' in lines
    assert r'Name: "{userdesktop}\GridStruct V2"; Filename: "{app}\GridStruct-V2.exe"; Tasks: desktopicon' in lines
    assert "postinstall skipifsilent" in script and "unchecked" not in script


def test_existing_pixshot_run_value_only_moves_with_the_app():
    script = installer.SCRIPT.read_text(encoding="utf-8")
    settings = (installer.ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    key = re.search(r'^_RUN_KEY = r"(.+)"$', settings, re.MULTILINE)[1]
    name = re.search(r'^_AUTOSTART_VALUE = "(.+)"$', settings, re.MULTILINE)[1]
    assert name == "PixShot" and f"RunKey = '{key}';" in script
    assert "[Registry]" not in script
    assert script.count("RegWriteStringValue(") == script.count("RegDeleteValue(") == 1
    read, steps = script.split("procedure CurStepChanged")
    install, uninstall = steps.split("procedure CurUninstallStepChanged")
    assert "Result := '';" in read and "if not RegQueryStringValue(HKCU, RunKey, 'PixShot', Command) then" in read
    assert "StringSplitEx(Command," in read and "RemoveQuotes(Args[0])" in read
    assert "ssPostInstall" in install and "SameText(ExtractFileName(AutostartTarget), 'GridStruct-V2.exe')" in install
    assert "RegWriteStringValue(HKCU, RunKey, 'PixShot'," in install
    assert r'''ExpandConstant('"{app}\GridStruct-V2.exe"')''' in install
    assert "usPostUninstall" in uninstall
    assert r"SameText(AutostartTarget, ExpandConstant('{app}\GridStruct-V2.exe'))" in uninstall
    assert "RegDeleteValue(HKCU, RunKey, 'PixShot')" in uninstall


@pytest.mark.parametrize("override", [None, "1.2.3-rc.4", "0.5.5-preview.1"])
def test_dry_run_renders_actual_script_without_compiler(bundle, tmp_path, monkeypatch, override):
    monkeypatch.setenv("ISCC_PATH", str(tmp_path / "missing.exe"))
    output = tmp_path / "安装 包"
    args = ("--version", override) if override else ()
    result = dry_run(bundle, output, *args)
    assert result.returncode == 0, result.stderr
    settings = (installer.ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    version = override or re.search(r'^_VERSION = "(.+)"', settings, re.MULTILINE)[1]
    script = result.stdout
    assert f"AppVersion={version}\n" in script
    assert f"VersionInfoVersion={version.partition('-')[0]}.0\n" in script
    assert f"OutputBaseFilename=GridStruct-V2-v{version}-Setup\n" in script
    assert f"SetupIconFile={installer.ROOT / installer.ICON}\n" in script
    assert f"OutputDir={output.resolve()}\n" in script
    assert rf'Source: "{bundle.resolve()}\*"' in script
    assert not output.exists()


@pytest.mark.parametrize("missing", [*installer.EXECUTABLES, Path("_internal") / installer.ICON])
def test_incomplete_bundle_is_rejected(bundle, tmp_path, missing):
    (bundle / missing).unlink()
    result = dry_run(bundle, tmp_path / "out")
    assert result.returncode != 0 and str(missing) in result.stderr


def test_rejects_invalid_version_and_recursive_output(bundle, tmp_path):
    invalid = dry_run(bundle, tmp_path / "out", "--version", "../0.5.4")
    assert invalid.returncode != 0 and "版本号应为数字点分格式" in invalid.stderr
    file = tmp_path / "file"
    file.touch()
    for output in (bundle / "out", file):
        result = dry_run(bundle, output)
        assert result.returncode != 0 and "输出目录" in result.stderr


def test_compiler_override_must_exist(monkeypatch, tmp_path):
    path = tmp_path / "ISCC.exe"
    monkeypatch.setenv("ISCC_PATH", str(path))
    with pytest.raises(FileNotFoundError, match="ISCC_PATH"):
        installer.find_iscc()
    path.touch()
    assert installer.find_iscc() == path


def test_compiler_searches_path_then_standard_install(monkeypatch, tmp_path):
    monkeypatch.delenv("ISCC_PATH", raising=False)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    installed = tmp_path / "Inno Setup 6/ISCC.exe"
    installed.parent.mkdir()
    installed.touch()
    monkeypatch.setattr(installer.shutil, "which", lambda name: str(tmp_path / name))
    assert installer.find_iscc() == tmp_path / "ISCC.exe"
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    assert installer.find_iscc() == installed


def test_only_as_invoker_is_accepted_in_every_manifest():
    manifest = (installer.ROOT / "app.manifest").read_bytes()
    installer.verify_manifest({24: {1: {0: manifest}}})
    for bad in (b"requireAdministrator", b"highestAvailable"):
        with pytest.raises(RuntimeError, match="asInvoker"):
            installer.verify_manifest({24: {1: {0: manifest, 1: manifest.replace(b"asInvoker", bad)}}})
    with pytest.raises(RuntimeError, match="清单"):
        installer.verify_manifest({})
