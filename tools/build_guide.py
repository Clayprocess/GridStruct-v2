"""生成独立中文使用指南。发布环境只需 Python 标准库，不加载 Qt 或网络资源。"""

import argparse
from html import escape
from pathlib import Path
import re
from runpy import run_path
import sys
from xml.etree import ElementTree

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


def matrix(mark):
    # 直接沿用应用大图标的轮廓；格心所在的行列只决定透视光场里的亮起顺序。
    svg = ElementTree.fromstring(mark)
    scale = 100 / float(svg.attrib['width'])
    cells = [tuple(float(rect.attrib[key]) for key in ('x', 'y', 'width', 'rx'))
             for rect in svg.iterfind('.//{*}rect')]
    centers = sorted({x + side / 2 for x, _, side, _ in cells})
    tiles, rules = [], []
    for i, (left, top, side, radius) in enumerate(cells, 1):
        x, y = (centers.index(pos + side / 2) for pos in (left, top))
        tiles.append(f'<i style="--x:{x};--y:{y};--depth:{x+y}"></i>')
        rules.append(f'.matrix i:nth-child({i}) {{ left: {left*scale}%; top: {top*scale}%; '
                     f'width: {side*scale}%; border-radius: {100*radius/side:g}% }}')
    return ''.join(tiles), '\n'.join(rules)


def stylesheet(geometry):
    # styles 包入口会导入 Qt，单独读取纯数据文件以便在发布机上无依赖构建。
    tokens = run_path(str(ROOT / 'styles/tokens.py'))
    palette = {**tokens['GUIDE_MERCURY'], **{f'mark-{k}': v for k, v in tokens['APP_ICON_MARK'].items()}}
    colors = " ".join(f"--{name}: {value};" for name, value in palette.items())
    return "\n".join((f":root {{ {colors} }}", geometry, icon_styles(ROOT / "assets/icons"),
                      (ASSETS / "style.css").read_text(encoding="utf-8")))


def masthead(version, url, mark, tiles):
    links = ''.join(f'<a href="#{anchor}">{short}</a>' for anchor, short, _ in CHAPTERS)
    return f'''<header>
<a class="brand" href="#top"><span aria-hidden="true">{mark}</span>GridStruct</a>
<button class="menu" aria-expanded="false" aria-controls="chapters" hidden>目录</button>
<nav id="chapters" aria-label="使用指南目录">{links}</nav>
<a href="{PROJECT}">GitHub<i class="icon arrow-up-right"></i></a>
<a href="#download">下载<i class="icon download"></i></a>
</header>
<main>
<section class="hero" aria-label="GridStruct 使用指南">
<div class="intro">
<div class="aperture" aria-hidden="true"><div class="matrix">{tiles}</div></div>
<div class="wordmark"><h1>GridStruct</h1><span class="version">v{version}</span></div>
<p>专为 Windows 办公与财审工作流打造的端侧工具——随手截图、贴图核数、离线识字译表，把复杂的 PDF 与扫描件逐格校平后安全送进 Excel。所有识别与翻译都在本机完成，文档一行不离手。</p>
<div id="download">
<a href="{url}" class="primary" download><i class="icon download"></i>下载 Windows 便携包（v{version}）</a>
<details class="resume"><summary>公司网络下载中断？使用断点续传命令<i class="icon chevron-down"></i></summary>
<div class="command"><code id="resume-cmd">curl.exe -C - -L -O {url}</code>
<button id="copy-resume" type="button" aria-live="polite">复制命令</button></div>
<p>在下载目录打开 PowerShell，粘贴命令并按回车。中断后重跑同一句即可接着下，不会重头下载。</p></details>
</div>
<a class="policy" href="{POLICY}">代码签名、隐私与卸载政策 <i class="icon arrow-up-right"></i></a></div>
<nav class="directory" aria-label="按场景阅读">
<a href="#capture">极速层<span>截图、贴图与划词</span></a>
<a href="#workbench">专业工作台<span>PDF、核验与导出</span></a>
<a href="#start">上手与速查<span>三入口、设置与快捷键</span></a>
</nav></section>'''


def more(title, body):
    return f'<details class="fold more"><summary>{title}</summary><div class="notes">{body}</div></details>'


def feature(name, title, caption, summary, body):
    return f'''<div class="feature">{stage(name)}
<h3>{title}</h3><p>{caption}</p>{more(summary, body)}</div>'''


def capture():
    demo = stage('capture', '随手唤起，即刻就绪',
                 '将便携包完整解压到任意可写目录，双击 GridStruct-V2.exe 即可安静常驻系统托盘——免安装、免管理员权限，单击托盘图标或按下快捷键就能开始。')
    return demo + more('截图完整用法：选区微调、七组标注、长截图与录屏', reference.capture())


