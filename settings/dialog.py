# 设置窗口：左侧纵向导航、右侧分组卡片（对齐 PixPin 配置窗口），QSettings 持久化。
# organization/app 名按任务约定为 GridStruct/GridStruct。

import re
import sys
from pathlib import Path
from subprocess import list2cmdline

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QCheckBox, QLineEdit, QPushButton,
    QFileDialog, QWidget, QApplication, QKeySequenceEdit, QListWidget, QListWidgetItem,
    QStackedWidget, QScrollArea, QFrame,
)
from PySide6.QtCore import QEvent, QSettings, Qt, QUrl, QUrlQuery, QSize, QTimer, Slot
from PySide6.QtGui import QDesktopServices, QKeySequence, QIcon

from ui import (
    BaseDialog, TranslationTask, ask_confirmation, show_message, show_toast, subscribe_theme,
    tinted_icon, translation_installed,
)
from styles import apply_theme
from styles import tokens as T
from tray import HOTKEY_DEFAULTS, parse_hotkey
from .storage import get_settings, translation_warmup_enabled

_ORG, _APP = "GridStruct", "GridStruct"
_VERSION = "0.2.4"
_FEEDBACK_TEMPLATE = (
    f"【GridStruct-V2 反馈】\n版本：{_VERSION}\n"
    "问题类型：功能异常 / 界面 / 识别效果 / 建议（保留一项）\n"
    "复现步骤：\n实际结果：\n期望结果："
)
# 保留旧版内部标识，避免升级后自启项失联或重复。
_AUTOSTART_VALUE = "PixShot"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def check_updates(parent=None):
    """便携版由用户选择是否访问发布页，不在后台联网。"""
    if ask_confirmation(parent, "检查更新",
                        f"当前版本 {_VERSION}。是否打开项目发布页查看可用版本？",
                        confirm_text="打开发布页"):
        if not QDesktopServices.openUrl(QUrl("https://github.com/Clayprocess/GridStruct-v2/releases")):
            show_message(parent, "无法打开发布页", "系统未能打开浏览器，请检查默认浏览器设置后重试。")


def _read_autostart():
    """读开机自启（Windows）：注册表里原样的（命令, 类型），无值视为关闭返回 None。
    保留原值而不是开关：自启可能指向另一个目录的版本，保存失败回滚时要原样写回。"""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            return winreg.QueryValueEx(k, _AUTOSTART_VALUE)
    except OSError:
        return None


def _write_autostart(enabled: bool):
    """写入可从任意工作目录启动的命令，失败交由设置窗口报告。"""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY,
                           0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, _AUTOSTART_VALUE, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(k, _AUTOSTART_VALUE)
            except FileNotFoundError:
                pass  # 已关闭时再次保存，无需创建值。


def _restore_autostart(entry):
    """保存失败时把自启原样写回：entry 是打开设置时读到的（命令, 类型），空表示原来没开。"""
    if not entry:
        _write_autostart(False)
        return
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY,
                           0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, _AUTOSTART_VALUE, 0, entry[1], entry[0])


def _autostart_command() -> str:
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return list2cmdline([str(executable.with_name("GridStruct-V2.exe"))])
    pythonw = executable.with_name("pythonw.exe")
    return list2cmdline([str(pythonw), "-X", "utf8", str(Path(__file__).resolve().parents[1] / "main.py")])


_TRAY_HINT = "开机自启与全局快捷键请在托盘「设置」中修改"
_HOTKEY_LABELS = {"screenshot": "截图", "document": "识别文档"}
# 导航顺序：页面名、Lucide 图标、构建方法名。
_PAGES = (("通用", "settings", "_general_page"), ("截图", "scan", "_shot_page"),
          ("保存", "save", "_save_page"), ("文字识别", "scan-text", "_ocr_page"),
          ("快捷键", "keyboard", "_hotkey_page"), ("关于", "info", "_about_page"))


def _divider() -> QFrame:
    line = QFrame()
    line.setObjectName("SettingsDivider")
    return line


