from unittest.mock import patch

import pytest
from PySide6.QtCore import QOperatingSystemVersion as OS
from PySide6.QtWidgets import QApplication

from ui.chrome import native_corners


@pytest.mark.parametrize("system, build, platform, expected", [
    (OS.Windows, 21999, "windows", False),
    (OS.Windows, 22000, "windows", True),
    (OS.Windows, 22631, "offscreen", False),
    (OS.MacOS, 22631, "windows", False),
])
def test_native_corners(system, build, platform, expected):
    with patch.object(OS, "current", return_value=OS(system, 10, 0, build)), \
            patch.object(QApplication, "platformName", return_value=platform):
        assert native_corners() is expected
