"""离线表格基准。默认用合成图和固定文字框测版式，不把它当成 OCR 准确率。

python tools/benchmark_tables.py --output baseline.json
python tools/benchmark_tables.py --baseline baseline.json --report-md summary.md
python tools/benchmark_tables.py --dataset-dir <仓库外目录> --compare <同数据集的基线.json>

私有模式每个图片或 PDF 对应一张逻辑表，多页按续表拼接。
冲突分表保留各表的表头和原列，按出现顺序逐行评分，计为未直出和结构错位。放同名 UTF-8 TSV
或 JSON 答案，如 a.pdf + a.json。每格必须是字符串，合并覆盖位置写空串。
{"rows":[["项目","金额"],["甲","1.00"],["合计","2.00"]], "warnings":[[2,1]],
 "amounts":[[1,1],[2,1]], "merges":[]}
坐标从 0 开始，合并为 [上,左,下,右]，下、右不含。后三项可省略，默认无异常、
金额取带小数的金额文本、无合并。TSV 使用同样默认值。禁止提交私有样本与答案。
直出要求整表文字、行列与合并完全相同，金额按坐标逐字核对。错位按表计。
修改格数统计文字差异、缺格、多格与合并锚点的并集。未提示异常统计漏报的
标注异常和既无待复核也无合计提示的错格，按坐标去重。P95 按表取最近秩，
计入渲染、识别、分格和验算。JSON 只含汇总，默认发到 stdout，终端摘要发到
stderr。差值为本次减基线。另测答案金额按原文命中且可写数值的比例，以及固定
合成样本的真实 XLSX 写出类型、值与工作台改单格延迟；后两项不含私有数据。
"""

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from ocr import OCRResult
from styles import tokens as T
from table import export
from table.analysis import analyze
from table.excel import column_types, excel_cell
from table.continuation import assess, stack
from table.model import CellMerge, GridSpec, TableCell, TableDocument
from table.pages import FILE_SUFFIXES, collect_pages
from table.pdf_text import read_pdf_text
from table.review import build_document
from tools.table_latency import edit_p95, large_workbench


@dataclass(frozen=True)
class Answer:
    rows: tuple
    amounts: frozenset
    warnings: frozenset = frozenset()
    merges: tuple = ()


def cells(rows):
    return {(r, c): text for r, row in enumerate(rows) for c, text in enumerate(row)}


