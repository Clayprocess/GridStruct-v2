import subprocess
from pathlib import Path

import pytest

from tools.ci_release_paths import (
    RELEASE_PATH_PATTERNS,
    classify_git_range,
    classify_paths,
    main,
    matches_release_path,
)

# 原 .github/workflows/release.yml L10-41 全量打包触发路径 + 分类器与测试自身。
EXPECTED_PATTERNS = (
    ".github/workflows/release.yml",
    "gridstruct-v2.spec",
    "main.py",
    "document_main.py",
    "import_smoke.py",
    "table/__init__.py",
    "selection/__init__.py",
    "translation/__init__.py",
    "tests/test_frozen_imports.py",
    "app.manifest",
    "qml/**",
    "tools/hooks/**",
    "tools/build_guide.py",
    "tools/guide/**",
    "tests/test_release_workflow.py",
    "tools/build_portable.py",
    "tools/build_installer.py",
    "tools/installer/**",
    "tools/check_installer_windows.py",
    "tests/test_build_installer.py",
    "tools/build_release_manifest.py",
    "tools/check_update_flow.py",
    "tools/check_release_upgrade.py",
    "update/**",
    "tools/publish_r2.py",
    "tests/test_publish_r2.py",
    "requirements.txt",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "licenses/**",
    "tools/ci_release_paths.py",
    "tests/test_ci_release_paths.py",
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path, files: dict[str, str]) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.email", "ci-test@example.invalid")
    _git(repo, "config", "user.name", "CI Test")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")


def test_release_path_patterns_match_exact_contract():
    assert RELEASE_PATH_PATTERNS == EXPECTED_PATTERNS


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/release.yml",
        "gridstruct-v2.spec",
        "main.py",
        "document_main.py",
        "import_smoke.py",
        "table/__init__.py",
        "selection/__init__.py",
        "translation/__init__.py",
        "tests/test_frozen_imports.py",
        "app.manifest",
        "qml/SettingsPage.qml",
        "qml/components/nested/GeminiIcon.qml",
        "tools/hooks/hook-PySide6.QtQml.py",
        "tools/build_guide.py",
        "tools/guide/assets/index.html",
        "tests/test_release_workflow.py",
        "tools/build_portable.py",
        "tools/build_installer.py",
        "tools/installer/gridstruct.iss",
        "tools/check_installer_windows.py",
        "tests/test_build_installer.py",
        "tools/build_release_manifest.py",
        "tools/check_update_flow.py",
        "tools/check_release_upgrade.py",
        "update/service.py",
        "update/sub/manifest.py",
        "tools/publish_r2.py",
        "tests/test_publish_r2.py",
        "requirements.txt",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "licenses/rapidocr/LICENSE.txt",
        "tools/ci_release_paths.py",
        "tests/test_ci_release_paths.py",
        r"qml\SettingsPage.qml",
        "./tools/ci_release_paths.py",
    ],
)
def test_positive_paths_trigger_build(path):
    assert matches_release_path(path) is True
    result = classify_paths([path])
    assert result.should_build is True
    assert result.fallback is False
    assert len(result.matched_paths) == 1


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        ".github/workflows/ci.yml",
        ".github/workflows/publish-guide.yml",
        "table/editor.py",
        "table/sub/__init__.py",
        "selection/service.py",
        "translation/client.py",
        "capture/flow.py",
        "annotate/window.py",
        "settings/dialog.py",
        "requirements-dev.txt",
        "docs/releases/v0.5.4.md",
        "qml_extra/page.qml",
        "updater/runner.py",
        "tools/hook/custom.py",
        "tools/guides/page.html",
        "tools/installers/gridstruct.iss",
        "licenses_extra/LICENSE",
        "sub/main.py",
        "sub/LICENSE",
    ],
)
def test_negative_paths_skip_build(path):
    assert matches_release_path(path) is False
    result = classify_paths([path])
    assert result.should_build is False
    assert result.matched_paths == ()
    assert result.fallback is False


def test_git_range_non_packaging_change_skips_build(tmp_path):
    _init_repo(tmp_path, {"README.md": "v1\n", "table/editor.py": "x = 1\n"})
    (tmp_path / "table/editor.py").write_text("x = 2\n", encoding="utf-8")
    _git(tmp_path, "add", "table/editor.py")
    _git(tmp_path, "commit", "-m", "edit non-packaging file")

    result = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert result.should_build is False
    assert result.fallback is False
    assert result.changed_count == 1
    assert result.matched_paths == ()


