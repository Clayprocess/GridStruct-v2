from unittest.mock import Mock

import pytest

from settings import dialog


def test_deferred_action_failure_allows_next_click(monkeypatch):
    timer = Mock()
    monkeypatch.setattr(dialog, "QTimer", timer)
    window = Mock(_modal_pending=None)
    window.isVisible.return_value = True
    window.isMinimized.return_value = False

    dialog.SettingsDialog._defer_modal(window, Mock(side_effect=RuntimeError("操作失败")))
    with pytest.raises(RuntimeError, match="操作失败"):
        timer.singleShot.call_args.args[2]()
    assert window._modal_pending is None

    action = Mock()
    dialog.SettingsDialog._defer_modal(window, action)
    timer.singleShot.call_args.args[2]()
    action.assert_called_once_with()
    assert window._modal_pending is None
