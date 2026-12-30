import ast
import os
import subprocess
import sys
import textwrap
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
SHARD_STEP = "pytest 分片"
VERIFY_STEP = "各分片收集一致，选中用例两两不交且并集等于全集"


def _extract_step_script(workflow_text: str, step_name: str) -> str:
    """直接从 ci.yml 提取行内 Python 脚本，避免测试副本与工作流实现漂移。"""
    lines = workflow_text.splitlines()
    marker = f"- name: {step_name}"
    start = next(i for i, line in enumerate(lines) if line.strip() == marker)
    run_idx = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "run: |")
    run_indent = len(lines[run_idx]) - len(lines[run_idx].lstrip())
    body = []
    for line in lines[run_idx + 1 :]:
        if line.strip() and (len(line) - len(line.lstrip())) <= run_indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)).strip() + "\n"


def _load_shard_namespace() -> dict:
    script = _extract_step_script(CI_WORKFLOW.read_text(encoding="utf-8"), SHARD_STEP)
    namespace = {"__name__": "ci_shard_script"}
    exec(compile(script, str(CI_WORKFLOW), "exec"), namespace)
    return namespace


def _run_verifier(work_dir: Path) -> subprocess.CompletedProcess[str]:
    script = _extract_step_script(CI_WORKFLOW.read_text(encoding="utf-8"), VERIFY_STEP)
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )


def _write_valid_shards(base_dir: Path, shard_items: list[list[str]], full: list[str]) -> Path:
    shards_dir = base_dir / "shards"
    all_text = "\n".join(sorted(full))
    for index, selected in enumerate(shard_items):
        shard_dir = shards_dir / f"pytest-shard-{index}"
        shard_dir.mkdir(parents=True, exist_ok=True)
        (shard_dir / "all.txt").write_text(all_text, encoding="utf-8", newline="\n")
        (shard_dir / "selected.txt").write_text(
            "\n".join(selected), encoding="utf-8", newline="\n"
        )
    return shards_dir


def test_ci_workflow_six_shard_contract():
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "name: pytest 分片 ${{ matrix.shard }}/6（含架构与数据完整性门禁）" in workflow
    assert "fail-fast: false" in workflow
    assert "shard: [0, 1, 2, 3, 4, 5]" in workflow
    assert 'SHARD_TOTAL: "6"' in workflow
    assert "if-no-files-found: error" in workflow
    assert "needs: pytest" in workflow
    assert 'if [d.name for d in dirs] != [f"pytest-shard-{i}" for i in range(6)]:' in workflow

    script = _extract_step_script(workflow, SHARD_STEP)
    tree = ast.parse(script)
    main_guards = [
        node
        for node in tree.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        and len(node.test.comparators) == 1
        and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value == "__main__"
    ]
    assert len(main_guards) == 1
    guard_source = ast.get_source_segment(script, main_guards[0])
    assert guard_source is not None
    assert "pytest.main" in guard_source
    assert '"--durations=50"' in guard_source
    assert '"--durations-min=1"' in guard_source
    assert '"-m"' in guard_source
    assert '"not windows_integration"' in guard_source
    assert "SECONDS.get(path, 1)" in script

    namespace = _load_shard_namespace()
    seconds = namespace["SECONDS"]
    assert len(seconds) == 27
    assert "tests/test_longshot_stability.py" not in seconds
    assert seconds["tests/test_update_manifest.py"] == 233
    assert seconds["tests/test_table_cell_sync.py"] == 168
    assert seconds["tests/test_ui_kit.py"] == 126
    assert seconds["tests/test_data_integrity_gate.py"] == 108
    assert seconds["tests/test_longshot_torture.py"] == 72
    assert seconds["tests/test_publish_r2.py"] == 49
    for rel_path, weight in seconds.items():
        assert isinstance(weight, int) and weight >= 5
        assert (ROOT / rel_path).is_file(), f"权重表引用了不存在的测试文件：{rel_path}"


