"""试用构建边界验收：真实 gate、模型发现与微型下载资产；不联网、不运行模型。"""

from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import trial_translation_bundle as trial
from translation import service


def rejected(operation, message, errors=(RuntimeError,)):
    try:
        operation()
    except errors:
        return
    raise AssertionError(message)


def check_events(directory):
    assert service.TRIAL_TRANSLATION_ENABLED is True, "试用分支默认入口未开启"
    assert service.QUALITY_APPROVED is False, "试用开关不得改变正式质量结论"
    sha = "a" * 40
    event = {"pull_request": {"head": {
        "ref": trial.TRIAL_BRANCH, "repo": {"full_name": trial.REPOSITORY}, "sha": sha,
    }}}
    cases = [("指定 PR", "pull_request", event, trial.REPOSITORY, True)]
    for name in ("push", "release", "workflow_dispatch", "workflow_call", "pull_request_target", "", None):
        cases.append((f"禁止事件 {name}", name, event, trial.REPOSITORY, False))
    for branch in ("master", "trial/windows-3212903-other", "refs/heads/trial/windows-3212903", "v0.2.4", ""):
        changed = deepcopy(event)
        changed["pull_request"]["head"]["ref"] = branch
        cases.append((f"错误 head {branch}", "pull_request", changed, trial.REPOSITORY, False))
    fork = deepcopy(event)
    fork["pull_request"]["head"]["repo"]["full_name"] = "someone/GridStruct-v2"
    cases.extend((
        ("同名 fork 分支", "pull_request", fork, trial.REPOSITORY, False),
        ("错误运行仓库", "pull_request", event, "someone/GridStruct-v2", False),
        ("缺少运行仓库", "pull_request", event, None, False),
        ("缺少 PR", "pull_request", {}, trial.REPOSITORY, False),
        ("缺少 head", "pull_request", {"pull_request": {}}, trial.REPOSITORY, False),
    ))
    event_path = directory / "event.json"
    for label, name, payload, repository, allowed in cases:
        assert trial.allowed_event(name, payload, repository) is allowed, label
        event_path.write_text(json.dumps(payload), encoding="utf-8")
        environment = {"GITHUB_EVENT_PATH": str(event_path)}
        if name is not None:
            environment["GITHUB_EVENT_NAME"] = name
        if repository is not None:
            environment["GITHUB_REPOSITORY"] = repository
        with patch.dict(os.environ, environment, clear=True), \
                patch.object(trial.subprocess, "check_output", return_value=sha + "\n") as git:
            if allowed:
                assert trial.require_trial_event() == sha
                git.assert_called_once_with(["git", "rev-parse", "HEAD"], cwd=trial.ROOT, text=True)
            else:
                rejected(trial.require_trial_event, label)
                git.assert_not_called()

    event_path.write_text(json.dumps(event), encoding="utf-8")
    environment = {"GITHUB_EVENT_PATH": str(event_path), "GITHUB_EVENT_NAME": "pull_request",
                   "GITHUB_REPOSITORY": trial.REPOSITORY}
    with patch.dict(os.environ, environment, clear=True):
        # PR 测试合并提交与旧提交都不能替代实际 head。
        for actual in ("b" * 40, sha[:-1], ""):
            with patch.object(trial.subprocess, "check_output", return_value=actual):
                rejected(trial.require_trial_event, "接受了不匹配的 checkout SHA")
        for enabled, approved in ((False, False), (True, True), (False, True)):
            with patch.object(service, "TRIAL_TRANSLATION_ENABLED", enabled), \
                    patch.object(service, "QUALITY_APPROVED", approved), \
                    patch.object(trial.subprocess, "check_output") as git:
                rejected(trial.require_trial_event, "接受了错误的试用/质量 gate")
                git.assert_not_called()
        missing_sha = deepcopy(event)
        del missing_sha["pull_request"]["head"]["sha"]
        event_path.write_text(json.dumps(missing_sha), encoding="utf-8")
        with patch.object(trial.subprocess, "check_output", return_value=sha):
            rejected(trial.require_trial_event, "缺少 head SHA 仍被接受", (RuntimeError, KeyError))
    with patch.dict(os.environ, {}, clear=True):
        rejected(trial.require_trial_event, "没有事件上下文仍被接受")
    assert service.TRIAL_TRANSLATION_ENABLED is True and service.QUALITY_APPROVED is False
    print(f"PASS trial event boundary: {len(cases)} event/head/repository cases, exact SHA and gates")


