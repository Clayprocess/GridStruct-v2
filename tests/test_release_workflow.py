from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_workflow_matches_prerelease_exactly_and_routes_beta_channel():
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "$version -ne $source" in workflow
    assert ".Split('-')[0]" not in workflow
    assert "$versionPattern = '^[0-9]+\\.[0-9]+\\.[0-9]+(?:-(?:beta|rc)\\.[0-9]+)?$'" in workflow
    assert '$channel = if ($version.Contains(\'-\')) { "beta" } else { "stable" }' in workflow
    assert '$prerelease = if ($version.Contains(\'-\')) { "true" } else { "false" }' in workflow


def test_release_workflow_source_and_release_note_are_prerelease_version():
    settings = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    assert '_VERSION = "0.5.4-rc.1"' in settings
    assert (ROOT / "docs/releases/v0.5.4-rc.1.md").is_file()