def test_git_range_self_changes_trigger_build(tmp_path):
    _init_repo(
        tmp_path,
        {
            "tools/ci_release_paths.py": "# v1\n",
            "tests/test_ci_release_paths.py": "# t1\n",
        },
    )
    (tmp_path / "tools/ci_release_paths.py").write_text("# v2\n", encoding="utf-8")
    _git(tmp_path, "add", "tools/ci_release_paths.py")
    _git(tmp_path, "commit", "-m", "update classifier")

    res_tool = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_tool.should_build is True
    assert res_tool.fallback is False
    assert res_tool.matched_paths == ("tools/ci_release_paths.py",)

    (tmp_path / "tests/test_ci_release_paths.py").write_text("# t2\n", encoding="utf-8")
    _git(tmp_path, "add", "tests/test_ci_release_paths.py")
    _git(tmp_path, "commit", "-m", "update classifier test")

    res_test = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_test.should_build is True
    assert res_test.fallback is False
    assert res_test.matched_paths == ("tests/test_ci_release_paths.py",)


def test_git_range_rename_both_directions_and_non_packaging_rename(tmp_path):
    _init_repo(
        tmp_path,
        {
            "tools/build_installer.py": "print('installer')\n",
            "docs/draft.py": "print('draft')\n",
            "docs/note_a.md": "hello\n",
        },
    )

    # 重命名：打包路径 -> 非打包路径，旧路径必须触发打包验收。
    (tmp_path / "docs").mkdir(exist_ok=True)
    _git(tmp_path, "mv", "tools/build_installer.py", "docs/archived_installer.py")
    _git(tmp_path, "commit", "-m", "rename out of release path")
    res_out = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_out.should_build is True
    assert res_out.fallback is False
    assert res_out.matched_paths == ("tools/build_installer.py",)

    # 重命名：非打包路径 -> 打包路径，新路径必须触发打包验收。
    (tmp_path / "update").mkdir(exist_ok=True)
    _git(tmp_path, "mv", "docs/draft.py", "update/migrated.py")
    _git(tmp_path, "commit", "-m", "rename into release path")
    res_in = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_in.should_build is True
    assert res_in.fallback is False
    assert res_in.matched_paths == ("update/migrated.py",)

    # 重命名：两端均非打包路径，跳过打包。
    _git(tmp_path, "mv", "docs/note_a.md", "docs/note_b.md")
    _git(tmp_path, "commit", "-m", "rename outside release paths")
    res_other = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_other.should_build is False
    assert res_other.fallback is False
    assert res_other.changed_count == 2


def test_git_range_deletion_and_non_ascii_paths(tmp_path):
    _init_repo(
        tmp_path,
        {
            "tools/guide/使用 指南.html": "<h1>guide</h1>\n",
            "docs/中文 说明.md": "doc\n",
        },
    )

    # 删除打包目录内含中文和空格的文件必须触发打包。
    _git(tmp_path, "rm", "tools/guide/使用 指南.html")
    _git(tmp_path, "commit", "-m", "delete guide file")
    res_del = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_del.should_build is True
    assert res_del.fallback is False
    assert res_del.matched_paths == ("tools/guide/使用 指南.html",)

    # 删除普通文档目录内含中文和空格的文件不触发打包。
    _git(tmp_path, "rm", "docs/中文 说明.md")
    _git(tmp_path, "commit", "-m", "delete non-packaging doc")
    res_doc = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_doc.should_build is False
    assert res_doc.fallback is False


def test_git_range_fail_closed_on_missing_parent_same_commit_or_non_repo(tmp_path):
    # 非 Git 目录：fail-closed 返回 True。
    res_non_repo = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_non_repo.should_build is True
    assert res_non_repo.fallback is True

    # 浅克隆仅有一个提交，缺少 HEAD^1：fail-closed 返回 True。
    repo = tmp_path / "shallow"
    repo.mkdir()
    _init_repo(repo, {"README.md": "only one commit\n"})
    res_shallow = classify_git_range("HEAD^1", "HEAD", cwd=repo)
    assert res_shallow.should_build is True
    assert res_shallow.fallback is True

    # base 与 head 指向同一提交：fail-closed 返回 True。
    res_same = classify_git_range("HEAD", "HEAD", cwd=repo)
    assert res_same.should_build is True
    assert res_same.fallback is True


