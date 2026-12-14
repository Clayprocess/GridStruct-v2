from tools.check_ui_kit import check


def test_ratchet_tracks_individual_sites(tmp_path):
    page = tmp_path / "page.py"
    legacy = {"page.py": ("self.layout = QComboBox()",)}
    page.write_text("self.layout = QComboBox()\n")
    assert check(tmp_path, legacy) == []
    page.write_text("self.layout = QComboBox()\n" * 2)
    assert "page.py:2" in check(tmp_path, legacy)[0]
    page.write_text("self.other = QComboBox()\n")
    assert len(check(tmp_path, legacy)) == 2
    page.write_text("self.layout = AppDropdown()\n")
    assert "白名单" in check(tmp_path, legacy)[0]
    assert check(tmp_path, {}) == []
    page.write_text("self.layout = QComboBox()\n")
    assert check(tmp_path, {})


def test_scan_scope_and_rules(tmp_path):
    for folder in ("tests", "tools", "ui", "styles", "new"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "a.py").write_text("a.setStyleSheet('bad')\n")
    (tmp_path / "styles/theme.py").write_text("app.setStyleSheet(qss)\n")
    (tmp_path / "styles/tokens.py").write_text('dark = "#abc"\n')
    (tmp_path / "entry.py").write_text(
        "from PySide6.QtWidgets import QComboBox as Box\n"
        "a = Box()\nb = QtWidgets.QComboBox()\n"
        "c = 'color: #FFff0088'\n# x.setStyleSheet('')\n"
        "d = 'QComboBox()'\n"
    )
    (tmp_path / "new/card.qml").write_text('Rectangle { color: "#abc" }\n')
    errors = check(tmp_path, {})
    assert sorted(e.split(" ", 1)[0] for e in errors) == [
        "entry.py:2", "entry.py:3", "entry.py:4", "new/a.py:1", "new/card.qml:1", "styles/a.py:1",
    ]


def test_nested_business_code_and_qml(tmp_path):
    page = tmp_path / "feature/ui"
    page.mkdir(parents=True)
    (page / "editor.py").write_text("from PySide6 import QtWidgets\nwidget = QtWidgets.QComboBox\n")
    (page / "actions.qml").write_text("Item { Component.onCompleted: host.setStyleSheet(qss) }")
    errors = check(tmp_path, {})
    assert len(errors) == 2 and all(e.startswith("feature/ui/") for e in errors)