def desktop():
    pin = feature('pin', '贴在桌面，拖选即求和',
                  '截图按 <kbd>P</kbd>，或按 <kbd>Alt+2</kbd> 把剪贴板里的图表钉在手边。按住 Shift 拖选金额即可实时汇总，点击求和直接复制；混选百分数时只做计数，绝不误加。',
                  '贴图完整操控与右键菜单', reference.pin())
    words = feature('words', '快捷识字，就地查词与划词翻译',
                    '框选后按 <kbd>O</kbd> 即可离线提取文字，悬停财税术语 350 毫秒浮现释义与量级换算；在其他软件里选中文字，按 <kbd>Alt+T</kbd> 就能离线查词或整句互译。',
                    '快捷识别、本地词典与系统划词边界', reference.recognition())
    return f'''<div class="heading"><h2>核数、查词，不用切出当前窗口。</h2>
<p>日常零碎核对不必打开重型软件——把数字贴在桌面上直接拖选求和，遇到外文科目随手识字查词，注意力始终留在手头的工作里。</p></div>
<div class="pair">{pin}{words}</div>'''


def workbench():
    grid = feature('grid', '对着原图，亲手校准每一根网格线',
                   '按 <kbd>R</kbd> 圈出目标表格，H / V 补线、D 删线；按 Ctrl 加方向键选中内线，即可按 1 像素微调对齐，改动即刻沿已有文字重分格。',
                   '框表、网格微调与合并单元格详解', reference.grid())
    freeze = feature('freeze', '冻结表头，多页报表从容收口',
                     '拖动左上角分界柄锁住首行首列，导出 Excel 后依然保持冻结；金额可先预览再统一清洗，单页偶发失败只需重试那一页，也可以先导出已完成部分。',
                     '编辑清洗、跨页续表与部分导出说明', reference.editing())
    return f'''<div class="heading"><h2>进入工作台，逐格对照原件核平。</h2>
<p>面对几十页对账单或歪斜盖章的扫描表，按 <kbd>T</kbd> 或从托盘打开「识别文档…」。用 <kbd>Ctrl+Tab</kbd> 切换文档与表格，让原图、结果与参考译文并排联动。</p></div>
{stage('workbench')}{more('工作台全指南：原图去章纠偏、六类待核提示、译文与导出', reference.workbench())}
<div class="pair" id="adjust">{grid}{freeze}</div>'''


def excel():
    demo = stage('excel', '送进 Excel，守住每一处数值诚实',
                 '在表格档按 <kbd>Ctrl+S</kbd> 导出工作簿，或按 <kbd>Ctrl+Shift+C</kbd> 复制整表直接粘贴。下面三件事，决定了导出来的表能不能直接进底稿。')
    return f'''{demo}{more('导出边界详解：数值精度、公式防护、CSV 差异与溯源批注', reference.excel())}
<p class="statement">该算的数，导出就能直接求和；<span>该留的痕迹，绝不替原件掩饰。</span></p>'''


def settings():
    memory = feature('memory', '翻译包按需加载，闲置 5 分钟自动释内存',
                     '在「设置 → 离线翻译」一键下载或导入本地中英翻译包，双入口共享本机 127.0.0.1 推理服务，空闲 5 分钟自动释放内存，不常驻拖慢电脑。',
                     '离线翻译包安装、续传与内存管理', reference.offline())
    update = feature('update', '分层增量更新，只下真正变动的几兆',
                     '点击托盘「检查更新」即可预览变化层与体积——只下载有改动的程序、模型或运行时，全程核对 SHA-256，稳妥保留你的个人配置与离线翻译包。',
                     '检查更新、默认更新源与 GitHub 整包说明', reference.update(BASE_URL, PROJECT))
    return f'''<div class="heading"><h2>轻装离线，按需生长。</h2>
<p>主程序开箱自带离线识字、识表与本地词典；可选的大模型翻译包与后续版本更新都只在你主动点击时发生，不打扰日常工作。</p></div>
<div class="pair">{memory}{update}</div>'''


def index(title, summary, body):
    return f'''<div class="index"><div class="aside"><h2>{title}</h2><p>{summary}</p></div>
<div>{body}</div></div>'''


def start():
    return index('三套入口与数据目录', '免安装便携结构、任务栏图标自修复与版本迁移',
                 reference.start() + '<h3>设置速查</h3>' + reference.settings())


def privacy():
    return index('隐私边界与彻底卸载', '零文档上传承诺、代码签名说明与干净移除四步', reference.privacy())


def shortcuts():
    return index('快捷键全景速查', '覆盖全局、截图、贴图、工作台与划词全部常用快捷键；仅「全局」组可在其他软件里直接触发，支持在「设置 → 快捷键」自定义。',
                 reference.shortcuts())


CHAPTERS = (
    ('capture', '极速上手', capture),
    ('desktop', '贴图与划词', desktop),
    ('workbench', '工作台', workbench),
    ('excel', '导出', excel),
    ('settings', '离线与更新', settings),
    ('start', '安装与设置', start),
    ('privacy', '隐私与卸载', privacy),
    ('shortcuts', '快捷键', shortcuts),
)


def render_guide(version, base_url=BASE_URL):
    url = portable_url(version, base_url)
    mark = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
    tiles, geometry = matrix(mark)
    sections = '\n'.join(f'<section id="{anchor}">{render()}</section>' for anchor, _, render in CHAPTERS)
    script = (ASSETS / "guide.js").read_text(encoding="utf-8")
    return f'''<!doctype html>
<html lang="zh-CN" id="top">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>GridStruct-V2 v{escape(version)} 使用指南</title>
<style>{stylesheet(geometry)}</style>
</head>
<body>
{masthead(escape(version), escape(url), mark, tiles)}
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