def check_model_roots(directory):
    source = directory / "source"
    portable = directory / "portable"
    with patch.dict(os.environ, {"LOCALAPPDATA": str(directory / "unused-user-root")}):
        with patch.object(service, "__file__", str(source / "translation" / "service.py")), \
                patch.object(service.sys, "frozen", False, create=True):
            expected = source / "translation-models"
            assert service.model_directory() == expected
            assert service.TranslationService().root == expected
        roots = []
        for name in ("GridStruct-V2.exe", "GridStruct-V2 识别文档.exe"):
            with patch.object(service.sys, "frozen", True, create=True), \
                    patch.object(service.sys, "executable", str(portable / name)), \
                    patch.object(service.sys, "_MEIPASS", str(portable / "_internal"), create=True):
                roots.append(service.model_directory())
                assert service.TranslationService().root == portable / "translation"
        assert roots == [portable / "translation"] * 2
    assert not source.exists() and not portable.exists(), "查找模型不应创建目录或复制权重"
    assert not (directory / "unused-user-root").exists()
    print("PASS model roots: source translation-models; both frozen EXEs share adjacent translation")


def check_downloads(directory):
    payload = b"SYNTHETIC ASSET - NOT MODEL WEIGHTS"
    digest = hashlib.sha256(payload).hexdigest()
    url = "https://example.invalid/synthetic.bin"
    for label, expected_hash, expected_size, valid in (
        ("valid", digest, len(payload), True),
        ("wrong-sha", "0" * 64, len(payload), False),
        ("too-short", digest, len(payload) + 1, False),
        ("too-long", digest, len(payload) - 1, False),
    ):
        target = directory / label
        assets = {"synthetic.bin": (url, expected_hash, expected_size)}
        with patch.object(trial, "ASSETS", assets), \
                patch.object(trial, "urlopen", side_effect=lambda *a, **k: io.BytesIO(payload)) as opened:
            if valid:
                trial.download_assets(target)
                assert (target / "synthetic.bin").read_bytes() == payload
            else:
                rejected(lambda: trial.download_assets(target), f"下载 {label} 未被拒绝")
                assert not (target / "synthetic.bin").exists()
            opened.assert_called_once_with(url, timeout=60)
            assert not list(target.glob("*.part")), f"{label} 留下部分资产"

    assets = {"synthetic.bin": (url, digest, len(payload))}
    with patch.object(trial, "ASSETS", assets), \
            patch.object(trial, "urlopen", side_effect=AssertionError("缓存检查不应联网")):
        trial.download_assets(directory / "valid")
        for label, content in (("cached-sha", b"x" * len(payload)), ("cached-size", payload + b"x")):
            target = directory / label
            target.mkdir()
            cached = target / "synthetic.bin"
            cached.write_bytes(content)
            rejected(lambda: trial.download_assets(target), f"已有 {label} 未被拒绝")
            assert cached.read_bytes() == content, "拒绝已有坏资产时不应覆盖它"
    print("PASS synthetic downloads: exact bytes/hash, wrong SHA, short/long size, cache validation and cleanup")


def main():
    # 所有下载只走受控 BytesIO；漏掉替身会立即失败，不能触达外网。
    with patch("urllib.request.urlopen", side_effect=AssertionError("不允许真实网络下载")), \
            patch.object(trial, "urlopen", side_effect=AssertionError("不允许真实资产下载")), \
            TemporaryDirectory(prefix="gridstruct-trial-check-") as temporary:
        directory = Path(temporary).resolve()
        check_events(directory)
        check_model_roots(directory)
        check_downloads(directory)
    print("PASS translation trial checks; synthetic boundaries only, no model quality or Windows acceptance claim")


if __name__ == "__main__":
    main()
