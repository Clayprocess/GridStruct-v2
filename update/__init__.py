"""GridStruct 便携版按需更新。导入模块不会访问网络。

显式检查使用 fetch_manifest 和 changed_layers。用户确认后 stage_update，再交给
handoff 等待父进程退出，或在文件未占用时直接 apply_staged_update。
"""

from .apply import apply_staged_update, handoff
from .client import StagedUpdate, changed_layers, fetch_manifest, manifest_url, stage_update
from .manifest import (
    LAYERS, MAX_MANIFEST, checked_path, content_hash, describe, layer_for, origin, parse_manifest,
)

__all__ = [
    "apply_staged_update", "handoff", "StagedUpdate", "changed_layers", "fetch_manifest",
    "manifest_url", "stage_update", "LAYERS", "MAX_MANIFEST", "checked_path", "content_hash",
    "describe", "layer_for", "origin", "parse_manifest",
]
