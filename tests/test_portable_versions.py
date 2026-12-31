import ast
import sys
from unittest.mock import patch

import pytest

from tools import build_portable as portable


NAMES = ("GridStruct-V2.exe", "GridStruct-Doc.exe", "GridStruct-Updater.exe")


def test_version_files(tmp_path):
    portable.write_version_files(tmp_path, "1.2.3")
    assert portable.EXECUTABLES == NAMES
    for name in NAMES:
        tree = ast.parse((tmp_path / (name[:-4] + ".txt")).read_text(encoding="utf-8"), mode="eval")
        fields = {node.args[0].value: node.args[1].value for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and node.func.id == "StringStruct"}
        assert fields["OriginalFilename"] == name
        assert fields["ProductName"] == "GridStruct V2"
        assert fields["ProductVersion"] == fields["FileVersion"] == "1.2.3"
        fixed = tree.body.keywords[0].value
        assert {kw.arg: ast.literal_eval(kw.value) for kw in fixed.keywords} == {
            "filevers": (1, 2, 3, 0), "prodvers": (1, 2, 3, 0)}


def test_prerelease_version_files_keep_string_and_numeric_resource(tmp_path):
    portable.write_version_files(tmp_path, "0.5.4-preview.1.2")
    tree = ast.parse((tmp_path / "GridStruct-V2.txt").read_text(encoding="utf-8"), mode="eval")
    fields = {node.args[0].value: node.args[1].value for node in ast.walk(tree)
              if isinstance(node, ast.Call) and node.func.id == "StringStruct"}
    fixed = tree.body.keywords[0].value
    assert fields["ProductVersion"] == fields["FileVersion"] == "0.5.4-preview.1.2"
    assert {kw.arg: ast.literal_eval(kw.value) for kw in fixed.keywords} == {
        "filevers": (0, 5, 4, 0), "prodvers": (0, 5, 4, 0)}


@pytest.mark.parametrize("key", ["ProductName", "FileVersion", "ProductVersion", "OriginalFilename"])
@pytest.mark.parametrize("name", NAMES)
def test_verify_versions(tmp_path, name, key):
    fields = {exe: dict(ProductName="GridStruct V2", ProductVersion="1.2.3",
                        FileVersion="1.2.3", OriginalFilename=exe) for exe in NAMES}
    with patch.object(portable, "read_version_fields", lambda path: fields[path.name]):
        portable.verify_versions(tmp_path, "1.2.3")
        fields[name][key] = "wrong"
        with pytest.raises(RuntimeError, match=key):
            portable.verify_versions(tmp_path, "1.2.3")
        del fields[name][key]
        with pytest.raises(RuntimeError, match=key):
            portable.verify_versions(tmp_path, "1.2.3")


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows version.dll")
def test_missing_version_resource(tmp_path):
    path = tmp_path / "GridStruct-Updater.exe"
    path.write_bytes(b"no version resource")
    with pytest.raises(RuntimeError, match="缺少版本资源"):
        portable.read_version_fields(path)


