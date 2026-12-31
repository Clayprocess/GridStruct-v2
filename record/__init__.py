"""区域录制公开入口（PEP 562 惰性导出）。"""

__all__ = ["RecordFlow"]


def __getattr__(name: str):
    if name == "RecordFlow":
        from .flow import RecordFlow
        globals()[name] = RecordFlow
        return RecordFlow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
