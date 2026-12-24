"""生成独立中文使用指南。发布环境只需 Python 标准库，不加载 Qt 或网络资源。"""

import argparse
from html import escape
from pathlib import Path
import re
from runpy import run_path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.guide import reference
from tools.guide.stages import icon_styles, stage

ASSETS = ROOT / "tools/guide"
BASE_URL = "https://downloads.clayclay.cc/stable"
PROJECT = "https://github.com/Clayprocess/GridStruct-v2"
POLICY = f"{PROJECT}/blob/master/docs/CODE_SIGNING_POLICY.md"
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}")
# 地址还要能直接粘贴进 PowerShell 和 curl（不能有通配、参数、变量或管道）。
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
BASE_RE = re.compile(rf"https://{HOST_LABEL}(?:\.{HOST_LABEL})*(?:/[a-z0-9._~-]+)*", re.ASCII | re.I)


def default_version():
    text = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    match = re.search(r'^_VERSION = "(.+)"', text, re.MULTILINE)
    if not match:
        raise ValueError("无法从 settings/dialog.py 读取 _VERSION")
    return match.group(1)


def portable_url(version, base_url=BASE_URL):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError(f"无效版本号：{version!r}")
    base = base_url.rstrip("/") if isinstance(base_url, str) else ""
    if not BASE_RE.fullmatch(base) or any(part in (".", "..") for part in base.split("/")):
        raise ValueError(f"无效下载地址前缀：{base_url!r}")
    return f"{base}/GridStruct-V2-v{version}-portable.zip"


def stylesheet():
    # styles 包入口会导入 Qt，单独读取纯数据文件以便在发布机上无依赖构建。
    palette = run_path(str(ROOT / "styles/tokens.py"))["GUIDE_MERCURY"]
    colors = " ".join(f"--{name}: {value};" for name, value in palette.items())
    return "\n".join((f":root {{ {colors} }}", icon_styles(ROOT / "assets/icons"),
                      (ASSETS / "style.css").read_text(encoding="utf-8")))


def masthead(version, url):
    links = ''.join(f'<a href="#{anchor}">{short}</a>' for anchor, short, _ in CHAPTERS)
    # 顶栏标识与首屏光场共用图标的格心和尺寸，按对角线逐级收敛。
    mark, tiles = [], []
    for y, count in enumerate((4, 4, 3, 2)):
        for x in range(count):
            depth = x + y
            size = 52 - 5 * depth
            left, top = (38 + 60 * i - size / 2 for i in (x, y))
            mark.append(f'<rect x="{left}" y="{top}" width="{size}" height="{size}" rx="{size * .3:.1f}"/>')
            tiles.append(f'<i style="--x:{x};--y:{y};--depth:{depth}"></i>')
    return f'''<header>
<a class="brand" href="#top"><svg width="24" height="24" viewBox="0 0 256 256" fill="currentColor" aria-hidden="true">{''.join(mark)}</svg>使用指南</a>
<button class="menu" aria-expanded="false" aria-controls="chapters" hidden>目录</button>
<nav id="chapters" aria-label="使用指南目录">{links}</nav>
<a href="#download">下载<i class="icon download"></i></a>
</header>
<main>
<section class="hero" aria-label="GridStruct 使用指南">
<div class="intro">
<div class="aperture" aria-hidden="true"><div class="matrix">{''.join(tiles)}</div></div>
<div class="wordmark"><h1>GridStruct</h1><span class="version">v{version}</span></div>
<p>在 Windows 上截图、贴图、录屏，离线识别与翻译。<span>从图片和 PDF 提取表格，逐格核对后导出到 Excel。</span></p>
<div id="download">
<a href="{url}" class="primary" download><i class="icon download"></i>下载 Windows 便携包（v{version}）</a>
<details class="resume"><summary>公司网络下载中断？使用断点续传命令<i class="icon chevron-down"></i></summary>
<div class="command"><code id="resume-cmd">curl.exe -C - -L -O {url}</code>
<button id="copy-resume" type="button" aria-live="polite">复制命令</button></div>
<p>在同一目录打开 PowerShell 运行。中断后重跑同一句即可接着下，不会重头下载。</p></details>
</div>
<a class="policy" href="{POLICY}">代码签名、隐私与卸载政策 <i class="icon arrow-up-right"></i></a></div>
<nav class="directory" aria-label="按场景阅读">
<a href="#capture">极速上手<span>截图、贴图与划词</span></a>
<a href="#workbench">专业工作台<span>PDF、核验与导出</span></a>
<a href="#start">操作速查<span>安装、设置与快捷键</span></a>
</nav></section>'''


def more(title, body):
    return f'<details class="fold more"><summary>{title}</summary><div class="notes">{body}</div></details>'


def feature(name, title, caption, summary, body):
    return f'''<div class="feature">{stage(name)}
<h3>{title}</h3><p>{caption}</p>{more(summary, body)}</div>'''


def capture():
    return stage('capture', '30 秒上手', '把便携包完整解压到可写目录，双击 GridStruct-V2.exe。看见托盘图标后，就能随时截屏。') + more(
        '截图操作详解：选区、七组工具、长截图与录制', reference.capture())


