# pin 模块公开接口；会话仅记录未关闭贴图，关闭的贴图连同图片一并清理，不做历史记录。

import json
import logging
import math
import re
import shutil

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPixmap
from PySide6.QtCore import QDateTime, QTimer, QSaveFile, QIODevice

from settings import data_directory
from ui import ask_confirmation, show_message, show_toast
from .window import PinWindow, PinTextWindow, _ConfirmDialog

__all__ = [
    "PinWindow", "PinTextWindow", "show_pin", "show_text_pin",
    "show_pin_from_clipboard", "disable_click_through", "restore_pins",
    "save_pins", "shutdown_pins", "toggle_pins", "pins_hidden",
]

_open_pins: list[PinWindow | PinTextWindow] = []
_hidden_pins = set()
_save_timer = None
_restoring = False
_shutting_down = False
_restore_failed = False
_save_error = None
# 已确认落盘的 (目录, pin_id) 跳过重复 stat；备份引用按文件元信息缓存避免拖动重读。
_persisted_images: set = set()
_backup_cache: dict = {}
_prune_needed = False
_last_prune_dir = None
_last_saved_ids: set[str] = set()


def _schedule_save():
    global _save_timer
    if _restoring or _shutting_down or _restore_failed:
        return
    if _save_timer is None:
        _save_timer = QTimer(QApplication.instance())
        _save_timer.setSingleShot(True)
        # 拖动和输入会连续发出状态变化，合并落盘避免每个像素都写 JSON。
        _save_timer.setInterval(250)
        _save_timer.timeout.connect(save_pins)
    _save_timer.start()


def _closed(window):
    global _prune_needed
    _hidden_pins.discard(window)
    if not _shutting_down:
        _open_pins.remove(window)
        _prune_needed = True
        _schedule_save()


def _auto_recognize(window):
    from settings import get_settings
    if get_settings().value("ocr/auto_pin", True, type=bool):
        # 等贴图先画出来再排队识别，冷加载模型时贴图不卡在半透明状态。
        QTimer.singleShot(0, window, window.recognize_in_background)


def _register(window, pos=None):
    if pos is not None:
        window.move_content_to(pos)
    _open_pins.append(window)
    window.stateChanged.connect(_schedule_save)
    window.closed.connect(_closed)
    if window.kind == "image":
        window.annotateRequested.connect(_annotate)
    window.show()
    _schedule_save()
    return window


def _annotate(window):
    """同 PixPin 在贴图上标注：确认后用结果替换这张贴图（并复制，与截图标注一致），取消则原样恢复。"""
    from annotate import AnnotationWindow
    mode = QApplication.instance().property("theme_mode") or "light"
    # 标注窗口按原图 100% 打开，放在贴图内容的位置上。
    annotation = AnnotationWindow(window.image(), window.content_position(), mode, longshot=False)
    annotation.finished.connect(lambda pixmap: _replace_pin(window, pixmap))
    annotation.cancelled.connect(window.show)
    # 标注窗口没有父对象，必须有人持有 Python 引用，否则会被回收。
    window.annotation = annotation
    window.hide()
    annotation.show()
    annotation.raise_()
    annotation.activateWindow()


def _replace_pin(window, pixmap):
    QApplication.clipboard().setPixmap(pixmap)
    replacement = PinWindow(pixmap)
    # 换新 id 存新图，位置、缩放、透明度、置顶和锁定沿用原贴图。
    replacement.restore_state({**window.state(), "id": replacement.pin_id, "rotation": 0})
    _register(replacement)
    _auto_recognize(replacement)
    window._allow_close = True
    window.close()
    show_toast("标注已应用到贴图，并已复制", anchor=replacement)


def show_pin(pixmap, pos=None, document=None):
    """创建图片贴图；同图 OCR 文档随贴图共享，保持人工校正。"""
    if pixmap.isNull():
        show_message(None, "贴图", "当前图片为空，无法创建贴图。")
        return None
    window = _register(PinWindow(pixmap, document=document), pos)
    if document is None:
        _auto_recognize(window)
    return window