def test_git_range_fail_closed_on_subprocess_and_decode_errors(tmp_path, monkeypatch):
    def _raise_oserror(*args, **kwargs):
        raise OSError("git unavailable")

    monkeypatch.setattr(subprocess, "run", _raise_oserror)
    res_err = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_err.should_build is True
    assert res_err.fallback is True

    calls = iter(
        [
            subprocess.CompletedProcess(["git"], 0, b"aaa\n", b""),
            subprocess.CompletedProcess(["git"], 0, b"bbb\n", b""),
            subprocess.CompletedProcess(["git"], 0, b"\xff\xfe\x00", b""),
        ]
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: next(calls))
    res_bad_utf8 = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert res_bad_utf8.should_build is True
    assert res_bad_utf8.fallback is True


def test_cli_writes_github_output_for_skip_match_and_fallback(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo, {"README.md": "v1\n"})
    (repo / "README.md").write_text("v2\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "docs only")

    out_skip = tmp_path / "out_skip.txt"
    assert main(["--repo", str(repo), "--github-output", str(out_skip)]) == 0
    assert out_skip.read_text(encoding="utf-8") == "should_build=false\n"

    (repo / "qml").mkdir()
    (repo / "qml/App.qml").write_text("Item {}\n", encoding="utf-8")
    _git(repo, "add", "qml/App.qml")
    _git(repo, "commit", "-m", "add qml")

    out_match = tmp_path / "out_match.txt"
    assert main(["--repo", str(repo), "--github-output", str(out_match)]) == 0
    assert out_match.read_text(encoding="utf-8") == "should_build=true\n"

    out_fallback = tmp_path / "out_fallback.txt"
    assert (
        main(
            [
                "--repo",
                str(repo),
                "--base",
                "nonexistent-ref",
                "--head",
                "HEAD",
                "--github-output",
                str(out_fallback),
            ]
        )
        == 0
    )
    assert out_fallback.read_text(encoding="utf-8") == "should_build=true\n"
    assert "::warning::" in capsys.readouterr().out


def test_git_range_pr_merge_commit_uses_first_parent(tmp_path):
    _init_repo(tmp_path, {"README.md": "base\n", "main.py": "print(1)\n"})
    base_branch = _git(tmp_path, "branch", "--show-current")

    # 模拟 PR 分支上有两笔提交，再与主分支生成类似 GitHub refs/pull/<n>/merge 的合并提交。
    _git(tmp_path, "checkout", "-b", "pr-branch")
    (tmp_path / "main.py").write_text("print(2)\n", encoding="utf-8")
    _git(tmp_path, "add", "main.py")
    _git(tmp_path, "commit", "-m", "touch entrypoint")
    (tmp_path / "README.md").write_text("pr doc\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "touch doc")

    _git(tmp_path, "checkout", base_branch)
    _git(tmp_path, "merge", "--no-ff", "pr-branch", "-m", "Merge PR")

    # 即使 PR 最后一笔提交只改了 README.md，HEAD^1..HEAD 仍必须捕捉到第一笔提交对 main.py 的修改。
    result = classify_git_range("HEAD^1", "HEAD", cwd=tmp_path)
    assert result.should_build is True
    assert result.fallback is False
    assert result.matched_paths == ("main.py",)


def test_empty_paths_fail_closed():
    for raw in ([], [""]):
        result = classify_paths(raw)
        assert result.should_build is True
        assert result.fallback is True
        assert result.changed_count == 0
        assert result.matched_paths == ()


def test_git_range_allow_empty_commits_fail_closed(tmp_path, capsys):
    repo = tmp_path / "empty_diff"
    repo.mkdir()
    _init_repo(repo, {"README.md": "v1\n"})
    _git(repo, "commit", "--allow-empty", "-m", "empty commit 1")
    _git(repo, "commit", "--allow-empty", "-m", "empty commit 2")

    base_sha = _git(repo, "rev-parse", "HEAD^1")
    head_sha = _git(repo, "rev-parse", "HEAD")
    assert base_sha != head_sha

    result = classify_git_range("HEAD^1", "HEAD", cwd=repo)
    assert result.should_build is True
    assert result.fallback is True
    assert result.changed_count == 0
    assert result.matched_paths == ()

    out_file = tmp_path / "out_empty.txt"
    assert main(["--repo", str(repo), "--github-output", str(out_file)]) == 0
    assert out_file.read_text(encoding="utf-8") == "should_build=true\n"
    assert "::warning::" in capsys.readouterr().out
