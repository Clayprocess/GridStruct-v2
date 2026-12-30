import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_and_guide_workflows_keep_versioned_package_checks():
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    guide = (ROOT / ".github/workflows/publish-guide.yml").read_text(encoding="utf-8")
    assert 'gh release create $env:TAG "dist/GridStruct-V2-$env:TAG-portable.zip" @flags' in release
    assert '--portable-zip $zip --guide dist/guide.html --channel $env:CHANNEL' in release
    assert "public_manifest()['version']" in guide
    assert "tools/build_guide.py dist/guide.html --version $version" in guide
    assert "tools/publish_r2.py --guide-only --guide dist/guide.html --version $env:VERSION" in guide


def test_release_workflow_matches_prerelease_exactly_and_routes_beta_channel():
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "$version -ne $source" in workflow
    assert ".Split('-')[0]" not in workflow
    assert "$versionPattern = '^[0-9]+\\.[0-9]+\\.[0-9]+(?:-(?:beta|rc)\\.[0-9]+)?$'" in workflow
    assert '$channel = if ($version.Contains(\'-\')) { "beta" } else { "stable" }' in workflow
    assert '$prerelease = if ($version.Contains(\'-\')) { "true" } else { "false" }' in workflow


def test_release_workflow_source_and_release_note_match():
    settings = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    version, = re.findall(r'^_VERSION = "([^"\n]+)"$', settings, re.MULTILINE)
    tag = f"v{version}"
    assert re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-(?:beta|rc)\.[0-9]+)?", tag)

    # 发布时由工作流核对实际标签与源码版本。
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert '$tag = "${{ github.ref_name }}"' in workflow
    assert "$version = $tag.Substring(1)" in workflow
    assert 'Test-Path "docs/releases/$tag.md"' in workflow
    note = ROOT / "docs/releases" / f"{tag}.md"
    assert note.is_file()
    assert note.read_text(encoding="utf-8").splitlines()[0] == f"# GridStruct V2 {version}"
