"""判定 PR 改动是否命中 release.yml 打包验收路径。

用于单一 PR 入口分流：仅当明确确认改动未命中打包路径时跳过 Windows 打包，
任何 git diff 失败或异常均保守返回 should_build=true（fail-closed）。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

# 与原 .github/workflows/release.yml pull_request.paths 逐条对齐，并包含本分类器与测试自身。
RELEASE_PATH_PATTERNS: tuple[str, ...] = (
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

EXACT_PATHS: frozenset[str] = frozenset(
    pattern for pattern in RELEASE_PATH_PATTERNS if not pattern.endswith("/**")
)
DIR_PREFIXES: tuple[str, ...] = tuple(
    pattern[:-2] for pattern in RELEASE_PATH_PATTERNS if pattern.endswith("/**")
)


@dataclass(frozen=True)
class Classification:
    should_build: bool
    matched_paths: tuple[str, ...]
    changed_count: int
    reason: str
    fallback: bool = False


def normalize_repo_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def matches_release_path(path: str) -> bool:
    normalized = normalize_repo_path(path)
    return normalized in EXACT_PATHS or normalized.startswith(DIR_PREFIXES)


def classify_paths(paths: Iterable[str]) -> Classification:
    changed = [normalize_repo_path(p) for p in paths if p]
    if not changed:
        return Classification(
            should_build=True,
            matched_paths=(),
            changed_count=0,
            reason="未检测到任何改动路径，按 fail-closed 保守执行打包验收",
            fallback=True,
        )
    matched = tuple(dict.fromkeys(p for p in changed if matches_release_path(p)))
    if matched:
        return Classification(
            should_build=True,
            matched_paths=matched,
            changed_count=len(changed),
            reason=f"命中 {len(matched)} 个打包相关路径",
        )
    return Classification(
        should_build=False,
        matched_paths=(),
        changed_count=len(changed),
        reason=f"检查 {len(changed)} 个改动路径，未命中打包触发清单",
    )


def _resolve_commit(ref: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
        cwd=cwd,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"无法解析提交 {ref}: {detail}")
    return proc.stdout.decode("utf-8", errors="strict").strip()


def _git_changed_paths(base: str, head: str, cwd: Path | None = None) -> list[str]:
    base_sha = _resolve_commit(base, cwd=cwd)
    head_sha = _resolve_commit(head, cwd=cwd)
    if base_sha == head_sha:
        raise RuntimeError(f"base 与 head 指向同一提交 {head_sha}")

    # --no-renames 会将重命名展开为删除旧路径 + 新增新路径，确保两端路径都参与匹配；
    # -z 使用 NUL 分隔且不做八进制转义，避免中文或含空格路径被改写。
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base_sha, head_sha],
        cwd=cwd,
        capture_output=True,
        check=False,
    )
    if diff.returncode != 0:
        detail = diff.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git diff 失败（退出码 {diff.returncode}）：{detail}")
    raw = diff.stdout.decode("utf-8", errors="strict")
    paths = [entry for entry in raw.split("\x00") if entry]
    if not paths:
        raise RuntimeError(f"提交区间 {base_sha}..{head_sha} 差异路径为空")
    return paths


def classify_git_range(base: str, head: str, cwd: Path | None = None) -> Classification:
    try:
        paths = _git_changed_paths(base, head, cwd=cwd)
        return classify_paths(paths)
    except Exception as exc:
        return Classification(
            should_build=True,
            matched_paths=(),
            changed_count=0,
            reason=f"路径判定失败，按 fail-closed 保守执行打包验收：{exc}",
            fallback=True,
        )


def _write_github_output(output_path: Path, result: Classification) -> None:
    value = "true" if result.should_build else "false"
    with output_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(f"should_build={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="判定 PR 改动是否触发 release.yml 打包验收")
    parser.add_argument("--base", default="HEAD^1", help="基准提交（PR 合并提交默认为 HEAD^1）")
    parser.add_argument("--head", default="HEAD", help="目标提交（默认为 HEAD）")
    parser.add_argument("--repo", type=Path, default=None, help="Git 仓库根目录")
    parser.add_argument("--github-output", type=Path, default=None, help="写入 GITHUB_OUTPUT 路径")
    args = parser.parse_args(argv)

    result = classify_git_range(args.base, args.head, cwd=args.repo)
    if result.fallback:
        print(f"::warning::{result.reason}")
    print(f"should_build={'true' if result.should_build else 'false'} | {result.reason}")
    for path in result.matched_paths:
        print(f"  matched: {path}")
    if args.github_output is not None:
        _write_github_output(args.github_output, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
