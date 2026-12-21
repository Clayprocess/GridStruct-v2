"""只用临时生成的样本验证离线评测和隐私边界。"""

from collections import Counter
import json
import subprocess
import sys

import pytest

from table.model import CellMerge, GridSpec, PENDING, TableCell, TableDocument
from tools import benchmark_tables as bench


def table(rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in rows))


def test_scores():
    rows = (("甲", "1.00"), ("乙", "2.00"))
    answer = bench.Answer(rows, frozenset({(0, 1), (1, 1)}))
    correct = bench.measure(answer, table(rows))
    swapped = bench.measure(answer, table(rows[::-1]))
    assert swapped == Counter(tables=1, amounts=2, misaligned=1, edits=4, unflagged=4)
    assert bench.summarize(correct + swapped, [10, 20]) == {
        "direct_rate": .5, "amount_accuracy": .5, "misalignment_rate": .5,
        "unflagged_errors": 4, "mean_edits": 2, "p95_ms": 20,
    }
    assert bench.summarize(Counter(tables=20), range(1, 21))["p95_ms"] == 19
    result = table(rows).with_cell(0, 1, TableCell("7.00", status=PENDING))
    assert bench.measure(answer, result) == Counter(tables=1, amounts=2, correct_amounts=1, edits=1)


def test_separate_sheets_are_not_direct_even_if_all_values_match():
    rows = (("甲", "1.00"), ("乙", "2.00"))
    answer = bench.Answer(rows, frozenset({(0, 1), (1, 1)}))
    counts = bench.measure(answer, table(rows[:1]), table(rows[1:]))
    assert counts == Counter(tables=1, amounts=2, correct_amounts=2, misaligned=1)


def test_warning_and_merge():
    rows = (("甲", "1.00"), ("合计", "2.00"))
    answer = bench.Answer(rows, frozenset(), frozenset({(1, 1)}))
    assert bench.measure(answer, table(rows))["unflagged"] == 0
    assert bench.measure(answer, table(rows[:1]))["unflagged"] == 2
    header = (("项目", ""),)
    merged = bench.Answer(header, frozenset(), merges=(CellMerge(0, 0, 1, 2),))
    counts = bench.measure(merged, table(header))
    assert counts["misaligned"] == counts["edits"] == 1
    assert not counts["direct"] and bench.summarize(counts, [2])["amount_accuracy"] is None


def test_synthetic_cli_and_comparison(tmp_path):
    path = tmp_path / "baseline.json"
    cmd = [sys.executable, "-X", "utf8", bench.__file__]
    subprocess.run([*cmd, "--output", str(path)], check=True, capture_output=True)
    baseline = json.loads(path.read_text(encoding="utf-8"))
    assert baseline["counts"]["tables"] == 20 and baseline["counts"]["amounts"] == 90
    assert baseline["counts"]["direct"] > 0
    baseline["metrics"]["direct_rate"] = 0
    path.write_text(json.dumps(baseline), encoding="utf-8")
    run = subprocess.run([*cmd, "--compare", str(path)], check=True, capture_output=True, encoding="utf-8")
    report = json.loads(run.stdout)
    assert report["delta"]["direct_rate"] == report["metrics"]["direct_rate"]
    assert "个百分点" in run.stderr and all(label in run.stderr for label in bench.LABELS.values())
    with pytest.raises(ValueError, match="不一致"):
        bench.compare(report, {"dataset": "other"})


