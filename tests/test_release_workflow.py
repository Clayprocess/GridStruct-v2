import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_and_guide_workflows_keep_versioned_package_checks():
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    guide = (ROOT / ".github/workflows/publish-guide.yml").read_text(encoding="utf-8")
    assert '$setup = "dist/GridStruct-V2-$env:TAG-Setup.exe"' in release
    assert 'gh release create $env:TAG "$setup" "${setup}.sha256" "dist/GridStruct-V2-$env:TAG-portable.zip" @flags' in release
    assert '$setup = "dist/GridStruct-V2-v$env:VERSION-Setup.exe"' in release
    assert '--installer $setup --portable-zip $zip --guide dist/guide.html --channel $env:CHANNEL' in release
    assert "public_manifest()['version']" in guide
    assert "tools/build_guide.py dist/guide.html --version $version" in guide
    assert "tools/publish_r2.py --guide-only --guide dist/guide.html --version $env:VERSION" in guide


def test_installer_build_and_smoke_gate_both_publish_jobs():
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    build, tail = workflow.split("\n  upgrade-smoke:")
    installer = build[build.index("      - name: 编译单用户安装包"):]
    assert "if:" not in installer and "continue-on-error" not in installer
    assert "python tools/build_installer.py" in installer
    assert "New-LocalUser" in installer and "-Credential $credential" in installer
    assert "check_installer_windows.py $setup" in installer
    assert 'GridStruct-V2-v${{ steps.version.outputs.version }}-Setup.exe.sha256' in installer
    release, r2 = tail.split("\n  r2:")
    for job in (release.split("\n  publish-release:")[1], r2):
        assert "needs: [checks, build, upgrade-smoke" in job
        assert "if: github.event_name != 'pull_request' && needs.build.outputs.publish == 'true'" in job
        assert "name: GridStruct-V2-v${{ needs.build.outputs.version }}-Setup" in job
        assert "name: GridStruct-V2-portable" in job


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


def _extract_top_concurrency(workflow_text: str) -> dict[str, str]:
    header = workflow_text.split("\njobs:\n", 1)[0]
    match = re.search(r"(?m)^concurrency:\n((?:  [^\n]+\n)+)", header)
    assert match, "工作流缺少顶层 concurrency 配置"
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, value = line.strip().split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def _eval_gha_expr(expr: str, ctx: dict[str, object]) -> object:
    assert expr.startswith("${{") and expr.endswith("}}")
    body = expr[3:-2].strip()

    def eval_atom(token: str) -> object:
        token = token.strip()
        if token.startswith("format(") and token.endswith(")"):
            args = [part.strip() for part in token[7:-1].split(",")]
            return args[0].strip("'").format(*(eval_atom(arg) for arg in args[1:]))
        if "==" in token:
            left, right = token.split("==", 1)
            return eval_atom(left) == eval_atom(right)
        if token.startswith("'") and token.endswith("'"):
            return token[1:-1]
        return ctx[token]

    value: object = False
    for or_part in body.split("||"):
        value = True
        for and_part in or_part.split("&&"):
            value = eval_atom(and_part)
            if not value:
                break
        if value:
            return value
    return value


def test_pr_concurrency_cancels_only_root_pr_and_preserves_release_locks():
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    release_text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    guide_text = (ROOT / ".github/workflows/publish-guide.yml").read_text(encoding="utf-8")

    ci_name = re.search(r"(?m)^name:\s*(.+)$", ci_text).group(1).strip()
    release_name = re.search(r"(?m)^name:\s*(.+)$", release_text).group(1).strip()
    assert ci_name == "CI" and release_name == "release"

    ci_conc = _extract_top_concurrency(ci_text)
    release_conc = _extract_top_concurrency(release_text)

    # 根 PR 触发时各自仅按独立前缀取消同 PR 旧运行，互不干扰。
    ci_pr_ctx = {
        "github.event_name": "pull_request",
        "github.workflow": ci_name,
        "github.event.pull_request.number": 301,
        "github.run_id": "1001",
        "github.run_attempt": "1",
    }
    release_pr_ctx = {
        "github.event_name": "pull_request",
        "github.workflow": release_name,
        "github.event.pull_request.number": 301,
        "github.run_id": "1002",
        "github.run_attempt": "1",
    }
    ci_pr_group = _eval_gha_expr(ci_conc["group"], ci_pr_ctx)
    release_pr_group = _eval_gha_expr(release_conc["group"], release_pr_ctx)
    assert ci_pr_group == "ci-pr-301"
    assert release_pr_group == "release-pr-301"
    assert ci_pr_group != release_pr_group
    assert _eval_gha_expr(ci_conc["cancel-in-progress"], ci_pr_ctx) is True
    assert _eval_gha_expr(release_conc["cancel-in-progress"], release_pr_ctx) is True

    # 被 release.yml 通过 workflow_call 调用时，github.workflow 为调用方名称，必须退回唯一键且绝不取消。
    ci_reusable_pr_group = _eval_gha_expr(ci_conc["group"], release_pr_ctx)
    assert ci_reusable_pr_group == "ci-run-1002-1"
    assert ci_reusable_pr_group not in {ci_pr_group, release_pr_group}
    assert _eval_gha_expr(ci_conc["cancel-in-progress"], release_pr_ctx) is False

    # 非 PR 路径（master push、tag push、workflow_dispatch、release 调用 CI）绝不启用取消且组名按 run 唯一。
    non_pr_cases = [
        (ci_conc, {"github.event_name": "push", "github.workflow": ci_name, "github.run_id": "2001", "github.run_attempt": "1"}, "ci-run-2001-1"),
        (ci_conc, {"github.event_name": "push", "github.workflow": ci_name, "github.run_id": "2001", "github.run_attempt": "2"}, "ci-run-2001-2"),
        (ci_conc, {"github.event_name": "push", "github.workflow": release_name, "github.run_id": "2002", "github.run_attempt": "1"}, "ci-run-2002-1"),
        (ci_conc, {"github.event_name": "workflow_dispatch", "github.workflow": release_name, "github.run_id": "2003", "github.run_attempt": "1"}, "ci-run-2003-1"),
        (release_conc, {"github.event_name": "push", "github.workflow": release_name, "github.run_id": "2002", "github.run_attempt": "1"}, "release-run-2002-1"),
        (release_conc, {"github.event_name": "push", "github.workflow": release_name, "github.run_id": "2002", "github.run_attempt": "2"}, "release-run-2002-2"),
        (release_conc, {"github.event_name": "workflow_dispatch", "github.workflow": release_name, "github.run_id": "2003", "github.run_attempt": "1"}, "release-run-2003-1"),
    ]
    for conc, ctx, expected_group in non_pr_cases:
        assert _eval_gha_expr(conc["group"], ctx) == expected_group
        assert _eval_gha_expr(conc["cancel-in-progress"], ctx) is False

    # 既有 R2 通道互斥锁与 publish-guide 锁完整保留，且 checks 复用入口未被改动。
    checks_block = release_text.split("\n  checks:\n", 1)[1].split("\n  build:\n", 1)[0]
    assert "uses: ./.github/workflows/ci.yml" in checks_block
    assert "concurrency:" not in checks_block
    r2_block = release_text.split("\n  r2:\n", 1)[1]
    assert "concurrency: gridstruct-r2-${{ needs.build.outputs.channel }}" in r2_block
    assert "cancel-in-progress" not in r2_block
    assert "group: gridstruct-r2-stable" in guide_text
    assert "cancel-in-progress: false" in guide_text