class _Navigation(QListWidget):
    def _focus_ring(self, keyboard):
        if self.property("keyboardFocus") != keyboard:
            self.setProperty("keyboardFocus", keyboard)
            self.style().unpolish(self)
            self.style().polish(self)
            self.viewport().update()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._focus_ring(event.reason() in (
            Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason, Qt.OtherFocusReason))

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._focus_ring(False)

    def mousePressEvent(self, event):
        self._focus_ring(False)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        self._focus_ring(True)
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.ignore()  # 交回对话框的默认保存键。
            return
        super().keyPressEvent(event)


class _Card(QFrame):
    """一组设置：圆角卡片，行与行之间一条细线；名称在左、控件在右侧对齐列。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("SettingsCard")
        self._rows = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(T.SPACE_4 + T.SPACE_1, T.SPACE_1, T.SPACE_4 + T.SPACE_1, T.SPACE_1)
        self._layout.setSpacing(0)

    def _add(self, layout, hint: str):
        # 卡片内不套 QWidget：全局 QWidget 底色会盖住卡片色，只用布局排版。
        if self._layout.count():
            self._layout.addWidget(_divider())
        box = QVBoxLayout()
        box.setContentsMargins(0, T.SPACE_3, 0, T.SPACE_3)
        box.setSpacing(T.SPACE_1)
        box.addLayout(layout)
        if hint:
            note = QLabel(hint)
            note.setProperty("class", "muted")
            note.setWordWrap(True)
            box.addWidget(note)
        self._layout.addLayout(box)

    def row(self, name: str, control, hint: str = ""):
        line = QHBoxLayout()
        self._rows.append(line)
        label = QLabel(name)
        line.addWidget(label, 1)
        if isinstance(control, QWidget):
            control.setFixedWidth(T.SETTINGS_CONTROL_WIDTH)
            label.setBuddy(control)
            line.addWidget(control)
        else:
            line.addLayout(control, 2)
        self._add(line, hint)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 窄卡片把控件移到标题下方，路径和反馈按钮都能使用整行。
        narrow = self.width() < 2 * T.SETTINGS_CONTROL_WIDTH
        for line in self._rows:
            line.setDirection(QHBoxLayout.TopToBottom if narrow else QHBoxLayout.LeftToRight)
            line.setSpacing(T.SPACE_2 if narrow else T.SPACE_4)

    def check(self, box: QCheckBox, hint: str = ""):
        line = QHBoxLayout()
        line.addWidget(box)
        self._add(line, hint)

    def widget(self, widget: QWidget, hint: str = ""):
        line = QHBoxLayout()
        line.addWidget(widget, 0, Qt.AlignLeft)
        self._add(line, hint)


class _Page(QScrollArea):
    """一个导航页：标题、组标题在卡片外上方；内容超长时只滚动右侧。"""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("SettingsScroll")
        self.setFocusPolicy(Qt.NoFocus)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("SettingsPage")
        self._layout = QVBoxLayout(inner)
        self._layout.setContentsMargins(T.SPACE_4 + T.SPACE_2, T.SPACE_4, T.SPACE_4 + T.SPACE_2, T.SPACE_4)
        self._layout.setSpacing(T.SPACE_2)
        heading = QLabel(title)
        heading.setProperty("class", "pagetitle")
        self._layout.addWidget(heading)
        self._layout.addStretch()
        self.setWidget(inner)

    def group(self, title: str) -> _Card:
        stretch = self._layout.count() - 1
        label = QLabel(title)
        label.setProperty("class", "grouptitle")
        self._layout.insertSpacing(stretch, T.SPACE_2)
        self._layout.insertWidget(stretch + 1, label)
        card = _Card()
        self._layout.insertWidget(stretch + 2, card)
        return card


class _PackageTask(TranslationTask):
    def __init__(self, action, path):
        super().__init__()
        self.action, self.path = action, path
        if action == "download":
            from translation import download_identity
            self.identity = download_identity()

    def run(self):
        from translation import install_package, uninstall_package
        if self.action == "download":
            from translation import download_package
            download_package(cancel=self.cancel.is_set, on_stage=self.progress.emit, queued_identity=self.identity)
            return "下载完成，已安装并通过校验。"
        if self.action == "discard":
            from translation import discard_download
            discard_download()
            return "已清除未完成的下载。"
        if self.action == "import":
            changed = install_package(self.path, cancel=self.cancel.is_set, on_stage=self.progress.emit)
            return "导入完成。" if changed else "已安装，文件校验通过。"
        self.client.release()
        if self.action == "uninstall":
            self.progress.emit("正在卸载扩展包…")
            uninstall_package()
            return "已卸载扩展包。"
        return "已释放翻译内存，或当前没有加载模型。"


class SettingsDialog(BaseDialog):
    def __init__(self, parent=None, apply_hotkeys=None):
        """apply_hotkeys(texts) 在确认时注册新热键，失败返回原因；不传时禁止修改托盘管理的设置。"""
        super().__init__(parent)
        self._apply_hotkeys = apply_hotkeys
        # 模态设置会禁用贴图输入，必须位于已有置顶贴图之上。
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.setWindowTitle("设置")
        self.resize(760, 540)
        self.setMinimumSize(640, 440)
        self._s = get_settings()
        self._original_theme = self._s.value("theme", "system")
        self._original_language = self._s.value("language", "system")

        self._nav = _Navigation()
        self._nav.setObjectName("SettingsNav")
        self._nav.setFixedWidth(T.SETTINGS_NAV_WIDTH)
        self._nav.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        self._nav.setFocusPolicy(Qt.StrongFocus)
        self._nav.setAttribute(Qt.WA_MacShowFocusRect, False)
        self._nav.setAccessibleName("设置分类")
        self._pages = QStackedWidget()
        for title, _icon, build in _PAGES:
            self._nav.addItem(QListWidgetItem(title))
            self._pages.addWidget(getattr(self, build)(title))
        self._nav.currentRowChanged.connect(self._pages.setCurrentIndex)
        self._nav.setCurrentRow(0)
        subscribe_theme(self._refresh_theme)

        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存设置")
        ok.setProperty("class", "primary")
        ok.clicked.connect(self._save)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(T.SPACE_4 + T.SPACE_2, T.SPACE_3, T.SPACE_4 + T.SPACE_2, T.SPACE_3)
        buttons.setSpacing(T.SPACE_2)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(ok)

        body = QWidget()
        body.setObjectName("SettingsBody")
        right = QVBoxLayout(body)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._pages, 1)
        right.addWidget(_divider())
        right.addLayout(buttons)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._nav)
        layout.addWidget(body, 1)
        ok.setDefault(True)

    @Slot(str)
    def _refresh_theme(self, mode):
        """导航图标随主题和选中态换色：选中项是主色底，图标要反白。"""
        t = T.THEMES[mode]
        for row, (_title, name, _build) in enumerate(_PAGES):
            icon = tinted_icon(name, t["foreground"], T.ICON_SIZE, QIcon())
            tinted_icon(name, t["primary_foreground"], T.ICON_SIZE, icon, QIcon.Selected)
            self._nav.item(row).setIcon(icon)

    # ---------- 通用 ----------

    def _general_page(self, title) -> QWidget:
        page = _Page(title)
        self._theme = QComboBox()
        self._theme.addItem("浅色", "light")
        self._theme.addItem("深色", "dark")
        self._theme.addItem("跟随系统", "system")
        cur = self._s.value("theme", "system")
        self._theme.setCurrentIndex(max(0, self._theme.findData(cur)))
        self._theme.currentIndexChanged.connect(self._on_theme_changed)
        page.group("外观").row("主题", self._theme)

        self._language = QComboBox()
        self._language.addItem("跟随系统", "system")
        self._language.addItem("简体中文", "zh_CN")
        self._language.setCurrentIndex(max(0, self._language.findData(self._original_language)))
        page.group("语言").row("界面语言", self._language,
                               "当前界面支持简体中文；其他系统语言使用中文。更改后需重启。")

        self._autostart = QCheckBox("开机后自动启动")
        if sys.platform != "win32":
            self._autostart.setEnabled(False)
            self._autostart.setToolTip("仅 Windows 支持")
        else:
            # 保存失败时把注册表恢复成打开设置时的样子。
            self._original_autostart = _read_autostart()
            self._autostart.setChecked(bool(self._original_autostart))
        if self._apply_hotkeys is None:
            self._autostart.setEnabled(False)
        page.group("启动").check(self._autostart, _TRAY_HINT if self._apply_hotkeys is None else "")
        return page

    def _on_theme_changed(self, _idx: int):
        mode = self._theme.currentData()
        apply_theme(QApplication.instance(), mode)

    def reject(self):
        apply_theme(QApplication.instance(), self._original_theme)
        super().reject()

    # ---------- 截图 ----------

    def _shot_page(self, title) -> QWidget:
        page = _Page(title)
        self._snap_only = QCheckBox("仅吸附窗口")
        self._snap_only.setChecked(self._s.value("snap_only_window", False, type=bool))
        self._guides = QCheckBox("显示十字辅助线")
        self._guides.setChecked(self._s.value("capture_guides", False, type=bool))
        detect = page.group("自动识别")
        detect.check(self._snap_only, "开启后只框选整个窗口，不再识别按钮、输入框等控件。")
        detect.check(self._guides)
        self._same_color = QCheckBox("所有标注工具使用同一颜色")
        self._same_color.setChecked(self._s.value("same_tool_color", True, type=bool))
        page.group("标注").check(self._same_color, "高亮笔保留自己的颜色。")
        self._confirm_exit = QCheckBox("退出截图时，如有未保存的标注先确认")
        self._confirm_exit.setChecked(self._s.value("capture/confirm_exit", False, type=bool))
        page.group("退出").check(self._confirm_exit, "按 Esc、点关闭、托盘退出或改做长截图时生效；没有标注时直接退出。")
        return page

    # ---------- 保存 ----------

    def _save_page(self, title) -> QWidget:
        page = _Page(title)
        row = QHBoxLayout()
        row.setSpacing(T.SPACE_2)
        self._shot_dir = QLineEdit(self._s.value("screenshot_dir", ""))
        self._shot_dir.setAccessibleName("保存目录")
        self._shot_dir.setToolTip(self._shot_dir.text())
        self._shot_dir.textChanged.connect(self._shot_dir.setToolTip)
        self._shot_dir.setPlaceholderText("默认：图片文件夹")
        browse = QPushButton("浏览")
        browse.setProperty("class", "secondary")
        browse.clicked.connect(self._browse_dir)
        row.addWidget(self._shot_dir, 1)
        row.addWidget(browse)
        self._img_fmt = QComboBox()
        self._img_fmt.addItems(["png", "jpg"])
        self._img_fmt.setCurrentText(self._s.value("image_format", "png"))
        card = page.group("保存")
        card.row("保存目录", row)
        card.row("图片格式", self._img_fmt, "PNG 无损；JPG 文件更小，适合照片类截图。")
        return page

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择保存目录")
        if d:
            self._shot_dir.setText(d)

    # ---------- 文字识别 ----------

    def _ocr_page(self, title) -> QWidget:
        page = _Page(title)
        self._ocr_copy = QCheckBox("识别完成后直接复制文字")
        self._ocr_copy.setChecked(self._s.value("ocr/direct_copy", False, type=bool))
        group = page.group("识别结果")
        group.check(self._ocr_copy, "开启后不显示复核窗口。识别在本机完成，不上传图片。")
        self._ocr_pin = QCheckBox("贴图后自动识别文字")
        self._ocr_pin.setChecked(self._s.value("ocr/auto_pin", True, type=bool))
        group.check(self._ocr_pin, "先显示贴图再在后台识别，识别失败不影响贴图；完成后可滑选、双击复制文字。")

        card = page.group("离线翻译扩展包")
        self._package_status = QLabel()
        self._package_status.setTextFormat(Qt.PlainText)
        self._package_status.setWordWrap(True)
        self._package_result = QLabel()
        self._package_result.setWordWrap(True)
        self._package_result.setTextFormat(Qt.PlainText)
        self._package_result.hide()
        actions = QVBoxLayout()
        buttons = QHBoxLayout()
        self._download = QPushButton("下载扩展包")
        self._download.clicked.connect(self._toggle_download)
        self._import_zip = QPushButton("从 ZIP 导入离线包…")
        self._import_zip.clicked.connect(self._choose_package)
        buttons.addWidget(self._package_status, 1)
        buttons.addWidget(self._download)
        buttons.addWidget(self._import_zip)
        actions.addLayout(buttons)
        self._discard = QPushButton("清除未完成的下载")
        self._discard.clicked.connect(lambda: self._package_action("discard"))
        actions.addWidget(self._discard, 0, Qt.AlignLeft)
        actions.addWidget(self._package_result)
        card._add(actions, "中 ↔ 英 · Hy-MT3 1.8B v2 · 约 1 GB · 本地 CPU 翻译。仅点击下载时连接 GitHub。"
                  "\n存放在 user-data/translation/，许可见包内 LICENSE-MODEL.txt 和 LICENSE-RUNTIME.txt。")
        actions = QHBoxLayout()
        self._release = QPushButton("立即释放翻译内存")
        self._release.clicked.connect(lambda: self._package_action("release"))
        self._uninstall = QPushButton("卸载扩展包")
        self._uninstall.clicked.connect(self._confirm_uninstall)
        actions.addWidget(self._release)
        actions.addWidget(self._uninstall)
        actions.addStretch()
        card._add(actions, "操作立即生效，取消设置不会撤销。释放内存会停止两个入口正在进行的翻译。")
        self._warmup = QCheckBox("启动后延迟预热离线翻译（默认关闭）")
        self._warmup.setChecked(translation_warmup_enabled(self._s))
        self._warmup.setEnabled(self._apply_hotkeys is not None)
        card.check(self._warmup, "下次托盘启动后加载已安装的模型，识别忙时跳过。空闲 5 分钟后释放。"
                   if self._apply_hotkeys is not None else "请在托盘「设置」中调整预热。")
        self._package_page = page
        self._session = TranslationTask.session()
        self._session.packageChanged.connect(self._refresh_package)
        self._refresh_package()
        return page

    def show_translation(self):
        self._nav.setCurrentRow(self._pages.indexOf(self._package_page))
        self._download.setFocus()
        # 预览打开设置时布局还未完成，等滚动范围确定再定位整组操作。
        QTimer.singleShot(0, self, self._show_package)

    def _show_package(self):
        scroll = self._package_page.verticalScrollBar()
        scroll.setValue(scroll.maximum())
        self._package_page.ensureWidgetVisible(self._download)

    def _toggle_download(self):
        if self._session.package_success is None:
            self._session.active.cancel.set()
            self._download.setEnabled(False)
        else:
            self._package_action("download")

    def _choose_package(self):
        path, _ = QFileDialog.getOpenFileName(self, "从 ZIP 导入离线包", "", "离线扩展包 (*.zip)")
        if path:
            self._package_action("import", path)

    def _confirm_uninstall(self):
        if ask_confirmation(self, "卸载离线翻译扩展包",
                            "将停止两个入口的翻译并删除本地扩展包，保留导入时的 ZIP。",
                            confirm_text="卸载扩展包", destructive=True):
            self._package_action("uninstall")

    def _package_action(self, action, path=None):
        _PackageTask(action, path).start()

    @Slot()
    def _refresh_package(self):
        message = self._session.package_message
        success = self._session.package_success
        busy = success is None
        downloading = busy and self._session.package_action == "download"
        self._download.setEnabled(not busy or downloading and not self._session.active.cancel.is_set())
        if not busy:
            from translation import download_state
            resumable, clearable = download_state()
            self._download.setText("继续下载" if resumable else "下载扩展包")
            self._discard.setVisible(clearable)
        else:
            self._discard.hide()
            if downloading:
                self._download.setText("取消下载")
        installed, error = translation_installed()
        self._package_status.setText("已安装" if installed else "未安装")
        self._import_zip.setEnabled(not busy)
        self._release.setEnabled(not busy)
        self._uninstall.setEnabled(installed and not busy)
        self._package_result.setText(error or message)
        self._package_result.setVisible(bool(error or message))
        self._package_result.setProperty("class", "muted" if success is not False and not error else "error")
        self._package_result.style().polish(self._package_result)
        if not busy and self._package_result.isVisible():
            self._package_page.ensureWidgetVisible(self._package_result)

    # ---------- 快捷键 ----------

    def _hotkey_page(self, title) -> QWidget:
        page = _Page(title)
        card = page.group("全局快捷键")
        self._hotkeys = {}
        for name, label in _HOTKEY_LABELS.items():
            edit = QKeySequenceEdit(QKeySequence(self._s.value(f"hotkey/{name}", HOTKEY_DEFAULTS[name]),
                                                 QKeySequence.PortableText))
            edit.setMaximumSequenceLength(1)
            edit.installEventFilter(self)
            if not HOTKEY_DEFAULTS[name]:
                # 默认不设的可选热键可以清空，清空即只走托盘；Qt 自带占位文字是英文。
                edit.setClearButtonEnabled(True)
                edit.findChild(QLineEdit).setPlaceholderText("未设置")
            edit.keySequenceChanged.connect(self._check_hotkeys)
            self._hotkeys[name] = edit
            card.row(label, edit)
        defaults = QPushButton("恢复默认")
        defaults.clicked.connect(self._reset_hotkeys)
        if self._apply_hotkeys is None:
            card.setEnabled(False)
            card.widget(defaults, _TRAY_HINT)
        else:
            card.widget(defaults, "点击输入框后按下新组合键。保存后立即生效。新组合被占用时保留原热键。识别文档默认不设快捷键，可从托盘打开。")
        self._hotkey_error = QLabel()
        self._hotkey_error.setProperty("class", "error")
        self._hotkey_error.setWordWrap(True)
        page._layout.insertWidget(page._layout.count() - 1, self._hotkey_error)
        self._check_hotkeys()
        return page

    def eventFilter(self, watched, event):
        # QKeySequenceEdit 会把 Esc 录成不受支持的组合，保留整个窗口的取消键。
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape and not event.modifiers():
            self.reject()
            return True
        return super().eventFilter(watched, event)

    def _reset_hotkeys(self):
        for name, edit in self._hotkeys.items():
            edit.setKeySequence(QKeySequence(HOTKEY_DEFAULTS[name], QKeySequence.PortableText))

    def _restore_hotkeys(self, previous):
        """保存失败时换回原快捷键；恢复不了就返回要补在提示里的说明。"""
        problem = self._apply_hotkeys(previous) if self._apply_hotkeys is not None else None
        return f"\n原快捷键恢复失败：{problem}，请重新设置快捷键。" if problem else ""

    def _hotkey_texts(self):
        return {name: edit.keySequence().toString(QKeySequence.PortableText) for name, edit in self._hotkeys.items()}

    def _check_hotkeys(self) -> bool:
        """边录边校验，确定前就把非法组合和两键重复指出来。"""
        texts = self._hotkey_texts()
        problem = ""
        for name, text in texts.items():
            if not text and not HOTKEY_DEFAULTS[name]:
                continue
            try:
                parse_hotkey(text)
            except ValueError as error:
                problem = f"{_HOTKEY_LABELS[name]}：{error}"
                break
        used = [text for text in texts.values() if text]
        if not problem and len(set(used)) < len(used):
            problem = "不同功能不能用同一个组合"
        self._hotkey_error.setText(problem)
        self._hotkey_error.setVisible(bool(problem))
        return not problem

    # ---------- 关于 ----------

    def _about_page(self, title) -> QWidget:
        page = _Page(title)
        card = page.group("GridStruct-V2")
        card.row("当前版本", QLabel(f"{_VERSION} · Windows 便携版"))
        self._help_link = QPushButton("使用说明")
        self._help_link.setProperty("class", "ghost")
        self._help_link.clicked.connect(self._open_help)
        card.row("帮助", self._help_link)
        recipient = self._s.value("feedback/email", "", type=str).strip()
        teams = QPushButton("打开 Teams")
        teams.setEnabled(bool(re.fullmatch(r"[^@\s,;]+@[^@\s,;]+", recipient)))
        teams.clicked.connect(lambda: self._open_feedback(recipient))
        copy = QPushButton("复制反馈模板")

        def copy_template():
            QApplication.clipboard().setText(_FEEDBACK_TEMPLATE)
            show_toast("已复制反馈模板")

        copy.clicked.connect(copy_template)
        actions = QHBoxLayout()
        actions.setSpacing(T.SPACE_2)
        actions.addWidget(teams)
        actions.addWidget(copy)
        hint = ("在公司 Teams 中编辑并发送。无法登录时，可复制模板另行反馈。"
                if teams.isEnabled() else "尚未配置有效的 Teams 收件人，可复制模板后交给维护者。")
        card.row("反馈问题", actions, hint)
        updates = QPushButton("检查更新")
        updates.clicked.connect(lambda: check_updates(self))
        card.widget(updates, "截图、贴图与中英文 OCR 均在本机处理。")
        return page

    def _open_help(self):
        url = QUrl("https://github.com/Clayprocess/GridStruct-v2#readme")
        if not QDesktopServices.openUrl(url):
            show_message(self, "无法打开使用说明", "请检查默认浏览器设置。")

    def _open_feedback(self, recipient):
        url = QUrl("https://teams.microsoftonline.cn/l/chat/0/0")
        query = QUrlQuery()
        # QUrlQuery 会保留字面上的加号；Teams 按表单解码时会把它当成空格。
        for key, value in (("users", recipient), ("message", _FEEDBACK_TEMPLATE)):
            query.addQueryItem(key, bytes(QUrl.toPercentEncoding(value)).decode("ascii"))
        url.setQuery(query)
        if not QDesktopServices.openUrl(url):
            show_message(self, "无法打开 Teams", "请检查默认浏览器设置，或点击“复制反馈模板”另行反馈。")

    # ---------- 保存 ----------

    def _save(self):
        """快捷键、开机自启先生效再写配置；任何一步失败，已生效的部分都恢复原样，不留“提示失败却改了一半”。"""
        previous_hotkeys = {}
        texts = {}
        if self._apply_hotkeys is not None:
            if not self._check_hotkeys():
                self._nav.setCurrentRow(4)
                show_message(self, "热键无效", self._hotkey_error.text())
                return
            for name, default in HOTKEY_DEFAULTS.items():
                text = self._s.value(f"hotkey/{name}", default)
                try:
                    parse_hotkey(text)
                except ValueError:
                    # 与启动时的配置回退一致，回滚必须恢复实际使用的组合。
                    text = default
                previous_hotkeys[name] = text
            texts = self._hotkey_texts()
            problem = self._apply_hotkeys(texts)
            if problem:
                self._nav.setCurrentRow(4)
                show_message(self, "快捷键冲突", problem)
                return
        autostart = self._apply_hotkeys is not None and sys.platform == "win32"
        if autostart:
            try:
                _write_autostart(self._autostart.isChecked())
            except OSError as exc:
                show_message(self, "无法保存设置",
                             f"开机自启设置失败：{exc}" + self._restore_hotkeys(previous_hotkeys))
                return
        values = {f"hotkey/{name}": text for name, text in texts.items()}
        values.update({
            "theme": self._theme.currentData(),
            "language": self._language.currentData(),
            "screenshot_dir": self._shot_dir.text(),
            "image_format": self._img_fmt.currentText(),
            "snap_only_window": self._snap_only.isChecked(),
            "capture_guides": self._guides.isChecked(),
            "same_tool_color": self._same_color.isChecked(),
            "ocr/direct_copy": self._ocr_copy.isChecked(),
            "ocr/auto_pin": self._ocr_pin.isChecked(),
            "capture/confirm_exit": self._confirm_exit.isChecked(),
        })
        if self._apply_hotkeys is not None:
            values["translation/warmup"] = self._warmup.isChecked()
        if autostart:
            values["autostart"] = self._autostart.isChecked()
        before = {key: self._s.value(key) for key in values if self._s.contains(key)}
        for key, value in values.items():
            self._s.setValue(key, value)
        self._s.sync()
        if self._s.status() != QSettings.NoError:
            # 没写进磁盘：内存里的配置、已注册的快捷键、注册表里的自启都回到打开设置前。
            for key in values:
                if key in before:
                    self._s.setValue(key, before[key])
                else:
                    self._s.remove(key)
            message = "配置目录不可写，请将应用解压到有写入权限的目录。" + self._restore_hotkeys(previous_hotkeys)
            if autostart:
                try:
                    _restore_autostart(self._original_autostart)
                except OSError as exc:
                    message += f"\n开机自启未能恢复：{exc}，请重新设置。"
            show_message(self, "无法保存设置", message)
            return
        self.accept()
        if self._language.currentData() != self._original_language:
            show_message(self.parentWidget(), "语言设置已保存", "重启 GridStruct-V2 后应用新的语言设置。")
