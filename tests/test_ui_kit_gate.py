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
        "ui/a.py:1",
    ]


def test_nested_business_code_and_qml(tmp_path):
    page = tmp_path / "feature/ui"
    page.mkdir(parents=True)
    (page / "editor.py").write_text("from PySide6 import QtWidgets\nwidget = QtWidgets.QComboBox\n")
    (page / "actions.qml").write_text("Item { Component.onCompleted: host.setStyleSheet(qss) }")
    errors = check(tmp_path, {})
    assert len(errors) == 2 and all(e.startswith("feature/ui/") for e in errors)


def test_ui_only_exempts_kit_implementation(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    for name in ("primitives.py", "chrome.py"):
        (ui / name).write_text("box = QComboBox()\n")
    (ui / "floating_tools.py").write_text('scheme = self.findChild(QComboBox, "TableScheme")\n')
    assert check(tmp_path, {}) == []
    (ui / "new.py").write_text('box = QComboBox()\ncolor = "#abc"\n')
    assert [e.split()[0] for e in check(tmp_path, {})] == ["ui/new.py:1", "ui/new.py:2"]


def test_ui_legacy_site_does_not_exempt_file(tmp_path):
    (tmp_path / "ui").mkdir()
    page = tmp_path / "ui/translation_preview.py"
    legacy = {"ui/translation_preview.py": ("self.direction = QComboBox()",)}
    statement = "self.direction = QComboBox()\n"
    page.write_text(statement)
    assert check(tmp_path, legacy) == []
    for addition in (statement, "def new_selector(): return QComboBox()\n",
                     "self.findChild(QComboBox(), 'other')\n"):
        page.write_text(statement + addition)
        errors = check(tmp_path, legacy)
        assert len(errors) == 1 and "ui/translation_preview.py:2" in errors[0]
    page.write_text("self.direction = AppDropdown()\n")
    assert "白名单" in check(tmp_path, legacy)[0]
    assert check(tmp_path, {}) == []


def test_new_control_sites(tmp_path):
    page = tmp_path / "new.py"
    for source, required in (
        ("from PySide6.QtWidgets import QButtonGroup as Group\ngroup = Group(self)", "AppSegmented"),
        ("class Modes(QButtonGroup): pass", "AppSegmented"),
        ("from PySide6.QtWidgets import QButtonGroup as Group\nclass Modes(Group): pass", "AppSegmented"),
        ("class LocalSegmented(QWidget): pass", "AppSegmented"),
        ("pill = motion.SelectionPill(self)", "AppSegmented"),
        ("button.setAutoExclusive(True)", "AppSegmented"),
        ("box.setObjectName('TextSegment')", "AppSegmented"),
        ("class MyToast(QFrame): pass", "AppToast"),
        ("class ZoomToast: pass", "AppToast"),
        ("tip.setObjectName('ZoomHud')", "AppToast"),
        ("tip = QLabel(self, Qt.ToolTip | Qt.FramelessWindowHint)", "AppToast"),
        ("QToolTip.showText(pos, text)", "AppToast"),
        ("class Prompt(QDialog): pass", "BaseDialog"),
        ("box = QMessageBox()", "BaseDialog"),
        ("QtWidgets.QMessageBox.warning(self, title, message)", "BaseDialog"),
        ("class Prompt(QtWidgets.QDialog): pass", "BaseDialog"),
    ):
        page.write_text(source)
        error, = check(tmp_path, {})
        assert required in error
    page.write_text("bar = AppSegmented(items)\nAppToast(msg)\nshow_toast(msg)\nbutton.setToolTip(key)\n")
    assert check(tmp_path, {}) == []
    (tmp_path / "card.qml").write_text("ButtonGroup {}\nToast {}")
    assert len(check(tmp_path, {})) == 2


def test_tooltip_window_flags(tmp_path):
    page = tmp_path / "feedback.py"
    page.write_text(
        "def zoom_tip(parent):\n"
        "    flags = Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput\n"
        "    label = QLabel('150%', parent, flags)\n"
        "    QTimer.singleShot(1000, label.hide)\n"
        "def caption(parent):\n"
        "    flags = Qt.Widget\n"
        "    label = QLabel('100%', parent, flags)\n"
        "    label.setToolTip('zoom')\n"
    )
    error, = check(tmp_path, {})
    assert error.startswith("feedback.py:3 ") and "AppToast" in error


def test_multiline_qml_controls(tmp_path):
    page = tmp_path / "Card.qml"
    page.write_text(
        "Item {\n"
        "    ButtonGroup\n    { id: modes }\n"
        "    component ZoomToast: Label { Timer {} }\n"
        "    ZoomToast { text: '150%' }\n"
        "}\n"
    )
    assert check(tmp_path, {}) == [
        "Card.qml:2 请用 AppSegmented",
        "Card.qml:4 请用 AppToast / show_toast",
        "Card.qml:5 请用 AppToast / show_toast",
    ]
    page.write_text("// ZoomToast {}\nItem { ToolTip { text: 'ButtonGroup {}' } AppToast {} AppSegmented {} }")
    assert check(tmp_path, {}) == []


def test_new_control_ratchet(tmp_path):
    page = tmp_path / "old.py"
    for statement in ("group = QButtonGroup(self)", "tip.setObjectName('PinHud')"):
        legacy = {"old.py": (statement,)}
        page.write_text(statement)
        assert check(tmp_path, legacy) == []
        page.write_text((statement + "\n") * 2)
        error, = check(tmp_path, legacy)
        assert "old.py:2" in error
        page.write_text("")
        error, = check(tmp_path, legacy)
        assert "白名单" in error


def test_custom_style_ratchet(tmp_path):
    (tmp_path / "styles").mkdir()
    theme = tmp_path / "styles/theme.py"
    legacy = {"styles/theme.py": ("#PinHud",)}
    theme.write_text('qss = "QLabel#PinHud {} QFrame#Toast {} QPushButton#ToastAction {}"')
    assert check(tmp_path, legacy) == []
    theme.write_text('qss = "QLabel#PinHud {} QLabel#PinHud {} QFrame#ZoomToast {} QFrame#NewSegment {}"')
    assert len(check(tmp_path, legacy)) == 3
    theme.write_text('qss = "QFrame#Toast {}"')
    assert "白名单" in check(tmp_path, legacy)[0]