def synthetic_page(rows, ruled, merge):
    # 用相同的像素线条和字框，不依赖机器上的中文字体。
    w, h = 190, 54
    width, height = w * len(rows[0]), h * len(rows)
    image = QImage(width + 40, height + 40, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    results = []
    with QPainter(image) as painter:
        painter.translate(20, 20)
        painter.setPen(QColor(T.LIGHT["foreground"]))
        if ruled:
            for y in range(0, height + 1, h):
                painter.drawLine(0, y, width, y)
            for x in range(0, width + 1, w):
                painter.drawLine(x, h if merge and x == w else 0, x, height)
        for (r, c), text in cells(rows).items():
            if not text:
                continue
            lines = text.splitlines()
            for i, line in enumerate(lines):
                x = c * w + (w - 24 if merge and not r and not c else 10)
                y = r * h + (6 if len(lines) > 1 else 17) + 22 * i
                size = min(w - 20, sum(8 if ch.isascii() else 16 for ch in line))
                painter.fillRect(x, y, size, 14, QColor(T.LIGHT["foreground"]))
                results.append(OCRResult(QRect(x + 20, y + 20, size, 14), line, .99))
    return image, results


def synthetic_cases():
    # 两套疏密、金额和编号，分别覆盖十种版式。答案在分格前独立给定。
    for n in (2, 5):
        for kind in ("ruled", "plain", "wrapped", "merge", "negative", "account",
                     "empty", "wrong_total", "continued", "swapped"):
            rows = [("项目", "编号", "金额")]
            if kind == "merge":
                rows[0] = ("项目及编号", "", "金额")
            for i in range(n):
                label = f"项目{i}" if kind != "wrapped" else f"项目\n明细{i}"
                code = f"{i+1:06}" if kind != "account" else "1" * (15 + i % 4) + str(i)
                if kind == "empty" and i == 1:
                    code = ""
                value = f"{(i+1)*1000:,}.00"
                if kind == "negative":
                    value = f"({value})" if i % 2 else "-" + value
                rows.append((label, code, value))
            total = n * (n + 1) * 500 * (-1 if kind == "negative" else 1)
            rows.append(("合计", "", f"{total + (kind == 'wrong_total'):,}.00"))
            pages = [rows]
            if kind in ("continued", "swapped"):
                pages = [rows[:n], [rows[0], *rows[n:]]]
                if kind == "swapped":
                    pages[1] = [(a, c, b) for a, b, c in pages[1]]
            ruled = kind not in ("plain", "wrapped")
            inputs = [synthetic_page(page, ruled, kind == "merge") for page in pages]
            expected = tuple(tuple(v.replace("\n", "") for v in row) for row in rows)
            yield inputs, Answer(
                expected, frozenset((r, 2) for r in range(1, len(rows))),
                frozenset({(n + 1, 2)}) if kind == "wrong_total" else frozenset(),
                (CellMerge(0, 0, 1, 2),) if kind == "merge" else (),
            )


def read_answer(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        data = (json.load(stream) if path.suffix == ".json"
                else {"rows": list(csv.reader(stream, delimiter="\t"))})
    rows = data["rows"]
    if not (isinstance(rows, list) and rows and rows[0] and all(
            isinstance(row, list) and len(row) == len(rows[0])
            and all(isinstance(v, str) for v in row) for row in rows)):
        raise ValueError("答案须为非空矩形字符串表")
    values = cells(rows)
    default = [p for p, v in values.items() if re.fullmatch(r"[-−(（]?[\d,]+\.\d+[)）]?", v)]
    amounts = frozenset(map(tuple, data.get("amounts", default)))
    warnings = frozenset(map(tuple, data.get("warnings", [])))
    if not (amounts | warnings) <= values.keys():
        raise ValueError("答案坐标越界")
    spans = data.get("merges", [])
    if not all(isinstance(span, list) and len(span) == 4 and all(type(v) is int for v in span)
               for span in spans):
        raise ValueError("合并单元格坐标须为四个整数")
    merges = tuple(CellMerge(*span) for span in spans)
    # 复用业务网格的半开区间、边界和重叠校验。
    GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)), merges)
    return Answer(tuple(map(tuple, rows)), amounts, warnings, merges)


def private_files(directory):
    if not directory.is_dir() or directory.resolve().is_relative_to(ROOT):
        raise ValueError("私有数据集须放在仓库外的独立目录")
    files = sorted(p for p in directory.iterdir() if p.suffix.lower() in FILE_SUFFIXES)
    if not files:
        raise ValueError("目录中没有图片或 PDF")
    pairs = []
    digest = sha256()
    for path in files:
        answers = [path.with_suffix(ext) for ext in (".json", ".tsv") if path.with_suffix(ext).is_file()]
        if len(answers) != 1:
            raise ValueError("每份样本需要唯一同名 JSON 或 TSV 答案")
        pairs.append((path, answers[0]))
        for file in pairs[-1]:
            # 相同字节按 JSON 和 TSV 解析会得到不同答案，文件边界也须参与比对。
            digest.update(f"{file.suffix.lower()}:{file.stat().st_size}:".encode("ascii"))
            with file.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
    return pairs, "private-" + digest.hexdigest()


def private_cases(pairs):
    for path, answer in pairs:
        pages, problems = collect_pages([str(path)], None)
        if problems:
            raise ValueError("样本加载失败")
        yield pages, read_answer(answer)


def recognize(pages):
    documents = []
    for page in pages:
        if isinstance(page, tuple):
            image, results = page
        else:
            image = page.render()
            source = page.pdf_source()
            results = read_pdf_text(*source, image) if source else None
        _, tables = analyze(image, results)
        documents.extend(build_document(t.tokens, t.suggestion.selected.grid) for t in tables)
    groups = []
    for document in documents:
        if not groups or assess(groups[-1][0], document).conflict:
            groups.append([])
        groups[-1].append(document)
    return [stack(group, remove_repeated_headers=True) for group in groups]


