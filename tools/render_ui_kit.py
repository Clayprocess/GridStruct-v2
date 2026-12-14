"""python tools/render_ui_kit.py 生成 Widgets 四件套 100% / 150% 明暗样板。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter
from PySide6.QtWidgets import QApplication, QScrollBar, QWidget

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from styles import apply_theme, tokens as T
from ui import AppButton, AppDropdown, FramelessChrome

OUT = ROOT / ".scratch/ui_kit"
M = T.GEMINI_METRICS


class Sample(QWidget):
    def __init__(self, mode):
        super().__init__()
        self.colors = T.GEMINI[mode]
        self.setGeometry(40, 40, 680, 340)
        x = 36
        for label, kind, icon in (("展开原图", "icon", "sidebar"),
                                  ("导出", "secondary", "export"),
                                  ("复制表格", "primary", "copy")):
            button = AppButton(label, self, kind=kind, icon=icon)
            button.resize(button.sizeHint())
            button.move(x, 82)
            x += button.width() + M["small"]
        self.dropdown = AppDropdown(self)
        self.dropdown.set_items([("自动识别", 0), ("保留段落", 1), ("合并为一行", 2)], current=1)
        self.dropdown.setGeometry(490, 82, 142, M["control"])
        for direction in (Qt.Vertical, Qt.Horizontal):
            bar = QScrollBar(direction, self)
            bar.setRange(0, 100)
            bar.setPageStep(36)
            bar.setValue(32)
            if direction == Qt.Vertical:
                bar.setGeometry(664, 70, T.SCROLL_EXTENT, 236)
            else:
                bar.setGeometry(24, 324, 628, T.SCROLL_EXTENT)
        FramelessChrome(self)

    def paintEvent(self, event):
        g = self.colors
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), QColor(g["canvas"]))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(g["card"]))
            p.drawRoundedRect(24, 66, 628, 64, M["cardRadius"], M["cardRadius"])
            font = self.font()
            font.setPixelSize(M["titleSize"])
            font.setWeight(QFont.DemiBold)
            p.setFont(font)
            p.setPen(QColor(g["text"]))
            p.drawText(28, 0, 300, 56, Qt.AlignVCenter, "识别结果")
            font.setPixelSize(M["buttonSize"])
            font.setWeight(QFont.Medium)
            p.setFont(font)
            p.drawText(410, 66, 70, 64, Qt.AlignVCenter, "文字排版")
            for i, (name, value) in enumerate((("项目", "数量"), ("办公用品", "36"),
                                                ("打印耗材", "12"), ("文件夹", "24"))):
                y = 144 + i * 40
                p.setPen(QColor(g["note" if not i else "text"]))
                p.drawText(40, y, 160, 40, Qt.AlignVCenter, name)
                p.drawText(300, y, 80, 40, Qt.AlignVCenter | Qt.AlignRight, value)
                if i < 3:
                    p.fillRect(40, y + 40, 592, T.HAIRLINE, QColor(g["line"]))


def render():
    app = QApplication([])
    if sys.platform == "win32":
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"))
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        window = Sample(mode)
        window.show()
        app.processEvents()
        window.dropdown.click()
        app.processEvents()
        popup = app.activePopupWidget()
        image = window.grab()
        # Qt.Popup 是独立顶层窗口，离屏平台没有系统合成器。
        with QPainter(image) as painter:
            painter.drawPixmap(window.mapFromGlobal(popup.pos()), popup.grab())
        target = OUT / f"{mode}-{round(image.devicePixelRatio() * 100)}.png"
        assert image.save(str(target))
        print(target)
        popup.hide()
        window.close()


if __name__ == "__main__":
    if "--render" in sys.argv:
        render()
    else:
        OUT.mkdir(exist_ok=True, parents=True)
        with TemporaryDirectory() as folder:
            screen = dict(name="sample", x=0, y=0, width=1920, height=1080,
                          logicalDpi=96, logicalBaseDpi=96, dpr=1)
            (Path(folder) / "screen.json").write_text(json.dumps({"screens": [screen]}))
            for scale in ("1", "1.5"):
                env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screen.json",
                           QT_SCALE_FACTOR=scale)
                subprocess.run([sys.executable, str(Path(__file__).resolve()), "--render"],
                               cwd=folder, env=env, check=True)
