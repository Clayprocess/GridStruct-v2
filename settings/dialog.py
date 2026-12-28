"""设置逐项保存，Qt Quick 负责展示和文本编辑，系统变更失败只恢复本次操作。"""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from functools import partial
import logging
from pathlib import Path
import re
from subprocess import list2cmdline
import sys
from threading import Event
from urllib.parse import quote, urlencode
from uuid import uuid4

from PySide6.QtWidgets import QDialog, QFileDialog, QApplication, QPushButton, QVBoxLayout
from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QColor, QCursor, QDesktopServices
from PySide6.QtQuick import QQuickItem

import update
from qml import GeminiView
from ui import (AppButton, BaseDialog, FramelessChrome, MessageDialog, TranslationTask, ask_confirmation,
                show_message, show_toast, standard_window, subscribe_theme, translation_installed)
from styles import apply_theme, tokens as T
from tray import HOTKEY_DEFAULTS, hotkey_text, parse_hotkey
from .feedback import feedback_template
from .storage import (
    data_directory, stored_hotkeys, get_settings, translation_warmup_enabled,
    translation_glossary_enabled, translation_glossary_disabled_files,
    translation_glossary_builtin_finance_enabled,
)
from .update_errors import INVALID_ADDRESS, report_update_error

_VERSION = "0.5.2"
_FEEDBACK_FILE = Path(__file__).resolve().parents[1] / "assets/app/feedback.txt"
# 保留旧版内部标识，避免升级后自启项失联或重复。
_AUTOSTART_VALUE = "PixShot"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _feedback_recipient(config):
    recipient = config.value("feedback/email", "", type=str).strip()
    if not recipient:
        try:
            recipient = _FEEDBACK_FILE.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""
    return recipient if re.fullmatch(r"[^@\s,;]+@[^@\s,;]+", recipient) else ""


def _teams_url(recipient, message):
    # 启动页和聊天页分别解码一层，保留地址中的加号及正文里的换行。
    chat = "/_#/l/chat/0/0?" + urlencode({"users": recipient, "message": message}, quote_via=quote, safe="")
    # suppressPrompt=true 会让 Teams 启动页禁止自动拉起客户端，不能带这个参数。
    return QUrl("https://teams.microsoftonline.cn/dl/launcher/launcher.html?url="
                + quote(chat, safe="") + f"&type=chat&deeplinkId={uuid4()}"
                "&directDl=true&msLaunch=true&enableMobilePage=true")


def check_updates(parent=None):
    """托盘的手动检查与设置页共用同一入口。"""
    apply = getattr(QApplication.instance(), "apply_hotkeys", None)
    dialog = SettingsDialog.open_shared(apply, parent=parent, about=True)
    # 复用窗口时，已有的下载或重启按钮不能当作“检查更新”点击。
    if not (dialog._job or dialog._plan or dialog._stage):
        dialog._update_action()


_UPDATE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="app-update")
_LAYER_NAMES = {"app": "应用层", "models": "OCR 模型", "runtime": "运行时"}


def _plan_summary(plan):
    layers = "、".join(_LAYER_NAMES[name] for name in plan.layers)
    size = f"{plan.size / 1_000_000:.1f} MB" if plan.size >= 100_000 else f"{plan.size:,} 字节"
    change = "仅更新" if len(plan.layers) == 1 else "更新"
    kept = "离线翻译包和个人配置" if "models" in plan.layers else "OCR 模型、离线翻译包和个人配置"
    notes = " ".join(plan.notes.split())
    summary = notes if len(notes) <= 160 else notes[:159] + "…"
    return (f"发现新版本 {plan.version}　{summary}\n"
            f"{change}{layers} {size}，不改动{kept}。")


def _discard_stage(stage):
    try:
        stage.discard()
    except OSError:
        logging.exception("无法清除更新暂存目录")


