"""图片导出的文件边界。"""

from pathlib import Path
from PySide6.QtCore import QDateTime, QStandardPaths
from PySide6.QtWidgets import QApplication, QFileDialog
from settings import get_settings
from ui import show_message, show_toast


def save_image(pixmap, parent=None, *, png_only=False):
    settings = get_settings()
    directory = settings.value("screenshot_dir", "") or QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
    fmt = "png" if png_only else settings.value("image_format", "png")
    filters = "JPG (*.jpg);;PNG (*.png)" if fmt == "jpg" else "PNG (*.png);;JPG (*.jpg)"
    if png_only:
        filters = "PNG (*.png)"
    # 带时间戳的默认文件名，连续保存不会互相覆盖。
    name = f"GridStruct-V2_{QDateTime.currentDateTime().toString('yyyy-MM-dd_HH-mm-ss')}.{fmt}"
    path, chosen = QFileDialog.getSaveFileName(parent, "保存截图", str(Path(directory) / name), filters)
    if not path:
        return None
    if not Path(path).suffix:
        path += ".jpg" if chosen.startswith("JPG") else ".png"
    if png_only and Path(path).suffix.lower() != ".png":
        show_message(parent, "请保存为 PNG", "纯色遮盖需要无损保存，请使用 .png 文件名。")
        return None
    if not pixmap.save(path):
        show_message(parent, "保存失败", f"请检查文件夹权限或更换保存位置。\n{path}")
        return None
    # 保存不动剪贴板：用户可能刚复制了别的内容，路径只在明确点“复制路径”时写入。
    show_toast("截图已保存", ("复制路径", lambda: QApplication.clipboard().setText(path)))
    return path
