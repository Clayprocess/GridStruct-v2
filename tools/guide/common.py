"""项目主页和手册共用的页面骨架。构建时嵌入所需资源，不依赖 Qt、网络或当前目录。"""

from base64 import b64encode
from pathlib import Path
import re
from runpy import run_path
from urllib.parse import quote

ASSETS = Path(__file__).resolve().parent
ROOT = ASSETS.parents[1]
# styles 包入口会导入 Qt，单独读取纯数据文件以便在发布机上无依赖构建。
TOKENS = run_path(str(ROOT / 'styles/tokens.py'))
PROJECT = 'https://github.com/Clayprocess/GridStruct-v2'
POLICY = f'{PROJECT}/blob/master/docs/CODE_SIGNING_POLICY.md'
BASE_URL = 'https://downloads.clayclay.cc/stable'
HOME_URL = 'https://gridstruct.clayclay.cc/'
DOWNLOAD_URL = HOME_URL + 'download'
BADGE = 'Windows 10 / 11 · 本地离线识别'
CHAPTER_ICONS = {
    'start': 'mouse-pointer-2', 'capture': 'screenshot', 'desktop': 'pin', 'workbench': 'open-wb',
    'excel': 'table', 'settings': 'settings', 'privacy': 'lock', 'shortcuts': 'keyboard',
}
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}(?:-[a-zA-Z]+(?:\.[0-9]+)*)?")
# 地址还要能直接粘贴进 PowerShell 和 curl（不能有通配、参数、变量或管道）。
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
BASE_RE = re.compile(rf"https://{HOST_LABEL}(?:\.{HOST_LABEL})*(?:/[a-z0-9._~-]+)*", re.ASCII | re.I)


def default_version():
    text = (ROOT / 'settings/dialog.py').read_text(encoding='utf-8')
    match = re.search(r'^_VERSION = "(.+)"', text, re.MULTILINE)
    if not match:
        raise ValueError('无法从 settings/dialog.py 读取 _VERSION')
    return match.group(1)


def portable_url(version, base_url=BASE_URL):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError(f'无效版本号：{version!r}')
    base = base_url.rstrip('/') if isinstance(base_url, str) else ''
    if not BASE_RE.fullmatch(base) or any(part in ('.', '..') for part in base.split('/')):
        raise ValueError(f'无效下载地址前缀：{base_url!r}')
    # 发布流程仍需校验版本和通道参数，页面上的入口始终指向稳定版。
    return DOWNLOAD_URL + '/portable'


def icon(name):
    return f'<i class="icon {name}" aria-hidden="true"></i>'


def page_href(value):
    # 页面间还会拼接章节锚点；只接受站内路径或不含片段的 HTTPS 页面地址。
    if not (re.fullmatch(r'(?!//)[a-zA-Z0-9._~/-]+', value) or BASE_RE.fullmatch(value.removesuffix('/'))):
        raise ValueError(f'无效页面地址：{value!r}')
    return value


def stylesheet(page, body, geometry):
    palette = {**TOKENS['GUIDE_MERCURY'], **{f'mark-{k}': v for k, v in TOKENS['APP_ICON_MARK'].items()}}
    colors = ' '.join(f'--{name}: {value};' for name, value in palette.items())
    rules = [f':root {{ {colors} }}', geometry]
    # 从本页实际使用的图标取并集，手册不携带演示工具条等资源。
    for name in sorted(set(re.findall(r'class="icon ([a-z0-9-]+)"', body))):
        folder = 'app' if name == 'gridstruct' else 'icons'
        svg = (ROOT / 'assets' / folder / f'{name}.svg').read_text(encoding='utf-8')
        data = b64encode(svg.encode()).decode()
        rules.append(f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data}) }}')
    rules.extend((ASSETS / f'{name}.css').read_text(encoding='utf-8') for name in ('common', page))
    return '\n'.join(rules)


