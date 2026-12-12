"""取词子进程不加载 Qt 或业务窗口。"""

__all__ = ["SelectionController"]


def __getattr__(name):
    if name == "SelectionController":
        from .controller import SelectionController
        return SelectionController
    raise AttributeError(name)
