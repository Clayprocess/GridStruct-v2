import os

import pytest
from hypothesis import HealthCheck, settings

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


settings.register_profile(
    "ci",
    max_examples=40,
    stateful_step_count=20,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile("deep", max_examples=250, stateful_step_count=50, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def light_theme(qapp):
    """按真实应用主题测量控件，退出时也能回到未加载主题的 Qt 初始状态。"""
    from styles import apply_theme
    from styles.theme import _system_scheme_changed
    from ui import install_theme_updates

    previous = qapp.property("theme_preference")
    sheet = qapp.styleSheet()
    palette = qapp.palette()
    apply_theme(qapp, "light")
    try:
        yield
    finally:
        if previous is None:
            qapp.styleHints().colorSchemeChanged.disconnect(_system_scheme_changed)
            qapp.setStyleSheet(sheet)
            qapp.setPalette(palette)
            # 清除测试属性不代表切换主题，不能让监听器把 None 广播给只接受明暗模式的控件。
            updates = install_theme_updates(qapp)
            qapp.removeEventFilter(updates)
            try:
                qapp.setProperty("theme_mode", None)
            finally:
                qapp.installEventFilter(updates)
            qapp.setProperty("theme_preference", None)
        else:
            apply_theme(qapp, previous)