class _UpdateJob:
    """线程只读安装目录与计划，界面定时取进度，关窗后没有指向 Qt 对象的回调。"""

    def __init__(self, root, url, plan):
        self.cancelled = Event()
        self.fallback = False
        self.status = ("checking", 0)
        self.future = _UPDATE_POOL.submit(self.run, root, url, plan)

    def progress(self, phase, count):
        if self.cancelled.is_set():
            raise CancelledError
        if phase == "fallback":
            self.fallback = True
            self.status = (phase, 0)
            return
        downloaded = self.status[1] + (count if phase == "downloading" else 0)
        self.status = (phase, downloaded)

    def run(self, root, url, plan):
        try:
            if plan is None:
                return update.check_update(root, url, current_version=_VERSION,
                                           progress=self.progress, cancelled=self.cancelled)
            return update.stage_update(plan, progress=self.progress, cancelled=self.cancelled)
        except CancelledError:
            return None
        except Exception as error:
            return report_update_error(root, self.status[0], error)

    def cancel(self):
        self.cancelled.set()
        # 可能刚好完成最后一次校验，界面还没取走暂存目录。
        self.future.add_done_callback(self._discard_result)

    @staticmethod
    def _discard_result(future):
        result = future.result()
        if isinstance(result, update.StagedUpdate):
            _discard_stage(result)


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
    """保存失败时把自启原样写回：entry 是本次修改前读到的（命令, 类型），空表示原来没开。"""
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


class _PackageTask(TranslationTask):
    def __init__(self, action, path, update_url=""):
        super().__init__()
        self.action, self.path = action, path
        if action == "download":
            from translation import download_identity
            self.identity = download_identity()
            self.update_url = update_url

    def run(self):
        from translation import install_package, uninstall_package
        if self.action == "download":
            from translation import download_package
            download_package(cancel=self.cancel.is_set, on_stage=self.progress.emit,
                             queued_identity=self.identity, update_url=self.update_url)
            return "下载并安装完成，可立即使用离线翻译。"
        if self.action == "discard":
            from translation import discard_download
            discard_download()
            return "已清除未完成的下载。"
        if self.action == "import":
            changed = install_package(self.path, cancel=self.cancel.is_set, on_stage=self.progress.emit)
            return "导入完成。" if changed else "离线翻译包已安装且完整，无需重复导入。"
        self.client.release()
        if self.action == "uninstall":
            self.progress.emit("正在卸载离线翻译包…")
            uninstall_package()
            return "已卸载离线翻译包。"
        return "已释放翻译占用的内存。"


