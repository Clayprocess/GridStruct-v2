import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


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


def _job_block(workflow: str, job_name: str) -> str:
    marker = f"\n  {job_name}:\n"
    start = workflow.index(marker) + 1
    rest = workflow[start + len(marker) - 1 :]
    match = re.search(r"\n  [a-zA-Z0-9_-]+:\n", rest)
    if match is None:
        return workflow[start:]
    return workflow[start : start + len(marker) - 1 + match.start()]


def _extract_pr_gate_script(workflow: str) -> str:
    pr_gate = _job_block(workflow, "pr-gate")
    marker = "        run: |\n"
    body = pr_gate[pr_gate.index(marker) + len(marker) :]
    return textwrap.dedent(body)


def test_single_pr_entrypoint_deduplicates_ci_without_blocking_checks():
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    ci_on = ci.split("\npermissions:")[0]
    assert "push:\n    branches: [master]" in ci_on
    assert "workflow_call:" in ci_on
    assert "pull_request:" not in ci_on

    release_on = release.split("\npermissions:")[0]
    assert 'tags: ["v*"]' in release_on
    assert "workflow_dispatch:" in release_on
    assert "\n  pull_request:\n" in release_on
    assert "paths:" not in release_on

    checks_job = _job_block(release, "checks")
    assert "uses: ./.github/workflows/ci.yml" in checks_job
    assert "contents: read" in checks_job
    assert "needs:" not in checks_job
    assert "if:" not in checks_job


def test_plan_job_and_build_gate_enforce_fail_closed_pr_routing():
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    plan_job = _job_block(release, "plan")
    assert "runs-on: ubuntu-latest" in plan_job
    assert "contents: read" in plan_job
    assert "should_build: ${{ steps.classify.outputs.should_build }}" in plan_job
    assert "if: github.event_name == 'pull_request'" in plan_job
    assert "fetch-depth: 2" in plan_job
    assert "persist-credentials: false" in plan_job
    assert 'if [ "${{ github.event_name }}" != "pull_request" ]; then' in plan_job
    assert 'echo "should_build=true" >> "$GITHUB_OUTPUT"' in plan_job
    assert (
        'python3 tools/ci_release_paths.py --base HEAD^1 --head HEAD --github-output "$GITHUB_OUTPUT"'
        in plan_job
    )

    build_job = _job_block(release, "build")
    build_header = build_job.split("\n    steps:")[0]
    assert "needs: plan" in build_header
    assert "needs: [checks" not in build_header and "needs: checks" not in build_header
    assert (
        "if: github.event_name != 'pull_request' || needs.plan.outputs.should_build == 'true'"
        in build_header
    )

    upgrade_job = _job_block(release, "upgrade-smoke")
    assert "needs: build" in upgrade_job
    assert (
        "if: github.event_name != 'pull_request' || needs.build.outputs.upgrade == 'true'"
        in upgrade_job
    )

    # 仅 publish-release 允许 contents: write，PR 路径不提升写权限。
    assert release.count("contents: write") == 1
    assert "contents: write" in _job_block(release, "publish-release")


def test_pr_gate_job_structure_and_placement():
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert release.index("\n  r2:\n") < release.index("\n  pr-gate:\n")

    pr_gate = _job_block(release, "pr-gate")
    assert "needs: [checks, plan, build, upgrade-smoke]" in pr_gate
    assert "if: always() && github.event_name == 'pull_request'" in pr_gate
    assert "runs-on: ubuntu-latest" in pr_gate
    assert "contents: read" in pr_gate


