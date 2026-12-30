"""GridStruct 便携版按需更新。导入模块不会访问网络。

使用 check_update(root, current_version=VERSION) 检查。用户确认后 stage_update(plan)，再交给
handoff 等待父进程退出，或在文件未占用时直接 apply_staged_update。
"""

from .transaction import recover_update
from .apply import apply_staged_update, handoff
from .client import (
    DEFAULT_MANIFEST_URL, DownloadIncomplete, HashMismatch, InvalidUpdateAddress, StagedUpdate, UpdateChanged,
    UpdatePlan, UpdateStorageError,
    check_update, manifest_url, stage_update,
)
from .client import _get as open_update_url
from .manifest import (
    EXES, UPDATER, GITHUB_HOSTS, GITHUB_RELEASES, LAYERS, MAX_MANIFEST, ManifestError, checked_path, content_hash,
    describe, layer_for, normalize_source, origin, parse_manifest, parse_previous_manifest, validate_path, version_key,
)

__all__ = [
    "recover_update", "apply_staged_update", "handoff", "StagedUpdate", "UpdatePlan", "check_update",
    "EXES", "UPDATER", "GITHUB_HOSTS", "GITHUB_RELEASES", "manifest_url", "stage_update", "LAYERS", "MAX_MANIFEST",
    "DEFAULT_MANIFEST_URL", "checked_path", "content_hash",
    "describe", "layer_for", "normalize_source", "origin", "parse_manifest", "parse_previous_manifest", "validate_path", "version_key",
    "open_update_url", "DownloadIncomplete", "HashMismatch", "ManifestError", "InvalidUpdateAddress",
    "UpdateChanged", "UpdateStorageError",
]