class SettingsDialog(BaseDialog):
    # 独立窗口没有父对象，非模态 show() 返回后仍需持有它。
    _standalone = None

    @classmethod
    def open_from_tray(cls, apply_hotkeys, *, about=False):
        return cls.open_shared(apply_hotkeys, about=about)

    @classmethod
    def open_shared(cls, apply_hotkeys, *, parent=None, about=False):
        # 快捷键按整组保存。所有入口复用同一份编辑状态，避免旧窗口覆盖新值。
        existing = next((w for w in QApplication.topLevelWidgets() if isinstance(w, cls) and w.isVisible()), None)
        dialog = existing or cls(parent, apply_hotkeys)
        if about:
            dialog._root.navigate(6)
        if existing:
            dialog._follow_caller(parent)
            if dialog.isMinimized():
                dialog.setWindowState(dialog.windowState() & ~Qt.WindowMinimized)
        else:
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            if parent is None:
                cls._standalone = dialog
                dialog.finished.connect(cls._release_window)
            else:
                # macOS 的 QDialog.open() 会改成 Sheet，连同置顶和自绘标题栏标志一起替换。
                dialog.setWindowModality(Qt.WindowModal)
            dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    @classmethod
    def _release_window(cls):
        cls._standalone = None

    def _follow_caller(self, caller):
        # 借用托盘窗口时不换所有者、不重开窗口；截图结束后还原原窗口层级。
        if self._caller_connection is not None:
            self.disconnect(self._caller_connection)
            self._caller_connection = None
        self.inherit_topmost(caller)
        if caller is not self.parentWidget() and self.windowFlags() & Qt.WindowStaysOnTopHint:
            self._caller_connection = caller.destroyed.connect(self._reset_topmost)

    @Slot()
    def _reset_topmost(self):
        self._follow_caller(None)

    def __init__(self, parent=None, apply_hotkeys=None):
        """apply_hotkeys(texts) 在录入时注册新热键，失败返回原因；不传时禁止修改托盘管理的设置。"""
        super().__init__(parent)
        standard_window(self)
        self._caller_connection = None
        self._follow_caller(parent)
        self.finished.connect(self._reset_topmost)
        self._apply_hotkeys = apply_hotkeys
        self.setWindowTitle("设置")
        center = parent.mapToGlobal(parent.rect().center()) if parent else QCursor.pos()
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        margin = T.GEMINI_METRICS["margin"]
        width, height = min(920, area.width() - 2 * margin), min(660, area.height() - 2 * margin)
        self.setMinimumSize(min(640, width), min(440, height))
        self.resize(width, height)
        self.move(area.center() - self.rect().center())
        self._modal_pending = None
        self._focus_connection = None
        self._s = get_settings()
        windows = sys.platform == "win32"
        self._view = GeminiView("settings/Settings.qml", self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._view)
        self._fade.setDuration(self._view.rootContext().contextProperty("g")["duration"])
        self._root = self._view.rootObject()
        self._root.setProperty("windows", windows)
        self._root.setProperty("tray", apply_hotkeys is not None)
        self._root.setProperty("version", _VERSION)
        self._root.setProperty("scrollExtent", T.SCROLL_EXTENT)
        self._root.setProperty("scrollMin", T.SCROLL_MIN)
        self._root.dismiss.connect(self.reject)
        self._root.pageChanged.connect(self._interrupt_modal)
        self._root.queryChanged.connect(self._interrupt_modal)

        self._theme = self._combo("theme", "theme", "system")
        self._autostart = self._item("autostart")
        self._autostart.setChecked(bool(_read_autostart()) if windows else False)
        self._shot_dir = self._item("directory")
        self._shot_dir.setProperty("text", self._s.value("screenshot_dir", ""))
        self._shot_dir.editingFinished.connect(self._save_directory)
        self._item("browse").clicked.connect(partial(self._defer_modal, self._browse_dir))
        self._img_fmt = self._combo("format", "image_format", "png")
        self._snap_only = self._toggle("snapOnly", "snap_only_window", False)
        self._guides = self._toggle("guides", "capture_guides", False)
        self._same_color = self._toggle("sameColor", "same_tool_color", True)
        self._confirm_exit = self._toggle("confirmExit", "capture/confirm_exit", False)
        self._ocr_copy = self._toggle("ocrCopy", "ocr/direct_copy", False)
        self._ocr_pin = self._toggle("ocrPin", "ocr/auto_pin", True)

        self._hotkeys = {name: self._item(name) for name in HOTKEY_DEFAULTS}
        self._bindings = stored_hotkeys(self._s)
        self._display_hotkeys()
        if apply_hotkeys is not None:
            for name, edit in self._hotkeys.items():
                edit.recorded.connect(self._record)
                edit.sequenceChanged.connect(partial(self._change_hotkey, name))
            self._item("reset").clicked.connect(self._reset_hotkeys)

        self._warmup = self._item("warmup")
        self._warmup.setChecked(translation_warmup_enabled(self._s))
        self._selection_auto = self._item("selectionAuto")
        self._selection_clipboard = self._item("selectionClipboard")
        auto, clipboard = self.selection_options(self._s)
        self._selection_auto.setChecked(auto)
        self._selection_clipboard.setChecked(clipboard)
        if apply_hotkeys is not None:
            self._bind_toggle(self._warmup, "translation/warmup")
            if windows:
                self._bind_toggle(self._autostart, "autostart")
                self._bind_toggle(self._selection_auto, "selection/auto")
                self._bind_toggle(self._selection_clipboard, "selection/clipboard")
        self._glossary_enabled = self._item("glossaryEnabled")
        self._glossary_enabled.setChecked(translation_glossary_enabled(self._s))
        glossary_saved = [self._glossary_enabled.isChecked()]

        def glossary_changed():
            value = self._glossary_enabled.isChecked()
            if value == glossary_saved[0]:
                return
            if self._save({"translation/glossary_enabled": value}):
                glossary_saved[0] = value
                self._refresh_glossary()
            else:
                self._glossary_enabled.setChecked(glossary_saved[0])

        self._glossary_enabled.checkedChanged.connect(glossary_changed)
        self._root.glossaryImportRequested.connect(lambda: self._defer_modal(self._choose_glossary))
        self._root.glossaryOpenRequested.connect(lambda: self._defer_modal(self._open_glossary))
        self._root.glossaryReloadRequested.connect(self._refresh_glossary)
        self._root.glossaryFileToggled.connect(self._toggle_glossary_file)
        self._root.glossaryFileDeleteRequested.connect(lambda name: self._defer_modal(partial(self._delete_glossary, name)))
        self._glossary_builtin = self._item("glossaryBuiltinFinance")
        self._glossary_builtin.setChecked(translation_glossary_builtin_finance_enabled(self._s))
        self._glossary_builtin.checkedChanged.connect(self._toggle_glossary_builtin)
        self._refresh_glossary()
        self._download = self._item("download")
        self._import_zip = self._item("importZip")
        self._discard = self._item("discard")
        self._release = self._item("release")
        self._uninstall = self._item("uninstall")
        self._package_result = self._item("packageResult")
        self._download.clicked.connect(self._toggle_download)
        self._import_zip.clicked.connect(partial(self._defer_modal, self._choose_package))
        self._discard.clicked.connect(lambda: self._package_action("discard"))
        self._release.clicked.connect(lambda: self._package_action("release"))
        self._uninstall.clicked.connect(partial(self._defer_modal, self._confirm_uninstall))
        self._session = TranslationTask.session()
        self._session.packageChanged.connect(self._refresh_package)
        self._refresh_package()

        recipient = _feedback_recipient(self._s)
        self._root.setProperty("feedback", bool(recipient))
        project = "https://github.com/Clayprocess/GridStruct-v2"
        for name, url in (
            ("help", "https://downloads.clayclay.cc/stable/guide.html"),
            ("maintainer", "https://clayclay.cc/"),
            ("project", project),
            ("license", project + "/blob/master/LICENSE"),
            ("notices", project + "/blob/master/THIRD_PARTY_NOTICES.md"),
        ):
            link = self._item(name)
            link.clicked.connect(partial(self._defer_modal, partial(self._open_link, link.property("text"), url)))
        self._item("dataFolder").clicked.connect(partial(self._defer_modal, self._open_data))
        if recipient:
            self._item("teams").clicked.connect(partial(self._defer_modal, partial(self._open_feedback, recipient)))
        self._item("copy").clicked.connect(self._copy_template)
        self._item("copyVersion").clicked.connect(self._copy_version)
        self._root.setProperty("defaultSource", update.manifest_url())
        self._job = self._plan = self._stage = None
        self._update_timer = QTimer(self, interval=50)
        self._update_timer.timeout.connect(self._poll_update)
        self._source = self._item("updateSource")
        self._source.setProperty("text", self._s.value("update/url", update.manifest_url(), type=str))
        self._source.editingFinished.connect(self._save_source)
        self._source.textChanged.connect(self._interrupt_modal)
        self._source.textChanged.connect(self._reset_update)
        self._item("update").clicked.connect(self._update_action)
        QApplication.instance().aboutToQuit.connect(self._reset_update)
        self._root.navigate(0)
        self._chrome = FramelessChrome(self, rounded=True)
        for button in self._chrome.findChildren(AppButton):
            button.setFocusPolicy(Qt.NoFocus)
        if self.testAttribute(Qt.WA_TranslucentBackground):
            # 自绘阴影只允许圆角外侧透出底板。
            self._root.setProperty("rounded", True)
            self._view.setClearColor(Qt.transparent)
            self._view.setAttribute(Qt.WA_TranslucentBackground)
        else:
            # 原生圆角不能依赖透明的 Quick 帧与下层 QWidget 合成。
            self._fade.setDuration(0)
            # 默认 QDialog 用卡片色，分数缩放下 Quick 与底板未覆盖的边缘会露白。
            self.setObjectName("SettingsWindow")
            subscribe_theme(self._clear_canvas)

    @Slot(str)
    def _clear_canvas(self, mode):
        self._view.setClearColor(QColor(T.GEMINI[mode]["canvas"]))

    def showEvent(self, event):
        super().showEvent(event)
        if self._focus_connection is None:
            focus = self._view.quickWindow().activeFocusItemChanged
            self._focus_connection = focus.connect(self._scroll_to_focus)

    def hideEvent(self, event):
        # 最小化后直接关闭会收到两次隐藏事件，只断开实际持有的连接。
        if self._focus_connection is not None:
            self.disconnect(self._focus_connection)
            self._focus_connection = None
        self._interrupt_modal()
        # 最小化也会收到隐藏事件，但 Qt 仍把窗口视为可见；从最小化直接关闭时才清理。
        if not self.isVisible():
            self._reset_update()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.WindowStateChange:
            self._root.setProperty("rounded", not self.contentsMargins().isNull())
            if self.isMinimized():
                self._interrupt_modal()
        super().changeEvent(event)

    @Slot()
    def _interrupt_modal(self):
        self._modal_pending = None
        for child in self.findChildren(QDialog, options=Qt.FindDirectChildrenOnly):
            if child.isVisible():
                child.reject()

    def _defer_modal(self, action):
        # 嵌套事件循环可能销毁整棵 QML 树。先让 click() 退栈，窗口销毁时由 Qt 取消排程。
        if self._modal_pending is not None:
            return
        page = self._root.property("page")
        request = object()

        def run():
            # 切页后马上返回或最小化后马上恢复，也不能执行上一次点击。
            if self._modal_pending is not request:
                return
            try:
                if self.isVisible() and not self.isMinimized() and self._root.property("page") == page:
                    action()
            finally:
                if self._modal_pending is request:
                    self._modal_pending = None

        self._modal_pending = request
        QTimer.singleShot(0, self, run)

    def _item(self, name):
        return self._root.findChild(QQuickItem, name)

    @staticmethod
    def selection_options(settings):
        # INI 的非空字符串可能被 Qt 转为真，涉及自动取词的开关只接受明确的 true。
        return tuple(str(settings.value(key, False)).lower() == "true"
                     for key in ("selection/auto", "selection/clipboard"))

    def _toggle(self, name, key, default):
        item = self._item(name)
        item.setChecked(self._s.value(key, default, type=bool))
        self._bind_toggle(item, key)
        return item

    @Slot()
    def _scroll_to_focus(self):
        focus = self._view.quickWindow().activeFocusItem()
        if focus and self._item("scroll").isAncestorOf(focus):
            self._root.ensureVisible(focus)

    def _bind_toggle(self, item, key):
        saved = item.isChecked()

        def changed():
            nonlocal saved
            value = item.isChecked()
            if value == saved:
                return
            if self._save({key: value}):
                saved = value
            else:
                item.setChecked(saved)

        item.checkedChanged.connect(changed)

    def _combo(self, name, key, default):
        item = self._item(name)
        item.setCurrentIndex(item.findData(self._s.value(key, default)))
        saved = item.currentData()

        def changed():
            nonlocal saved
            value = item.currentData()
            if value == saved:
                return
            if not self._save({key: value}):
                item.setCurrentIndex(item.findData(saved))
                return
            saved = value
            if key == "theme":
                apply_theme(QApplication.instance(), value)

        item.currentIndexChanged.connect(changed)
        return item

    def done(self, result):
        # 点标题栏关闭时，QQuickWidget 可能直到隐藏后才失焦。
        if self._source.hasActiveFocus() and not self._save_source():
            show_toast("更新源地址未保存，仍使用原设置")
        elif self._shot_dir.hasActiveFocus() and not self._save_directory():
            show_toast("新目录未保存，仍使用原目录")
        super().done(result)

    def _save_directory(self):
        value = self._shot_dir.property("text")
        before = self._s.value("screenshot_dir", "")
        if value != before and not self._save({"screenshot_dir": value}):
            self._shot_dir.setProperty("text", before)
            return False
        return True

    def _browse_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "选择保存目录")
        if directory:
            self._shot_dir.setProperty("text", directory)
            self._save_directory()

    def show_translation(self):
        self._root.navigate(5)
        self._download.forceActiveFocus()

    def _refresh_glossary(self):
        from translation import load_glossary

        glossary = load_glossary(settings=self._s)
        self._glossary = glossary
        self._root.setProperty("glossaryEnabled", glossary.enabled)
        self._glossary_enabled.setChecked(glossary.enabled)
        self._root.setProperty("glossaryBuiltinFinanceEnabled", glossary.builtin_finance and glossary.enabled)
        self._glossary_builtin.setChecked(glossary.builtin_finance)
        self._root.setProperty("glossaryBuiltinFinanceEntries", glossary.builtin_entries or 543)
        self._root.setProperty("glossaryTotal", glossary.total_entries)
        self._root.setProperty("glossaryEnabledFiles", sum(item.enabled for item in glossary.files))
        self._root.setProperty("glossaryFiles", [
            {"name": item.name, "entries": item.entries, "enabled": item.enabled, "error": item.error}
            for item in glossary.files
        ])

    def _choose_glossary(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入表格术语表", "", "术语表 (*.tsv *.csv *.txt)")
        if not path:
            return
        source = Path(path)
        from translation import load_glossary

        glossary = load_glossary(settings=self._s)
        target = glossary.directory / source.name
        previous = target.read_bytes() if target.exists() else None
        try:
            glossary.import_glossary_file(source)
        except (OSError, ValueError) as error:
            show_message(self, "无法导入词表", str(error), blocking=False)
            return
        disabled = [name for name in translation_glossary_disabled_files(self._s) if name != target.name]
        if not self._save({"translation/glossary_enabled": True,
                           "translation/glossary_disabled_files": disabled}):
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(previous)
        self._refresh_glossary()

    def _open_glossary(self):
        from translation import open_glossary_dir

        directory = open_glossary_dir(settings=self._s)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            show_message(self, "无法打开词表目录", "请检查 user-data 目录和访问权限。", blocking=False)

    def _toggle_glossary_file(self, name, enabled):
        disabled = set(translation_glossary_disabled_files(self._s))
        if enabled:
            disabled.discard(name)
        else:
            disabled.add(name)
        self._save({"translation/glossary_disabled_files": sorted(disabled)})
        self._refresh_glossary()

    def _toggle_glossary_builtin(self, enabled=None):
        enabled = self._glossary_builtin.isChecked() if enabled is None else bool(enabled)
        values = {"translation/glossary_builtin_finance": enabled}
        if enabled and not self._glossary_enabled.isChecked():
            values["translation/glossary_enabled"] = True
        if self._save(values):
            if enabled:
                self._glossary_enabled.setChecked(True)
        self._refresh_glossary()

    def _delete_glossary(self, name):
        from translation import load_glossary

        glossary = load_glossary(settings=self._s)
        target = glossary.directory / Path(name).name
        previous = target.read_bytes() if target.exists() else None
        glossary.delete_glossary_file(name)
        disabled = [item for item in translation_glossary_disabled_files(self._s) if item != name]
        if not self._save({"translation/glossary_disabled_files": disabled}):
            if previous is not None:
                target.write_bytes(previous)
        self._refresh_glossary()

    def _toggle_download(self):
        if self._session.package_success is None:
            self._session.active.cancel.set()
            self._refresh_package()
        else:
            self._package_action("download")

    def _choose_package(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入离线翻译包", "", "离线翻译包 (*.zip)")
        if path:
            self._package_action("import", path)

    def _confirm_uninstall(self):
        if ask_confirmation(self, "卸载离线翻译包",
                            "将停止正在进行的翻译并删除本机离线翻译包，您保存的本地 ZIP 文件不受影响。",
                            confirm_text="卸载翻译包", destructive=True):
            self._package_action("uninstall")

    def _package_action(self, action, path=None):
        if action == "download" and not self._save_source():
            self._root.navigate(6)
            self._source.forceActiveFocus()
            return
        _PackageTask(action, path, self._source.property("text").strip()).start()

    @Slot()
    def _refresh_package(self):
        message = self._session.package_message
        success = self._session.package_success
        busy = success is None
        downloading = busy and self._session.package_action == "download"
        resumable = clearable = False
        if not busy:
            from translation import download_state
            resumable, clearable = download_state()
        installed, error = translation_installed()
        progress = re.search(r"(\d+)%", message) if downloading else None
        self._root.setProperty("packageInfo", {
            "status": "已安装" if installed else "未安装",
            "message": error or message,
            "error": success is False or bool(error),
            "busy": busy,
            "downloading": downloading,
            "percent": int(progress[1]) if progress else -1,
            "clearable": clearable,
            "download": "取消下载" if downloading else "继续下载" if resumable else "下载翻译包",
            "canDownload": not busy or downloading and not self._session.active.cancel.is_set(),
            "canUninstall": installed and not busy,
        })

    @Slot(int, int)
    def _record(self, key, modifiers):
        self.sender().setKeySequence(hotkey_text(key, modifiers))

    def _display_hotkeys(self):
        unavailable = getattr(self._apply_hotkeys, "unavailable", {})
        for name, edit in self._hotkeys.items():
            edit.setKeySequence(self._bindings[name])
            edit.setProperty("unavailable", self._bindings[name] if unavailable.get(name) == self._bindings[name] else "")

    def recording_hotkey(self):
        return not self.isMinimized() and any(edit.hasActiveFocus() for edit in self._hotkeys.values())

    def _hotkey_texts(self):
        return {name: edit.property("sequence") for name, edit in self._hotkeys.items()}

    def _change_hotkey(self, name):
        if self._hotkeys[name].property("sequence") != self._bindings[name]:
            self._save_hotkeys(name, self._hotkey_texts())

    def _reset_hotkeys(self):
        # 整组一次注册，允许把已被另一项占用的默认键直接转交。
        self._save_hotkeys("reset", HOTKEY_DEFAULTS)

    def _save_hotkeys(self, name, texts):
        problem = self._hotkey_problem(texts)
        if not problem:
            snapshot = getattr(self._apply_hotkeys, "snapshot", None)
            restore = snapshot() if snapshot else partial(self._apply_hotkeys, self._bindings)
            problem = self._apply_hotkeys(texts)
            if not problem and self._save({f"hotkey/{k}": v for k, v in texts.items()}, restore):
                self._bindings = texts
        self._display_hotkeys()
        self._root.setProperty("hotkeyField", name)
        self._root.setProperty("hotkeyError", problem or "")

    @staticmethod
    def _hotkey_problem(texts):
        used = set()
        for name, text in texts.items():
            if not text and name != "screenshot":
                continue
            try:
                combination = parse_hotkey(text)
            except ValueError as error:
                return str(error)
            if combination in used:
                return "不同功能不能使用相同的快捷键"
            used.add(combination)
        return ""

    @Slot()
    def _reset_update(self):
        self._update_timer.stop()
        if self._job:
            self._job.cancel()
            self._job = None
        if self._stage:
            _UPDATE_POOL.submit(_discard_stage, self._stage)
            self._stage = None
        self._plan = None
        self._root.setProperty("updateInfo", {})

    def _valid_source(self, url):
        try:
            update.origin(url)
        except ValueError:
            self._root.setProperty("sourceError", INVALID_ADDRESS)
            return False
        self._root.setProperty("sourceError", "")
        return True

    def _save_source(self):
        source = self._source.property("text").strip()
        if source and not self._valid_source(source):
            return False
        before = self._s.value("update/url", update.manifest_url(), type=str)
        return source == before or self._save({"update/url": source})

    @Slot()
    def _update_action(self):
        if self._job:
            self._reset_update()
            return
        if self._stage:
            self._defer_modal(self._restart_update)
            return
        if not self._save_source():
            self._source.forceActiveFocus()
            return
        url = self._plan.url if self._plan else self._source.property("text").strip() or update.manifest_url(cleared=True)
        if not url:
            message = "请在「更新源地址」中填写维护人提供的链接，再检查更新。"
            self._root.setProperty("updateInfo", {"message": "尚未填写更新源地址"})
            self._source.forceActiveFocus()
            self._defer_modal(partial(show_message, self, "检查更新", message, blocking=False))
            return
        if not self._valid_source(url):
            self._source.forceActiveFocus()
            return
        self._item("update").forceActiveFocus(Qt.MouseFocusReason)
        self._job = _UpdateJob(data_directory(create=False).parent, url, self._plan)
        self._update_timer.start()
        self._poll_update()

    @Slot()
    def _poll_update(self):
        job = self._job
        if not job.future.done():
            phase, count = job.status
            info = {"message": "正在检查更新…", "action": "取消"}
            if self._plan:
                info["message"] = "正在校验完整性…" if phase == "verifying" else "正在下载更新…"
                info["progress"] = count / max(1, self._plan.size)
            self._root.setProperty("updateInfo", info)
            return
        self._update_timer.stop()
        self._job = self._plan = None
        result = job.future.result()
        if isinstance(result, update.UpdatePlan):
            self._plan = result
            info = {"message": _plan_summary(result), "action": "下载并更新",
                    "size": f"下载大小 {result.size:,} 字节"}
        elif isinstance(result, update.StagedUpdate):
            self._stage = result
            info = {"message": "更新已就绪，重启后生效", "action": "立即重启更新"}
        else:
            info = {"message": result or "当前已是最新版本"}
        if job.fallback:
            info["message"] = "已切换到 GitHub。" + info["message"]
        self._root.setProperty("updateInfo", info)

    def _restart_update(self):
        from annotate import confirm_discard_all
        from table import TableDialog

        stage = self._stage
        if not confirm_discard_all() or self._stage is not stage:
            return
        # 托盘打开的设置没有工作台父窗，且最小化的工作台也可能保留未导出的校对。
        if any(isinstance(w, TableDialog) and w.isVisible() for w in QApplication.topLevelWidgets()):
            prompt = MessageDialog(self, "重启会关闭识别工作台",
                                   "请先复制或导出校对结果。继续重启会关闭所有识别工作台，未保存的校对将丢失。",
                                   confirm_text="继续重启", cancel_text="返回", destructive=True)
            prompt.setAttribute(Qt.WA_DeleteOnClose)
            prompt.setModal(True)
            prompt.accepted.connect(self._handoff_update)
            prompt.show()
            # 齿轮入口会继承工作台的按钮最小高度，等 Qt 应用样式后再恢复确认框的胶囊高度。
            for button in prompt.findChildren(QPushButton):
                button.setFixedHeight(T.WORKBENCH_PILL_HEIGHT)
            return
        self._handoff_update()

    @Slot()
    def _handoff_update(self):
        from pin import save_pins

        stage = self._stage
        # 独立的识别文档进程没有托盘贴图，不能用空会话覆盖它们。
        if self._apply_hotkeys is not None and not save_pins():
            self._root.setProperty("updateInfo", {
                "message": "贴图未能保存，请先保存贴图再重试。", "action": "立即重启更新",
            })
            return
        try:
            if getattr(sys, "frozen", False):
                helper = update.checked_path(stage.root, update.UPDATER)
                update.handoff(stage, helper=helper)
            else:
                update.handoff(stage)
        except (OSError, ValueError):
            logging.exception("无法启动独立更新程序")
            self._root.setProperty("updateInfo", {
                "message": "无法启动更新程序，请向维护人获取含更新工具的完整便携版后重试。",
                "action": "立即重启更新",
            })
            return
        self._stage = None
        QApplication.exit(0)

    def _copy_template(self):
        QApplication.clipboard().setText(feedback_template(_VERSION))
        show_toast("已复制反馈模板")

    def _copy_version(self):
        QApplication.clipboard().setText(_VERSION)
        show_toast("已复制版本号")

    def _open_link(self, title, url):
        if not QDesktopServices.openUrl(QUrl(url)):
            show_message(self, f"无法打开{title}", "请检查默认浏览器设置。")

    def _open_data(self):
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_directory()))):
                return
        except OSError as error:
            logging.warning("无法访问数据目录：%s", error)
        show_message(self, "无法打开数据目录", "请检查 user-data 目录和访问权限。")

    def _open_feedback(self, recipient, message=None):
        if message is None:
            message = feedback_template(_VERSION)
        url = _teams_url(recipient, message)
        # 双层编码后，长收件人地址仍可能挤占模板空间，优先保留环境和全部填写项。
        if len(url.toEncoded()) >= 2048:
            compact = re.sub(r"问题类型：.*", "问题类型：", message)
            url = _teams_url(recipient, compact)
        if len(url.toEncoded()) >= 2048 or not QDesktopServices.openUrl(url):
            self._copy_template()
            show_message(self, "无法打开 Teams", "已复制反馈模板，请检查默认浏览器设置或另行反馈。")
            return
        # 新版 Teams 桌面端不支持链接里的 message 预填，自动复制正文供聊天框粘贴。
        QApplication.clipboard().setText(message)
        show_toast("已复制消息，Teams 未预填时按 Ctrl+V 粘贴")

    # ---------- 保存 ----------

    def _save(self, values, restore_hotkeys=None):
        """只写本次修改，避免无关开关重注册热键或覆盖其他窗口刚保存的值。"""
        if "autostart" in values:
            original = _read_autostart()
            try:
                _write_autostart(values["autostart"])
            except OSError:
                logging.exception("无法更改开机自启设置")
                show_message(self, "无法保存设置", "无法更改开机自启设置，请检查系统权限后重试。", blocking=False)
                return False
        before = {key: self._s.value(key) for key in values if self._s.contains(key)}
        for key, value in values.items():
            self._s.setValue(key, value)
        self._s.sync()
        apply_selection = getattr(QApplication.instance(), "apply_selection", None)
        problem = None
        if self._s.status() != QSettings.NoError:
            problem = "配置目录不可写，请将应用解压到有写入权限的目录。"
        elif values.keys() & {"selection/auto", "selection/clipboard"} and apply_selection:
            problem = apply_selection(*self.selection_options(self._s))
        if problem:
            # 写入或监听失败都要回滚。监听失败时配置已写盘，恢复后还要再同步。
            for key in values:
                if key in before:
                    self._s.setValue(key, before[key])
                else:
                    self._s.remove(key)
            if self._s.status() == QSettings.NoError:
                self._s.sync()
                if self._s.status() != QSettings.NoError:
                    problem += "\n未能恢复配置文件，请检查目录写入权限。"
            # 更新源变化会关闭旧确认框，先回填再显示本次错误。
            if "update/url" in values:
                self._source.setProperty("text", before.get("update/url", update.manifest_url()))
            message = problem
            if restore_hotkeys:
                error = restore_hotkeys()
                if error:
                    message += f"\n原快捷键恢复失败：{error}，请重新设置快捷键。"
            if "autostart" in values:
                try:
                    _restore_autostart(original)
                except OSError:
                    logging.exception("未能恢复开机自启设置")
                    message += "\n未能恢复原来的开机自启设置，请重新设置。"
            if values.keys() & {"update/url", "screenshot_dir"}:
                # editingFinished 仍在回车或切页事件中，立即弹窗会被同一事件确认或关闭。
                QTimer.singleShot(0, self, partial(self._show_text_error, message))
            else:
                show_message(self, "无法保存设置", message, blocking=False)
            return False
        return True

    def _show_text_error(self, message):
        # 直接关窗由 done 给出轻提示，不能再弹出子窗口。
        if self.isVisible() and not self.isMinimized():
            show_message(self, "无法保存设置", message, blocking=False)