def measure(answer, document, *separate):
    """按位置逐字比对。错位按整表计，缺行列、合并变化或相同非空值移位均算。"""
    expected = cells(answer.rows)
    actual, spans, flagged, pending = {}, set(), set(), set()
    offset = 0
    for sheet in (document, *separate):
        rows = sheet.rows
        for (r, c), text in cells(rows).items():
            actual[r + offset, c] = text
        pending.update((r + offset, c) for r, c in sheet.pending_cells)
        flagged.update((r + offset, c) for (r, c), items in sheet.findings.items()
                       if any(item.is_total and item.exportable for item in items))
        spans.update(CellMerge(m.top + offset, m.left, m.bottom + offset, m.right) for m in sheet.grid.merges)
        offset += len(rows)
    errors = {p for p in expected.keys() | actual.keys() if expected.get(p) != actual.get(p)}
    moved = ({expected.get(p) for p in errors} & {actual.get(p) for p in errors}) - {"", None}
    merges = set(answer.merges) ^ spans
    edits = errors | {(m.top, m.left) for m in merges}
    missed = (answer.warnings - flagged) | (errors - flagged - pending)
    return Counter(
        tables=1, direct=int(not edits and not separate), edits=len(edits),
        misaligned=int(bool(separate or expected.keys() != actual.keys() or moved or merges)),
        amounts=len(answer.amounts), correct_amounts=len(answer.amounts - errors),
        unflagged=len(missed),
    )


def summarize(counts, times):
    n = counts["tables"]
    return {
        "direct_rate": counts["direct"] / n,
        "amount_accuracy": counts["correct_amounts"] / counts["amounts"] if counts["amounts"] else None,
        "misalignment_rate": counts["misaligned"] / n,
        "unflagged_errors": counts["unflagged"],
        "mean_edits": counts["edits"] / n,
        "p95_ms": round(sorted(times)[ceil(.95 * n) - 1], 2),
    }


def numeric_hits(answer, sheets):
    expected = cells(answer.rows)
    hits = offset = 0
    for sheet in sheets:
        types = column_types(sheet)
        for r, c in answer.amounts:
            if offset <= r < offset + len(sheet.cells) and c < len(types):
                cell = sheet.cell(r - offset, c)
                if cell.text == expected[r, c] and excel_cell(cell, types[c])[1] != "@":
                    hits += 1
        offset += len(sheet.cells)
    return hits


# 固定输入、固定答案，独立于识别质量。直接检查最终工作簿，避免用导出逻辑给自己判分。
PROBES = (
    ("金额", "科目代码", "日期", "金额", "金额", "金额"),
    ("1,234.50", "1001", "20260131", "0001", "1234567890123456789", "1,234"),
    ("(30.20)", "600101", "2026-02-01", "012345", "9999999999999999", "1.234"),
    ("-5.00", "1020", "2026.03", "000", "10000000000000001", "12,345"),
    ("12.5%", "3008", "202604", "007", "1234567890123456", "99.990"),
)
PROBE_KEYS = ("excel_number_rate", "code_rate", "date_rate", "leading_zero_rate",
              "account_rate", "ambiguous_rate")


def excel_metrics():
    grid = GridSpec(tuple(range(len(PROBES) + 1)), tuple(range(len(PROBE_KEYS) + 1)))
    doc = TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in PROBES))
    with TemporaryDirectory() as folder:
        path = str(Path(folder) / "probe.xlsx")
        export.save(doc, path)
        with ZipFile(path) as book:
            strings = [node.findtext("{*}t") for node in ET.fromstring(book.read("xl/sharedStrings.xml"))]
            sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    values = {}
    for cell in sheet.findall(".//{*}c"):
        value = cell.findtext("{*}v")
        if cell.find("{*}f") is None:
            if cell.get("t", "n") == "n":
                values[cell.get("r")] = Decimal(value)
            elif cell.get("t") == "s":
                values[cell.get("r")] = strings[int(value)]
    numbers = tuple(map(Decimal, ("1234.50", "-30.20", "-5", "0.125")))
    columns = (numbers, *list(zip(*PROBES[1:]))[1:])
    return {key: sum(values.get(f"{letter}{r}") == v for r, v in enumerate(column, 2)) / len(column)
            for key, letter, column in zip(PROBE_KEYS, "ABCDEF", columns)}


def run(cases, dataset):
    counts, times = Counter(), []
    for pages, answer in cases:
        start = perf_counter()
        sheets = recognize(pages)
        counts.update(measure(answer, *sheets))
        times.append((perf_counter() - start) * 1000)
        counts["numeric_hits"] += numeric_hits(answer, sheets)
    metrics = summarize(counts, times)
    metrics["numeric_rate"] = counts["numeric_hits"] / counts["amounts"] if counts["amounts"] else None
    metrics.update(excel_metrics())
    dialog = large_workbench()
    metrics["edit_p95_ms"] = edit_p95(dialog)
    dialog.close()
    return {"dataset": dataset, "counts": dict(counts), "metrics": metrics}