def desktop():
    pin = feature('pin', '贴在桌面，拖选求和',
                  '截图按 <kbd>P</kbd>，或用 <kbd>Alt+2</kbd> 贴出剪贴板内容。按住 Shift 拖选金额，点求和即可复制；混入百分数时只计数。',
                  '贴图操作与右键菜单', reference.pin())
    words = feature('words', '识别文字，就地查词',
                    '截图按 <kbd>O</kbd> 识别，指向财税词 350 毫秒就能看释义。在其他应用里选中文字，按 <kbd>Alt+T</kbd> 查词或翻译。',
                    '快捷识别、词典与划词权限', reference.recognition())
    return f'<h2>核数、查词，不用切窗口。</h2><div class="pair">{pin}{words}</div>'


def workbench():
    grid = feature('grid', '用原图重划表格',
                   '在原图上按 <kbd>R</kbd> 框表，按 H、V 加线，D 删线。用 Ctrl 加方向键选中内线，再按方向键，每次挪 1 像素。',
                   '框表、网格与合并单元格', reference.grid())
    freeze = feature('freeze', '冻结表头，先导出已完成页',
                     '拖左上角的分界柄冻结行列，导出到 Excel 后仍然固定。金额可以先预览再统一；某页失败，单独重试即可。',
                     '改格、续表与部分导出', reference.editing())
    return f'''<div class="heading"><h2>在工作台，逐格对照原件。</h2>
<p>截图按 <kbd>T</kbd>，或从托盘选择「识别文档…」。用 <kbd>Ctrl+Tab</kbd> 切到表格，原图、结果和译文并排看。</p></div>
{stage('workbench')}{more('文档与表格：原图处理、六类待核提示、译文与导出', reference.workbench())}
<div class="pair" id="adjust">{grid}{freeze}</div>'''


def excel():
    return stage('excel', '导出到 Excel', '在表格档按 <kbd>Ctrl+S</kbd> 导出工作簿，或按 <kbd>Ctrl+Shift+C</kbd> 复制整表。用这三个例子检查导出结果。') + more(
        '导出规则：数值精度、公式防护、CSV 与溯源批注', reference.excel())


def settings():
    memory = feature('memory', '按需加载，闲时释放',
                     '在「设置 → 离线翻译」下载或导入中英包。两个入口共用本地服务，空闲 5 分钟后自动释放模型内存。',
                     '安装离线翻译包与释放内存', reference.offline())
    update = feature('update', '增量更新，只下载变动的层',
                     '从托盘「检查更新」查看本次下载量。每层都核对大小和 SHA-256，不替换用户数据或离线翻译包。',
                     '检查更新、默认源与 GitHub 备用源', reference.update(BASE_URL, PROJECT))
    return f'<h2>离线翻译与增量更新</h2><div class="pair">{memory}{update}</div>'


def start():
    return f'''<div class="heading statement"><h2>截图、文档和译文，都留在本机。</h2>
<p>识别和翻译不需要上传原件。分享前，请再检查一次遮挡范围、数字和译文。</p></div>
<div class="index"><h2>安装与迁移</h2><div>{reference.start()}</div></div>
<div class="index"><h2>设置速查</h2><div>{reference.settings()}</div></div>'''


CHAPTERS = (
    ('capture', '极速上手', capture),
    ('desktop', '贴图与划词', desktop),
    ('workbench', '工作台', workbench),
    ('excel', '导出', excel),
    ('settings', '离线与更新', settings),
    ('start', '安装与设置', start),
    ('privacy', '隐私与卸载', lambda: f'<div class="index"><h2>隐私与卸载</h2><div>{reference.privacy()}</div></div>'),
    ('shortcuts', '快捷键', lambda: f'<h2>快捷键速查</h2>{reference.shortcuts()}'),
)


def render_guide(version, base_url=BASE_URL):
    url = portable_url(version, base_url)
    sections = '\n'.join(f'<section id="{anchor}">{render()}</section>' for anchor, _, render in CHAPTERS)
    script = (ASSETS / "guide.js").read_text(encoding="utf-8")
    return f'''<!doctype html>
<html lang="zh-CN" id="top">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>GridStruct-V2 v{escape(version)} 使用指南</title>
<style>{stylesheet()}</style>
</head>
<body>
{masthead(escape(version), escape(url))}
<article>{sections}</article>
</main>
<footer><div><span>GridStruct　v{escape(version)}</span><a href="https://clayclay.cc/">Clay Bai</a><a href="{PROJECT}">GitHub</a><a href="#top">回到顶部 ↑</a></div></footer>
<script>{script}</script>
</body>
</html>
'''


def build_guide(output, version=None, base_url=BASE_URL):
    version = default_version() if version is None else version
    output.write_text(render_guide(version, base_url), encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", help="发布版本号，默认读取 settings/dialog.py 的 _VERSION")
    parser.add_argument("--base-url", default=BASE_URL, help="下载地址前缀")
    args = parser.parse_args(argv)
    build_guide(args.output, version=args.version, base_url=args.base_url)


if __name__ == "__main__":
    main()
