from collections import Counter
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"

# 拆分前两组离屏 job 的全部 21 个回归脚本，必须原样覆盖、零遗漏零重复。
EXPECTED_OFFSCREEN_SCRIPTS = (
    ("冒烟（含离线模型识别与明暗渲染）", "python tools/smoke_check.py"),
    ("离线翻译包安装、恢复与跨进程读写锁", "python tools/check_translation_package.py"),
    ("翻译启动隔离与主便携包检查", "python tools/check_translation_model_entry.py"),
    ("常驻翻译、流式响应与进程监护", "python tools/check_translation_service.py"),
    ("只读翻译预览、离线导入和共享服务释放", "python tools/check_translation_ui.py"),
    ("划词保护、流式译文与跨屏悬浮卡", "python tools/check_selection_translate.py"),
    ("显式下载、强 ETag 续传、取消与延迟预热", "python tools/check_translation_download.py"),
    ("识别窗口与离线 OCR", "python tools/check_ocr_windows.py"),
    ("截图 OCR 状态与编辑", "python tools/check_ocr_capture_card.py"),
    ("截图原文拉伸、查词与淡入", "python tools/check_ocr_interactions.py"),
    ("长截图跨平台与 Win32 边界", "python -X utf8 tools/check_longshot_windows.py"),
    ("贴图窗口与菜单主题", "python tools/check_pin_window.py"),
    ("贴图旋转、双击交互与会话恢复", "python tools/check_pin_interactions.py"),
    ("截图、标注与贴图外框像素", "python tools/check_image_edges.py"),
    ("Qt Quick 设置搜索、快捷键与中断回滚", "python tools/check_qml_settings.py"),
    ("快捷键、焦点隔离与悬浮提示", "python tools/check_shortcuts.py"),
    ("设置保存失败回滚", "python tools/check_settings_save.py"),
    ("文档工作台入口、拖放与多窗口隔离", "python tools/check_document_workbench.py"),
    ("表格编辑中断", "python tools/check_table_interrupt.py"),
    ("识别工作台端到端回归", "python tools/check_recognition_workbench.py"),
    ("标注退出与会话清理", "python tools/check_annotation_end.py"),
)


def _split_job_blocks(workflow_text: str) -> dict[str, str]:
    jobs_body = workflow_text.split("\njobs:\n", 1)[1]
    headers = list(re.finditer(r"^  ([a-z0-9-]+):\s*$", jobs_body, re.MULTILINE))
    blocks = {}
    for idx, match in enumerate(headers):
        start = match.end()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(jobs_body)
        blocks[match.group(1)] = jobs_body[start:end]
    return blocks


def _extract_named_runs(job_block: str) -> list[tuple[str, str]]:
    return re.findall(
        r"^      - name: (.+)\n        run: (.+)$",
        job_block,
        re.MULTILINE,
    )


def test_ci_offscreen_jobs_cover_all_21_scripts_without_gaps_or_duplicates():
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    header = workflow.split("\njobs:\n", 1)[0]
    assert 'PYTHONUTF8: "1"' in header
    assert "QT_QPA_PLATFORM: offscreen" in header

    jobs = _split_job_blocks(workflow)
    offscreen_jobs = {name: block for name, block in jobs.items() if name.startswith("offscreen-")}
    assert len(offscreen_jobs) == 4

    observed = []
    for job_id, block in offscreen_jobs.items():
        assert "    runs-on: windows-latest\n" in block, job_id
        assert "      - uses: actions/checkout@v5\n" in block, job_id
        assert "      - uses: actions/setup-python@v6\n" in block, job_id
        assert '          python-version: "3.12"\n' in block, job_id
        assert "          cache: pip\n" in block, job_id
        assert "          cache-dependency-path: requirements*.txt\n" in block, job_id
        assert "    needs:" not in block, job_id
        assert "if:" not in block, job_id
        assert "continue-on-error" not in block, job_id
        assert "QT_QPA_PLATFORM" not in block, job_id
        assert "PYTHONUTF8" not in block, job_id
        runs = _extract_named_runs(block)
        all_runs = re.findall(r"^\s*(?:- )?run: (.+)$", block, re.MULTILINE)
        assert all_runs == ["python -m pip install -r requirements-dev.txt", *(cmd for _, cmd in runs)], job_id
        assert runs, f"{job_id} 未配置离屏脚本"
        observed.extend(runs)

    assert len(observed) == len(EXPECTED_OFFSCREEN_SCRIPTS) == 21
    assert Counter(observed) == Counter(EXPECTED_OFFSCREEN_SCRIPTS)

    # 校验每个被引用脚本文件真实存在，防止路径笔误。
    for _step_name, command in observed:
        script_path = command.split()[-1]
        assert (ROOT / script_path).is_file(), script_path
