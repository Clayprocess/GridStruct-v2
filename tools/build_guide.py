"""生成独立的中文使用说明，发布环境只需 Python 标准库。"""

import argparse
from pathlib import Path


def build_guide(output):
    output.write_text("""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>GridStruct-V2 使用说明</title>
<style>
body { max-width: 40rem; margin: auto; padding: 2rem 1.25rem; font: 1rem/1.75 system-ui, sans-serif }
h1 { font-size: 1.65rem }
h2 { font-size: 1.2rem; margin: 2rem 0 .5rem }
p { margin: .5rem 0 }
kbd { font: inherit; border: thin solid; border-radius: .35rem; padding: .1rem .4rem }
</style>
</head>
<body>
<main>
<h1>GridStruct-V2 使用说明</h1>
<p>将便携包完整解压到可写目录，运行 GridStruct-V2.exe。右键点击系统托盘图标可打开设置。</p>
<h2>默认快捷键</h2>
<p><kbd>Alt+1</kbd> 框选截图，再选择标注、长截图、识别文字或转表格。</p>
<p><kbd>Alt+2</kbd> 将剪贴板里的图片贴在桌面上，方便对照。</p>
<p><kbd>Alt+4</kbd> 选择屏幕区域开始录制。</p>
<p><kbd>Alt+T</kbd> 选中文字后翻译。按键冲突时可在「设置 → 快捷键」中修改。</p>
<h2>识别文档与表格</h2>
<p>从托盘选择「识别文档」，打开图片或 PDF。对照原文校正识别结果，调整表格行列后导出 Excel。
此功能默认没有快捷键，也可以把文件拖到「GridStruct-V2 识别文档.exe」上。</p>
<h2>离线翻译</h2>
<p>在「设置 → 离线翻译」下载并安装翻译包，或从本机导入 ZIP。
安装后，识别与翻译均在本机完成，不上传截图或文档。</p>
<h2>增量更新</h2>
<p>在「设置 → 关于」点击「检查更新」，确认版本和下载大小后下载并重启。
只下载有变化的应用、OCR 模型或运行时，保留个人配置和离线翻译包。</p>
<p>默认使用自有更新源，清空地址或连接失败时使用 GitHub。校验失败时请停止安装并核对来源。</p>
<p>迁移前可从「关于」打开数据目录。退出程序后备份整个 user-data 文件夹。</p>
</main>
</body>
</html>
""", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build_guide(parser.parse_args().output)