def show_text_pin(text: str, pos=None):
    """创建可滑选、双击编辑的文字贴图。"""
    if not text:
        show_message(None, "贴图", "文字内容为空，无法创建贴图。")
        return None
    if len(text) > 10000:
        dialog = _ConfirmDialog("文字贴图", f"文字较长（{len(text)} 字），确认创建文字贴图？")
        if not dialog.exec():
            return None
    return _register(PinTextWindow(text), pos)


def show_pin_from_clipboard():
    """剪贴板优先取图片，其次取纯文字。"""
    clipboard = QApplication.clipboard()
    mime = clipboard.mimeData()
    if mime is not None and mime.hasImage():
        return show_pin(clipboard.pixmap())
    if mime is not None and mime.hasText() and clipboard.text():
        return show_text_pin(clipboard.text())
    show_message(None, "贴图", "剪贴板中没有可贴出的图片或文字。")
    return None


def pins_hidden():
    return bool(_hidden_pins)


def toggle_pins():
    """保留原窗口和各自属性。隐藏期间新贴的图可立即用，下次只恢复之前隐藏的那批。"""
    if _hidden_pins:
        for window in _open_pins:
            if window in _hidden_pins:
                window.show()
        _hidden_pins.clear()
    else:
        hide_pins()


def hide_pins():
    # 托盘隐藏后仍可新贴图，此时右键隐藏要把新贴图加入同一批。
    for window in _open_pins:
        if window.isVisible() and not window._closing:
            _hidden_pins.add(window)
            window.hide()


def disable_click_through():
    """托盘入口：退出全部贴图的鼠标穿透并恢复各自原不透明度。"""
    for window in _open_pins:
        if window._click_through:
            window.set_click_through(False)


def save_pins() -> bool:
    """原子保存当前会话，成功后清理已关闭贴图的图片；失败会保留上次 JSON 和图片并提示。"""
    global _save_error, _prune_needed, _last_prune_dir, _last_saved_ids
    if _shutting_down:
        return True
    if _restore_failed:
        return False
    if _save_timer is not None:
        _save_timer.stop()
    try:
        directory = data_directory() / "pins"
        directory.mkdir(parents=True, exist_ok=True)
        states = []
        for window in _open_pins:
            state = window.state()
            if window.kind == "image":
                key = (directory, window.pin_id)
                if key not in _persisted_images:
                    image_path = directory / f"{window.pin_id}.png"
                    if not image_path.exists():
                        image_file = QSaveFile(str(image_path))
                        if not image_file.open(QIODevice.WriteOnly):
                            raise OSError(image_file.errorString())
                        if not window._base.save(image_file, "PNG"):
                            image_file.cancelWriting()
                            raise OSError(f"无法自动保存图片：{image_path}")
                        if not image_file.commit():
                            raise OSError(image_file.errorString())
                    _persisted_images.add(key)
            states.append(state)
        data = json.dumps({"version": 1, "pins": states}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        session = QSaveFile(str(directory / "session.json"))
        if not session.open(QIODevice.WriteOnly):
            raise OSError(session.errorString())
        if session.write(data) != len(data):
            session.cancelWriting()
            raise OSError(session.errorString())
        if not session.commit():
            raise OSError(session.errorString())
        current_ids = {state["id"] for state in states}
        # 仅在首次扫描目录、有关闭或换 ID 替换时触发清理，避免拖拽期间反复遍历备份与目录。
        if _prune_needed or directory != _last_prune_dir or (_last_saved_ids - current_ids):
            _prune_images(directory, set(current_ids))
            _prune_needed = False
            _last_prune_dir = directory
        _last_saved_ids = current_ids
    except OSError as error:
        message = str(error)
        if message != _save_error:
            _save_error = message
            logging.exception("贴图自动保存失败")
            show_message(None, "贴图自动保存失败", "请检查程序文件夹的写入权限和磁盘剩余空间。")
        return False
    _save_error = None
    return True


def _backup_ids(directory, backup):
    try:
        stat = backup.stat()
    except OSError:
        return None
    cache_key = (directory, backup.name, stat.st_mtime_ns, stat.st_size)
    if cache_key in _backup_cache:
        return _backup_cache[cache_key]
    ids = None
    try:
        data = json.loads(backup.read_text(encoding="utf-8"))
        # 坏会话也会被原样备份；无法完整读出引用时，原图必须留下供恢复。
        if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("pins"), list):
            found = set()
            for state in data["pins"]:
                _validate_state(state)
                found.add(state["id"])
            ids = frozenset(found)
    except (OSError, ValueError, TypeError, KeyError):
        ids = None
    if len(_backup_cache) > 128:
        _backup_cache.clear()
    _backup_cache[cache_key] = ids
    return ids