def test_lpt_six_shards_disjoint_complete_and_preserves_file_order(tmp_path, monkeypatch):
    namespace = _load_shard_namespace()
    shard_cls = namespace["Shard"]
    seconds = namespace["SECONDS"]

    file_cases = {
        "tests/test_update_manifest.py": ["test_z", "test_a", "test_m"],
        "tests/test_table_cell_sync.py": ["test_sync_2", "test_sync_1"],
        "tests/test_ui_kit.py": ["test_toast[light]", "test_toast[dark]"],
        "tests/test_data_integrity_gate.py": ["test_keep_zeros", "test_keep_negative"],
        "tests/test_longshot_torture.py": ["test_torture_b", "test_torture_a"],
        "tests/test_publish_r2.py": ["test_manifest", "test_cleanup"],
        "tests/test_docx_workbench.py": ["test_open", "test_export"],
        "tests/test_longshot_stability.py": ["test_tail_2", "test_tail_1"],
        "tests/test_unlisted_new.py": ["test_beta", "test_alpha"],
    }
    raw_nodeids = [
        f"{path}::{case}" for path, cases in file_cases.items() for case in cases
    ]

    shards_root = tmp_path / "shards"
    shards_root.mkdir()
    shard_files: list[set[str]] = []
    all_selected: list[str] = []

    monkeypatch.setenv("SHARD_TOTAL", "6")
    for shard_idx in range(6):
        runner_temp = tmp_path / f"runner-{shard_idx}"
        runner_temp.mkdir()
        monkeypatch.setenv("SHARD", str(shard_idx))
        monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))

        deselected = []
        config = SimpleNamespace(
            hook=SimpleNamespace(pytest_deselected=lambda items: deselected.extend(items))
        )
        items = [SimpleNamespace(nodeid=nid) for nid in raw_nodeids]
        shard_cls().pytest_collection_modifyitems(config, items)

        kept_ids = [item.nodeid for item in items]
        dropped_ids = [item.nodeid for item in deselected]
        assert len(kept_ids) + len(dropped_ids) == len(raw_nodeids)
        assert Counter(kept_ids + dropped_ids) == Counter(raw_nodeids)

        # 同一文件的用例留在同一分片，且保持原收集顺序（不按字典序重排）。
        files_in_shard = {nid.split("::", 1)[0] for nid in kept_ids}
        shard_files.append(files_in_shard)
        for path in files_in_shard:
            expected_order = [f"{path}::{case}" for case in file_cases[path]]
            actual_order = [nid for nid in kept_ids if nid.startswith(f"{path}::")]
            assert actual_order == expected_order

        all_selected.extend(kept_ids)
        (runner_temp / "pytest-shard").rename(shards_root / f"pytest-shard-{shard_idx}")

    assert Counter(all_selected) == Counter(raw_nodeids)

    # 最重的 6 个文件按 LPT 应各自落入 0..5 不同分片。
    heaviest_six = sorted(
        file_cases,
        key=lambda path: (-seconds.get(path, 1), path),
    )[:6]
    for index, path in enumerate(heaviest_six):
        assert path in shard_files[index]

    result = _run_verifier(tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"{len(raw_nodeids)} 条用例恰好各跑一次，分布在 6 个分片" in result.stdout


def test_shard_hook_uses_trylast_and_runs_after_marker_filter(tmp_path):
    namespace = _load_shard_namespace()
    shard_cls = namespace["Shard"]
    pm = pytest.PytestPluginManager()
    parsed = pm.parse_hookimpl_opts(shard_cls, "pytest_collection_modifyitems")
    assert parsed is not None and parsed.get("trylast") is True

    # 用真实 pytest 进程确认 trylast 在 -m 过滤之后运行，且同文件用例保持定义原序。
    sample_dir = tmp_path / "suite"
    sample_dir.mkdir()
    (sample_dir / "test_order_alpha.py").write_text(
        textwrap.dedent(
            """
            import pytest

            def test_second():
                pass

            @pytest.mark.windows_integration
            def test_desktop_only():
                pass

            def test_first():
                pass
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    (sample_dir / "test_order_beta.py").write_text(
        textwrap.dedent(
            """
            def test_zeta():
                pass

            def test_alpha():
                pass
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )

    shard_script = _extract_step_script(CI_WORKFLOW.read_text(encoding="utf-8"), SHARD_STEP)
    runner = (
        "import pytest\n"
        f"script = {shard_script!r}\n"
        "ns = {'__name__': 'ci_shard_script'}\n"
        "exec(compile(script, 'ci.yml', 'exec'), ns)\n"
        "code = pytest.main([\n"
        "    '--collect-only', '-q', '-m', 'not windows_integration',\n"
        f"    {str(sample_dir)!r},\n"
        "], plugins=[ns['Shard']()])\n"
        "raise SystemExit(code)\n"
    )
    collected_all = []
    selected_by_shard = []
    for shard_idx in range(2):
        temp_dir = tmp_path / f"rt-{shard_idx}"
        temp_dir.mkdir()
        env = {
            **os.environ,
            "SHARD": str(shard_idx),
            "SHARD_TOTAL": "2",
            "RUNNER_TEMP": str(temp_dir),
        }
        proc = subprocess.run(
            [sys.executable, "-c", runner],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        all_lines = (temp_dir / "pytest-shard" / "all.txt").read_text(encoding="utf-8").splitlines()
        sel_lines = (
            (temp_dir / "pytest-shard" / "selected.txt").read_text(encoding="utf-8").splitlines()
        )
        collected_all.append(all_lines)
        selected_by_shard.append(sel_lines)

    assert collected_all[0] == collected_all[1]
    assert all("test_desktop_only" not in line for line in collected_all[0])
    assert [line.rsplit("::", 1)[1] for line in selected_by_shard[0]] == [
        "test_second",
        "test_first",
    ]
    assert [line.rsplit("::", 1)[1] for line in selected_by_shard[1]] == [
        "test_zeta",
        "test_alpha",
    ]


def test_partition_verifier_rejects_missing_shard(tmp_path):
    full = [f"tests/test_f{i}.py::test_ok" for i in range(6)]
    _write_valid_shards(tmp_path, [[node] for node in full[:5]], full)
    result = _run_verifier(tmp_path)
    assert result.returncode != 0
    assert "分片产物不完整" in result.stderr


def test_partition_verifier_rejects_duplicate_nodeid(tmp_path):
    full = [f"tests/test_f{i}.py::test_ok" for i in range(6)]
    shards = [[node] for node in full]
    shards[1].append(full[0])
    _write_valid_shards(tmp_path, shards, full)
    result = _run_verifier(tmp_path)
    assert result.returncode != 0
    assert "重复或多余" in result.stderr


def test_partition_verifier_rejects_missing_nodeid(tmp_path):
    full = [f"tests/test_f{i}.py::test_ok" for i in range(6)]
    shards = [[node] for node in full]
    shards[5] = []
    _write_valid_shards(tmp_path, shards, full)
    result = _run_verifier(tmp_path)
    assert result.returncode != 0
    assert "遗漏" in result.stderr


def test_partition_verifier_rejects_mismatched_manifest(tmp_path):
    full = [f"tests/test_f{i}.py::test_ok" for i in range(6)]
    shards_dir = _write_valid_shards(tmp_path, [[node] for node in full], full)
    (shards_dir / "pytest-shard-3" / "all.txt").write_text(
        "\n".join(sorted(full[:-1])), encoding="utf-8", newline="\n"
    )
    result = _run_verifier(tmp_path)
    assert result.returncode != 0
    assert "不一致" in result.stderr