@pytest.mark.parametrize("ext", ["json", "tsv"])
def test_private_dataset(qapp, tmp_path, monkeypatch, capsys, ext):
    inputs, answer = next(bench.synthetic_cases())
    image, results = inputs[0]
    assert image.save(str(tmp_path / "sample-name.png"))
    text = (json.dumps({"rows": answer.rows}) if ext == "json"
            else "\n".join("\t".join(row) for row in answer.rows))
    (tmp_path / f"sample-name.{ext}").write_text(text, encoding="utf-8-sig")
    monkeypatch.setattr("ocr.OCREngine.recognize_image", lambda self, image, on_stage, **_kw: results)
    with pytest.raises(SystemExit):
        bench.main(["--dataset-dir", str(tmp_path), "--markdown", str(tmp_path / f"sample-name.{ext}")])
    assert "样本目录之外" in capsys.readouterr().err
    bench.main(["--dataset-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert all(s not in out for s in ("sample-name", "项目", "1,000.00", str(tmp_path)))
    report = json.loads(out)
    assert report["counts"]["tables"] == 1 and report["counts"]["amounts"] == 3
    assert report["dataset"].startswith("private-")


def test_private_input_boundaries(tmp_path):
    with pytest.raises(ValueError, match="仓库外"):
        bench.private_files(bench.ROOT)
    (tmp_path / "test.png").touch()
    with pytest.raises(ValueError, match="答案"):
        bench.private_files(tmp_path)
    answer = tmp_path / "test.json"
    answer.write_text('{"rows":[[123]]}', encoding="utf-8")
    with pytest.raises(ValueError, match="字符串"):
        bench.read_answer(answer)


def test_answer_format_changes_fingerprint(tmp_path):
    (tmp_path / "sample.png").touch()
    answer = tmp_path / "sample.json"
    answer.write_text('{"rows":[["1.00"]]}', encoding="utf-8")
    _, original = bench.private_files(tmp_path)
    assert bench.read_answer(answer).amounts == {(0, 0)}
    # 仅更换扩展名，相同字节会被 TSV 当作一格普通文本。
    renamed = answer.rename(tmp_path / "sample.tsv")
    _, changed = bench.private_files(tmp_path)
    assert not bench.read_answer(renamed).amounts
    with pytest.raises(ValueError, match="不一致"):
        bench.compare({"dataset": changed, "metrics": {}}, {"dataset": original, "metrics": {}})


@pytest.mark.parametrize("span", [
    [-1, 0, 1, 2], [0, -1, 1, 2], [0, 0, 3, 2], [0, 0, 2, 3],
    [1, 0, 1, 2], [0, 1, 2, 0], [0, 0, 1.5, 2],
])
def test_invalid_answer_merge(tmp_path, span):
    path = tmp_path / "answer.json"
    path.write_text(json.dumps({"rows": [["A", ""], ["B", ""]], "merges": [span]}), encoding="utf-8")
    with pytest.raises(ValueError, match="合并单元格"):
        bench.read_answer(path)


def test_answer_merge_can_end_at_table_edge(tmp_path):
    path = tmp_path / "answer.json"
    path.write_text('{"rows":[["A",""]],"merges":[[0,0,1,2]]}', encoding="utf-8")
    assert bench.read_answer(path).merges == (CellMerge(0, 0, 1, 2),)


def test_business_report_and_legacy_baseline(qapp, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(bench, "synthetic_cases", lambda: ())
    metrics = dict.fromkeys(bench.LABELS, 1)
    metrics["edit_p95_ms"] = 2.5
    result = {"dataset": "synthetic-layout-v1", "metrics": metrics,
              "counts": dict(tables=1, direct=1, amounts=1, numeric_hits=1)}
    monkeypatch.setattr(bench, "run", lambda cases, dataset: result)
    path, summary = tmp_path / "old.json", tmp_path / "report.md"
    path.write_text(json.dumps({"dataset": result["dataset"], "metrics": {"direct_rate": .8}}))
    bench.main(["--baseline", str(path), "--report-md", str(summary)])
    output = capsys.readouterr()
    assert "旧基线缺少" in output.err
    assert json.loads(output.out)["delta"]["code_rate"] is None
    text = summary.read_text(encoding="utf-8")
    assert "20.00 个百分点" in text and all(label in text for label in bench.LABELS.values())
    path.write_text(json.dumps({"dataset": "other", "metrics": metrics}))
    with pytest.raises(SystemExit):
        bench.main(["--baseline", str(path), "--report-md", str(summary)])
    assert "指纹不一致" in capsys.readouterr().err
    assert summary.read_text(encoding="utf-8") == text
    previous = dict(result, metrics=dict(metrics, account_rate=.5, edit_p95_ms=70))
    delta = bench.compare(result, previous)
    assert delta["account_rate"] == .5 and delta["edit_p95_ms"] == -67.5


def test_export_probes_detect_type_regression(monkeypatch):
    assert all(rate == 1 for rate in bench.excel_metrics().values())
    monkeypatch.setattr(bench.export, "excel_cell", lambda cell, column: (cell.text, "@"))
    assert bench.excel_metrics()["excel_number_rate"] == 0
    rows = (("金额", "编码"), ("2.50", "1001"))
    answer = bench.Answer(rows, frozenset({(1, 0), (1, 1)}))
    assert bench.numeric_hits(answer, [table(rows)]) == 1
    assert bench.numeric_hits(answer, [table(rows).with_cell(1, 0, TableCell("2.50", export_type="text"))]) == 0