def compare(report, baseline):
    if report["dataset"] != baseline["dataset"]:
        raise ValueError("基线与当前样本集不一致")
    old = baseline["metrics"]
    return {k: round(v - old[k], 6) if v is not None and old.get(k) is not None else None
            for k, v in report["metrics"].items()}


LABELS = {
    "direct_rate": "整表直出率", "amount_accuracy": "金额正确率",
    "misalignment_rate": "行列错位率", "unflagged_errors": "未提示异常数",
    "mean_edits": "单表平均修改格数", "p95_ms": "单表处理 P95 (ms)",
    "numeric_rate": "样本金额真数值命中率", "excel_number_rate": "XLSX 真数值命中率",
    "code_rate": "非金额编码保护率", "date_rate": "日期保护率",
    "leading_zero_rate": "前导零保护率", "account_rate": "长账号保护率",
    "ambiguous_rate": "歧义分隔符保护率", "edit_p95_ms": "500 行改单格 P95 (ms)",
}


def formatted(report, key):
    value = report["metrics"][key]
    rate = key.endswith(("_rate", "_accuracy"))
    text = "无样本" if value is None else f"{value:.2%}" if rate else f"{value:g}"
    delta = report.get("delta", {}).get(key)
    change = "—"
    if delta is not None:
        change = f"{delta * 100:+.2f} 个百分点" if rate else f"{delta:+g}"
    return text, change


def markdown(report):
    counts = report["counts"]
    mode = "私有离线识别" if report["dataset"].startswith("private-") else "合成版式（固定字框，未测 OCR）"
    lines = ["# GridStruct 表格验收报告", "",
             f"{mode}，共 {counts['tables']} 张表，{counts['direct']} 张可直接导出。"
             f"标注金额 {counts['amounts']} 格，其中 {counts['numeric_hits']} 格原文一致且能导出为数值。",
             "", "| 指标 | 本次 | 较基线 |", "| --- | ---: | ---: |"]
    for key, label in LABELS.items():
        text, change = formatted(report, key)
        lines.append(f"| {label} | {text} | {change} |")
    lines.extend(["", "差值为本次减基线。错位、漏报、修改格数和耗时越低越好。— 表示无可比值。",
                  "", "XLSX 六项使用独立合成样本，每项 4 格，回读实际文件核对类型和值。"
                  "改单格使用固定 500 行 × 10 列工作台，预热 3 次，取 40 次金额修改同步刷新耗时的第 95 百分位。"
                  "两项均不使用私有样本。"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", type=Path)
    parser.add_argument("--compare", "--baseline", type=Path)
    parser.add_argument("--report-md", "--markdown", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.output and args.report_md and args.output.resolve() == args.report_md.resolve():
        parser.error("JSON 和 Markdown 请写入不同文件")
    app = QApplication.instance() or QApplication([])
    try:
        if args.dataset_dir:
            pairs, dataset = private_files(args.dataset_dir)
            if any(path and path.resolve().is_relative_to(args.dataset_dir.resolve())
                   for path in (args.output, args.report_md)):
                parser.error("请将报告写到样本目录之外，避免覆盖答案")
            cases = private_cases(pairs)
        else:
            cases, dataset = synthetic_cases(), "synthetic-layout-v1"
        report = run(cases, dataset)
        if args.compare:
            baseline = json.loads(args.compare.read_text(encoding="utf-8-sig"))
            if baseline["dataset"] != dataset:
                parser.error("基线与当前样本集指纹不一致，请用相同样本和答案重新生成基线")
            report["delta"] = compare(report, baseline)
            if report["metrics"].keys() - baseline["metrics"].keys():
                print("旧基线缺少部分指标，仅比较共有指标。", file=sys.stderr)
        if args.report_md:
            args.report_md.write_text(markdown(report), encoding="utf-8")
        output = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            args.output.write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"请检查样本、答案、基线及输出位置（{type(exc).__name__}）")
    print(f"{'私有识别' if args.dataset_dir else '合成版式'}，共 {report['counts']['tables']} 张表", file=sys.stderr)
    for key, label in LABELS.items():
        text, change = formatted(report, key)
        print(f"{label}  {text}" + (f" ({change})" if change != "—" else ""), file=sys.stderr)
    del app


if __name__ == "__main__":
    # 结构模型每次推理重复输出大量形状警告，CLI 保留错误级别及以上。
    import onnxruntime
    onnxruntime.set_default_logger_severity(3)
    main()