def test_windows_manifest():
    from xml.etree import ElementTree as ET

    data = (portable.ROOT / "app.manifest").read_bytes()
    root = ET.fromstring(data)
    assert root.find(".//{*}requestedExecutionLevel").attrib == {"level": "asInvoker", "uiAccess": "false"}
    assert root.findtext(".//{*}dpiAware") == "true/PM"
    assert root.findtext(".//{*}dpiAwareness") == "PerMonitorV2, PerMonitor"
    assert root.findtext(".//{http://schemas.microsoft.com/SMI/2016/WindowsSettings}longPathAware") == "true"
    assert {node.get("Id") for node in root.findall(".//{*}supportedOS")} >= {
        "{35138b9a-5d96-4fbd-8e2d-a2440225f93a}", "{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}",
        "{1f676c76-80e1-4239-95bb-83d0f6d0da78}", "{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}",
    }
    spec = (portable.ROOT / "gridstruct-v2.spec").read_text(encoding="utf-8")
    assert 'manifest=str(root / "app.manifest")' in spec
    assert '"--manifest", ROOT / "app.manifest"' in (portable.ROOT / "tools/build_portable.py").read_text(encoding="utf-8")
    portable.verify_exe_manifest(portable.ROOT, {24: {1: {0: data}}})
    portable.verify_exe_manifest(portable.ROOT, {24: {1: {0: data.replace(b"PerMonitorV2, PerMonitor", b"PerMonitorV2")}}})
    for resources in ({}, {24: {1: {0: data.replace(b"8e0f7a12", b"00000000")}}}):
        with pytest.raises(RuntimeError, match="supportedOS"):
            portable.verify_exe_manifest(portable.ROOT, resources)
    long_path = b'<longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>'
    for invalid in (b"", long_path.replace(b"true", b"false"), long_path.replace(b"2016", b"2005")):
        with pytest.raises(RuntimeError, match="longPathAware"):
            portable.verify_exe_manifest(portable.ROOT, {24: {1: {0: data, 1: data.replace(long_path, invalid)}}})
    for bad_dpi in (
        data.replace(b"PerMonitorV2, PerMonitor", b"PerMonitor"),
        data.replace(b"PerMonitorV2, PerMonitor", b"PerMonitorV2Extra"),
        data.replace(b"PerMonitorV2, PerMonitor", b""),
        data.replace(b'<dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2, PerMonitor</dpiAwareness>', b""),
    ):
        with pytest.raises(RuntimeError, match="PerMonitorV2"):
            portable.verify_exe_manifest(portable.ROOT, {24: {1: {0: bad_dpi}}})


@pytest.mark.parametrize("missing", NAMES)
def test_executables_before_resources(tmp_path, missing):
    from types import SimpleNamespace

    for name in NAMES:
        if name != missing:
            (tmp_path / name).touch()
    resources = SimpleNamespace(get_resources=lambda *args, **kwargs: {})
    with patch.dict(sys.modules, {"PyInstaller.utils.win32.winresource": resources}), \
            patch.object(portable, "verify_versions") as versions, \
            patch.object(portable, "verify_exe_icon") as icon:
        with pytest.raises(RuntimeError, match=f"构建未输出 {missing}"):
            portable.verify_executables(tmp_path, "1.2.3")
        versions.assert_not_called()
        icon.assert_not_called()

        (tmp_path / missing).touch()
        with pytest.raises(RuntimeError, match="supportedOS"):
            portable.verify_executables(tmp_path, "1.2.3")
        versions.assert_called_once_with(tmp_path, "1.2.3")


def test_portable_readme(tmp_path):
    from tools.guide.shortcuts import HOTKEYS

    portable.write_readme(tmp_path)
    path = tmp_path / "使用说明.txt"
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    text = path.read_text(encoding="utf-8-sig")
    for entry in (*NAMES[:2], "D:\\GridStruct", "OneDrive", "Windows 安装包", "开始菜单快捷方式",
                  "划词查词与翻译", "提取表格", "全局快捷键", "设置 → 快捷键",
                  "user-data", "自定义术语表", "离线翻译扩展包",
                  "设置 → 关于", "检查更新", "设置 → 常规", "开机自启", "设置 → 应用",
                  "默认会保留 user-data 里的个人数据", "项目主页",
                  "https://gridstruct.clayclay.cc/\n", "https://gridstruct.clayclay.cc/guide"):
        assert entry in text
    assert [line.split()[0] for line in text.splitlines() if line.startswith("  ")] == [
        HOTKEYS["screenshot"], HOTKEYS["pin"], HOTKEYS["record"], HOTKEYS["selection"], "O", "T"]
    for phrase in ("尚需", "尚未", "未验证", "不保证", "免责", "仅供", "自行承担", "官网"):
        assert phrase not in text
