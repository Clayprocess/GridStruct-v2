# 识别文档独立入口（GridStruct-Doc.exe）：不进托盘，无路径时先在空工作台等待选文件。
# 用法：python document_main.py [图片或 PDF ...]；把文件拖到 EXE 上也会直接打开。
# 与托盘主程序同包、共用 _internal 和 user-data，可以同时运行；所有识别窗口关掉即退出。

import logging
import sys

if __name__ == "__main__":
    if sys.argv[1:] == ["--smoke-check-imports"]:
        from import_smoke import check_imports
        sys.exit(check_imports())

    if sys.argv[1:] == ["--translation-host"]:
        from translation import run_host
        sys.exit(run_host())

    from dpi import initialize_dpi_awareness
    initialize_dpi_awareness()

from PySide6.QtWidgets import QApplication

from settings import VERSION, get_settings, install_crash_logger
from styles import apply_theme
from ui import install_theme_updates, set_taskbar_app_id, show_message
from ui.motion import enable_menu_effects


def main() -> int:
    install_crash_logger(VERSION)
    set_taskbar_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("GridStruct-V2 识别文档")
    install_theme_updates(app)
    try:
        config = get_settings()
    except OSError:
        logging.exception("无法读取配置文件")
        show_message(None, "无法读取配置文件", "请检查配置文件是否损坏，并将程序放在可写入的文件夹（如桌面）后重试。")
        return 1
    apply_theme(app, config.value("theme", "system"))
    enable_menu_effects(app)
    from table import open_document
    if open_document(paths=sys.argv[1:]) is None:
        return 0
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