# 仅 Pages 站点构建使用，不影响独立 R2 手册或本地离线演示。
WEB_STATS_FOOTER = """<details hidden data-clay-stats-controls>
<summary>网站访问统计（自愿）</summary>
<p>同意后，本站在本浏览器保存随机标识，估算访客数、浏览量和下载按钮点击量（不代表下载完成），并汇总网络出口所在的大致国家或城市。不跨站识别，不保存原始 IP、完整网址或搜索词，不读取 GridStruct 客户端中的截图、文档或其他活动。退出会停止统计并删除本地识别标识，已经汇总的数据不会反算。清除浏览器数据或切换浏览器可能重复计数。拒绝不影响任何功能。</p>
<p><button type="button" data-clay-stats-opt-in>同意统计</button> <button type="button" data-clay-stats-opt-out>关闭统计</button></p>
<span role="status" aria-live="polite" data-clay-stats-status>默认不统计。</span>
</details>"""
WEB_STATS_STYLE = """
footer > [data-clay-stats-controls] { width: var(--nav-width); margin-inline: auto; padding-bottom: 24px; }
[data-clay-stats-controls] > p { margin-top: 8px; max-width: 80ch; }
[data-clay-stats-controls] button { border: 1px solid currentColor; border-radius: 6px; padding: 4px 12px; }
[data-clay-stats-controls] button:disabled { opacity: .5; cursor: default; }
[data-clay-stats-controls] > [data-clay-stats-status] { display: block; margin-top: 8px; }"""
WEB_STATS_SCRIPT = '\n<script defer src="/_claystats/client.js" referrerpolicy="no-referrer"></script>'


class Edition:
    def __init__(self, version, base_url, *, web_stats=False):
        self.download_marker = ' data-clay-download' if web_stats else ''
        self.web_stats = web_stats
        portable_url(default_version() if version is None else version, base_url)
        self.installer = DOWNLOAD_URL + '/installer'
        self.mark = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
        # 标签栏不一定跟随网页配色，沿用 Windows EXE 的深浅通用色。
        self.favicon = quote(self.mark.replace('currentColor', TOKENS['APP_EXE_ICON_COLOR']))

    def buttons(self):
        return (f'<a href="{DOWNLOAD_URL}" class="primary" download{self.download_marker}>{icon("download")}下载便携版（ZIP）</a>\n'
                f'<a href="{self.installer}" class="primary" download{self.download_marker}>{icon("download")}下载安装包（免管理员）</a>')

    def download(self):
        return f'''<div id="download">
<div class="packages">{self.buttons()}</div>
<small>便携版（ZIP）：解压到非 OneDrive 本地目录即可用，办公受限网络与 U 盘兼容性最好。<br>Windows 安装包（免管理员）：一键装入本机目录并建开始菜单，省去手动解压。</small>
<a class="policy" href="{POLICY}">{icon("github")}代码签名、隐私与卸载政策</a></div>'''

    def document(self, page, brand, links, footer_link, main, geometry=''):
        nav = ''.join(f'<a href="{href}">{label}</a>' for href, label in links)
        href, label = footer_link
        body = f'''<header><div>
<a class="brand" href="#top"><span aria-hidden="true">{self.mark}</span>{brand}</a>
<button class="menu" aria-expanded="false" aria-controls="navigation" hidden>目录</button>
<nav id="navigation" aria-label="主导航">{nav}</nav>
<a href="{PROJECT}">{icon("github")}GitHub</a>
<a href="{DOWNLOAD_URL}" download{self.download_marker}>{icon("download")}下载</a>
</div></header>
<main>{main}</main>
<footer><div><span>GridStruct-V2 · Windows</span><a href="{href}">{label}</a>
<a href="https://clayclay.cc/">{icon("home")}Clay Bai</a><a href="{PROJECT}">{icon("github")}GitHub</a>
<a href="#top">{icon("arrow-right")}回到顶部</a></div>{WEB_STATS_FOOTER if self.web_stats else ""}</footer>'''
        script = '\n'.join((ASSETS / f'{name}.js').read_text(encoding='utf-8') for name in ('common', page))
        return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{brand}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{self.favicon}">
<style>{stylesheet(page, body, geometry)}{WEB_STATS_STYLE if self.web_stats else ""}</style>
</head>
<body id="top">
{body}
<script>{script}</script>{WEB_STATS_SCRIPT if self.web_stats else ""}
</body>
</html>
'''
