"""验证 guide.html 生成的版本化下载直链、断点续传折叠块与政策链接。"""

import re

import pytest

from tools.build_guide import BASE_URL, build_guide, default_version, main, portable_url


def test_build_guide_default_version_and_sections(tmp_path):
    output = tmp_path / "guide.html"
    build_guide(output)
    html = output.read_text(encoding="utf-8")
    version = default_version()
    expected_url = f"{BASE_URL}/GridStruct-V2-v{version}-portable.zip"
    expected_cmd = f"curl.exe -C - -L -O {expected_url}"

    assert f'href="{expected_url}"' in html
    assert f"v{version}" in html
    assert expected_cmd in html
    assert "<details " in html
    assert not re.search(r"<details\b[^>]*\bopen\b", html, re.I)
    assert "中断后重跑同一句即可接着下，不会重头下载" in html
    assert "已复制" in html
    assert "innerHTML" not in html
    assert 'href="https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md"' in html
    assert all(word in html for word in ("light dark", "Alt+1", "Alt+2", "Alt+4", "Alt+T", "离线翻译", "增量更新", "识别文档", "卸载"))


def test_build_guide_cli_with_explicit_version_and_base_url(tmp_path):
    output = tmp_path / "guide.html"
    main([str(output), "--version", "1.2.3", "--base-url", "https://updates.example.org/stable/"])
    html = output.read_text(encoding="utf-8")
    expected_url = "https://updates.example.org/stable/GridStruct-V2-v1.2.3-portable.zip"
    assert f'href="{expected_url}"' in html
    assert f"curl.exe -C - -L -O {expected_url}" in html
    assert "GridStruct-V2-portable.zip" not in html


@pytest.mark.parametrize("bad_version", ["", "v0.4.0", "0.4.0-rc1", "0.4.0;whoami", "1.2.3.4"])
def test_portable_url_rejects_invalid_version(bad_version):
    with pytest.raises(ValueError, match="无效版本号"):
        portable_url(bad_version)


@pytest.mark.parametrize("bad_url", [
    "http://downloads.clayclay.cc/stable",
    "https://downloads.clayclay.cc/stable?a=1",
    'https://downloads.clayclay.cc/stable" onclick="x',
    "https://downloads.clayclay.cc/stable;calc",
])
def test_portable_url_rejects_invalid_base_url(bad_url):
    with pytest.raises(ValueError, match="无效下载地址前缀"):
        portable_url("0.4.0", bad_url)