@pytest.mark.parametrize(
    ("env_case", "expected_ok"),
    [
        # 正例：非打包 PR，checks 与 plan 成功，build/upgrade-smoke 明确 skipped。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "false",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            True,
        ),
        # 正例：命中打包路径但未命中升级链路。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "success",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            True,
        ),
        # 正例：命中打包路径且命中升级链路，全部成功。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "success",
                "UPGRADE_REQUIRED": "true",
                "UPGRADE_RESULT": "success",
            },
            True,
        ),
        # 负例：checks 失败 / 取消 / 跳过必须红灯。
        (
            {
                "CHECKS_RESULT": "failure",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "false",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        (
            {
                "CHECKS_RESULT": "cancelled",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "false",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        # 负例：plan 失败或未产出合法 should_build 必须红灯。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "failure",
                "SHOULD_BUILD": "",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        # 负例：需要打包但 build 失败、取消或被跳过必须红灯。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "failure",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "skipped",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        # 负例：命中升级链路但 upgrade-smoke 失败或被跳过必须红灯。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "success",
                "UPGRADE_REQUIRED": "true",
                "UPGRADE_RESULT": "failure",
            },
            False,
        ),
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "success",
                "UPGRADE_REQUIRED": "true",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        # 负例：无需打包却出现 build 异常结果，或 upgrade_required 非法，必须红灯。
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "false",
                "BUILD_RESULT": "failure",
                "UPGRADE_REQUIRED": "",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
        (
            {
                "CHECKS_RESULT": "success",
                "PLAN_RESULT": "success",
                "SHOULD_BUILD": "true",
                "BUILD_RESULT": "success",
                "UPGRADE_REQUIRED": "unexpected",
                "UPGRADE_RESULT": "skipped",
            },
            False,
        ),
    ],
)
def test_pr_gate_script_fail_closed_matrix(env_case, expected_ok):
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    script = _extract_pr_gate_script(release)
    env = os.environ.copy()
    env.update(env_case)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if expected_ok:
        assert proc.returncode == 0, proc.stdout + proc.stderr
    else:
        assert proc.returncode != 0, f"应为红灯却返回 0：{env_case}\n{proc.stdout}"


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


def test_pr_concurrency_cancels_only_pr_and_preserves_ci_and_release_locks():
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    release_text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    guide_text = (ROOT / ".github/workflows/publish-guide.yml").read_text(encoding="utf-8")

    # ci.yml 仅负责 master push 与 workflow_call，禁止配置 concurrency 避免复用调用自取消。
    assert "concurrency:" not in ci_text

    release_conc = _extract_top_concurrency(release_text)

    # PR 事件按固定独立前缀 + PR 号归组并取消同 PR 旧运行；不同 PR 互不干扰。
    pr_307 = {
        "github.event_name": "pull_request",
        "github.event.pull_request.number": 307,
        "github.run_id": "1001",
        "github.run_attempt": "1",
    }
    pr_308 = {
        "github.event_name": "pull_request",
        "github.event.pull_request.number": 308,
        "github.run_id": "1002",
        "github.run_attempt": "1",
    }
    assert _eval_gha_expr(release_conc["group"], pr_307) == "release-pr-307"
    assert _eval_gha_expr(release_conc["group"], pr_308) == "release-pr-308"
    assert _eval_gha_expr(release_conc["cancel-in-progress"], pr_307) is True

    # 非 PR 事件（tag push / workflow_dispatch / 重跑）使用 run_id+run_attempt 唯一键且绝不取消。
    non_pr_cases = [
        ({"github.event_name": "push", "github.run_id": "2001", "github.run_attempt": "1"}, "release-run-2001-1"),
        ({"github.event_name": "push", "github.run_id": "2001", "github.run_attempt": "2"}, "release-run-2001-2"),
        ({"github.event_name": "workflow_dispatch", "github.run_id": "2002", "github.run_attempt": "1"}, "release-run-2002-1"),
    ]
    for ctx, expected_group in non_pr_cases:
        assert _eval_gha_expr(release_conc["group"], ctx) == expected_group
        assert _eval_gha_expr(release_conc["cancel-in-progress"], ctx) is False

    # checks 无自定义 concurrency；r2 通道互斥锁与 publish-guide 锁完整保留且不取消。
    checks_job = _job_block(release_text, "checks")
    assert "uses: ./.github/workflows/ci.yml" in checks_job
    assert "concurrency:" not in checks_job

    r2_job = _job_block(release_text, "r2")
    assert "concurrency: gridstruct-r2-${{ needs.build.outputs.channel }}" in r2_job
    assert "cancel-in-progress" not in r2_job

    assert "group: gridstruct-r2-stable" in guide_text
    assert "cancel-in-progress: false" in guide_text