def _prune_images(directory, keep):
    """删除已关闭贴图留下的图片。会话备份引用的图片保留，备份读不了时一张都不删。"""
    for backup in directory.glob("session-backup-*.json"):
        ids = _backup_ids(directory, backup)
        if ids is None:
            return
        keep.update(ids)
    for image in directory.glob("*.png"):
        if re.fullmatch(r"[0-9a-f]{32}", image.stem) and image.stem not in keep:
            try:
                image.unlink()
            except OSError:
                pass  # 文件被占用等情况下次保存再删，不打断贴图使用。
            else:
                _persisted_images.discard((directory, image.stem))


def _validate_state(state):
    if not isinstance(state, dict):
        raise ValueError("贴图记录应为 JSON 对象")
    if not isinstance(state["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", state["id"]):
        raise ValueError("贴图 ID 无效")
    if state["kind"] not in ("image", "text"):
        raise ValueError("不支持的贴图类型")
    for key in ("x", "y"):
        if type(state[key]) is not int or not -(2**31) <= state[key] < 2**31:
            raise ValueError(f"贴图 {key} 坐标无效")
    if "px" in state:
        point = state["px"]
        if (not isinstance(point, list) or len(point) != 2
                or any(type(v) is not int or not -(2**31) <= v < 2**31 for v in point)):
            raise ValueError("贴图物理坐标无效")
    if "monitor" in state and not isinstance(state["monitor"], str):
        raise ValueError("贴图屏幕标识无效")
    for key, low, high in (("scale", 0.2, 5.0), ("opacity", 0.1, 1.0)):
        value = state[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"贴图 {key} 超出范围")
    for key in ("topmost", "click_through"):
        if type(state[key]) is not bool:
            raise ValueError(f"贴图 {key} 状态无效")
    # locked 是后加字段，旧会话里没有。
    if type(state.get("locked", False)) is not bool:
        raise ValueError("贴图 locked 状态无效")
    if state["kind"] == "text":
        if not isinstance(state["text"], str):
            raise ValueError("贴图文字无效")
    else:
        rotation = state.get("rotation", 0)
        if type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise ValueError("贴图旋转角度无效")
        value = state["dpr"]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 8:
            raise ValueError("贴图像素比例无效")


def _read_session(directory, path):
    """逐条检查会话，返回 (可恢复记录, 问题列表)；整个文件读不了时没有可恢复记录。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [], [f"会话文件无法读取：{error}"]
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("pins"), list):
        return [], ["不支持的贴图会话格式"]
    prepared, problems, identifiers = [], [], set()
    for index, state in enumerate(data["pins"], 1):
        try:
            _validate_state(state)
            if state["id"] in identifiers:
                raise ValueError("贴图 ID 重复")
            pixmap = None
            if state["kind"] == "image":
                pixmap = QPixmap(str(directory / f"{state['id']}.png"))
                if pixmap.isNull():
                    raise ValueError(f"图片缺失或无法读取：{state['id']}.png")
                pixmap.setDevicePixelRatio(state["dpr"])
        except KeyError as error:
            problems.append(f"第 {index} 条记录缺少字段 {error.args[0]}")
            continue
        except (ValueError, TypeError) as error:
            problems.append(f"第 {index} 条记录：{error}")
            continue
        identifiers.add(state["id"])
        prepared.append((state, pixmap))
    return prepared, problems


def _offer_continue(path, problems):
    """有记录没恢复时先备份原会话，再让用户决定是否以当前结果继续自动保存。"""
    logging.warning("贴图恢复异常：%s", "；".join(problems))
    details = f"贴图记录有 {len(problems)} 处未能恢复，图片或识别文字可能缺失。"
    stamp = QDateTime.currentDateTime().toString("yyyyMMdd-HHmmss")
    backup = path.with_name(f"session-backup-{stamp}.json")
    try:
        shutil.copy2(path, backup)
    except OSError:
        logging.exception("无法备份贴图记录")
        show_message(None, "部分贴图未恢复",
                     f"{details}\n\n无法备份原记录，已暂停自动保存以保护原数据。"
                     f"\n请修复或移走该文件后重启：\n{path}")
        return False
    return ask_confirmation(
        None, "部分贴图未恢复",
        f"{details}\n\n原记录已完整备份至：\n{backup}"
        "\n\n选择「保留备份并继续」，后续仅保存已恢复的贴图。"
        "\n选择「暂停自动保存」，原记录保持不变。",
        confirm_text="保留备份并继续", cancel_text="暂停自动保存")


def restore_pins() -> bool:
    """启动时恢复未关闭贴图。坏记录单独隔离，正常贴图照常恢复；全部完好时返回 True。"""
    global _restoring, _restore_failed
    try:
        directory = data_directory() / "pins"
    except OSError:
        _restore_failed = True
        logging.exception("无法访问贴图记录")
        show_message(None, "贴图恢复失败", "已暂停自动保存。请检查程序文件夹的写入权限后重启。")
        return False
    path = directory / "session.json"
    if not path.exists():
        return True
    prepared, problems = _read_session(directory, path)
    _restoring = True
    for state, pixmap in prepared:
        if state["kind"] == "image":
            _persisted_images.add((directory, state["id"]))
        document = None
        if state["kind"] == "image" and "ocr" in state:
            from ocr import OCRDocument
            try:
                document = OCRDocument.from_payload(state["ocr"], pixmap.toImage())
            except (ValueError, TypeError, KeyError) as error:
                problems.append(f"贴图 {state['id'][:8]} 的 OCR 校正无法恢复（图片已恢复）：{error}")
        window = (PinWindow(pixmap, document=document, defer_scans=True)
                  if state["kind"] == "image" else PinTextWindow(state["text"]))
        window.restore_state(state)
        _register(window)
        if state["kind"] == "image" and "ocr" in state and document is None:
            window._show_ocr_status("此贴图的识别文字未能恢复，可右键重新识别。", False)
    _restoring = False
    if problems:
        # 选择暂停时不能自动保存：否则会用缺记录、缺校正的当前状态覆盖原会话。
        _restore_failed = not _offer_continue(path, problems)
        if not _restore_failed:
            _schedule_save()
    return not problems


def shutdown_pins() -> bool:
    """退出前保存会话；成功后关闭窗口不会把会话改成空列表。"""
    global _shutting_down
    if not save_pins():
        dialog = _ConfirmDialog(
            "退出前保存失败", "未能保存当前贴图。本次未保存的更改会丢失，仍要退出应用？",
            confirm_text="放弃更改并退出", destructive=True)
        if not dialog.exec():
            return False
    _shutting_down = True
    for window in _open_pins:
        # QApplication.quit() 遇到首个被忽略的关闭事件就会中止，退出时不能等单张贴图淡出。
        window._allow_close = True
        window._close_ready = True
    return True
