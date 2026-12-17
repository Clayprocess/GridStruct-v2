import ast
import sys
from unittest.mock import patch

import pytest

from tools import build_portable as portable


NAMES = ("GridStruct-V2.exe", "GridStruct-V2 识别文档.exe", "GridStruct-Updater.exe")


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
