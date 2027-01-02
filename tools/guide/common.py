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
BADGE = '本地离线的截图、识字与表格提取工具'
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


def stylesheet(page, body, extra_css=''):
    palette = {f'm-{k}': v for k, v in TOKENS['GUIDE_MERCURY'].items()}
    palette.update({f'mark-{k}': v for k, v in TOKENS['APP_ICON_MARK'].items()})
    colors = ' '.join(f'--{name}: {value};' for name, value in palette.items())
    rules = [f':root {{ {colors} }}']
    # 从本页实际使用的图标取并集，零外链且只内嵌必要图形。
    for name in sorted(set(re.findall(r'class="icon ([a-z0-9-]+)"', body))):
        folder = 'app' if name == 'gridstruct' else 'icons'
        svg = (ROOT / 'assets' / folder / f'{name}.svg').read_text(encoding='utf-8')
        data = b64encode(svg.encode()).decode()
        rules.append(
            f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data}); '
            f'-webkit-mask-image: url(data:image/svg+xml;base64,{data}) }}'
        )
    rules.extend((ASSETS / f'{name}.css').read_text(encoding='utf-8') for name in ('common', 'stages', page))
    if extra_css:
        rules.append(extra_css)
    return '\n'.join(rules)


# 仅正式 Pages 站点构建注入，不影响独立 R2 说明或本地离线预览；路线 2 不渲染页脚手动同意条。
WEB_STATS_SCRIPT = '\n<script defer src="/_claystats/client.js" referrerpolicy="no-referrer"></script>'
WEB_STATS_NOTE = (
    '<p class="footer-stats-note">'
    '本站默认用保存在本浏览器的随机标识，独立统计访问、下载点击和网络出口的大致地区，'
    '不保存原始 IP、不跨站识别、不读取客户端活动，尊重 GPC 和 DNT。</p>'
)


class Edition:
    def __init__(self, version, base_url, *, web_stats=False):
        portable_url(default_version() if version is None else version, base_url)
        self.web_stats = web_stats
        self.download_marker = ' data-clay-download' if web_stats else ''
        self.installer = DOWNLOAD_URL + '/installer'
        self.mark = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
        # 标签栏不一定跟随网页配色，沿用 Windows EXE 的深浅通用色。
        self.favicon = quote(self.mark.replace('currentColor', TOKENS['APP_EXE_ICON_COLOR']))

    def dock_buttons(self, light=False):
        portable_cls = 'dl-btn dl-btn--portable-light' if light else 'dl-btn dl-btn--portable'
        return (
            f'<a href="{self.installer}" class="dl-btn dl-btn--installer" download{self.download_marker}>'
            f'{icon("download")}下载安装包（免管理员）</a>\n'
            f'<a href="{DOWNLOAD_URL}" class="{portable_cls}" download{self.download_marker}>'
            f'{icon("download")}下载便携版（ZIP）</a>'
        )

    def hero_download(self):
        return (
            f'<div id="download">'
            f'<div class="glass-dock" role="group" aria-label="下载 GridStruct">'
            f'{self.dock_buttons(light=False)}</div></div>'
        )

    def manual_download(self):
        return f'''<div id="download" class="manual-download">
<div class="manual-dock" role="group" aria-label="下载 GridStruct">{self.dock_buttons(light=True)}</div>
<small>安装包一键装入本机目录并建开始菜单；便携版（ZIP）解压到非 OneDrive 本地目录即可用，两者均免管理员权限。</small>
<a class="policy" href="{POLICY}">{icon("lock")}代码签名、隐私与卸载政策</a></div>'''

    def footer(self, page, target_href):
        is_home = page == 'home'
        guide_url = target_href if is_home else '#start'
        shortcuts_url = f'{target_href}#shortcuts' if is_home else '#shortcuts'
        home_url = '#top' if is_home else target_href
        cols = (
            ('功能导览', (
                ('#capture', '极速层 · 截图与标注', False),
                ('#desktop', '核心能力 · 贴图与划词' if not is_home else '核心能力 · 贴图与网格', False),
                ('#workbench', '专业工作台', False),
                ('#excel', '数值诚实与导出', False),
                ('#settings', '离线翻译与增量更新', False),
            )),
            ('文档与获取', (
                (guide_url, f'{icon("description")}完整使用说明', False),
                (shortcuts_url, f'{icon("keyboard")}快捷键全景速查', False),
                (POLICY, f'{icon("lock")}代码签名、隐私与卸载政策', False),
                (self.installer, f'{icon("download")}下载安装包（免管理员）', True),
                (DOWNLOAD_URL, f'{icon("download")}下载便携版（ZIP）', True),
            )),
            ('项目与作者', (
                ('https://clayclay.cc/', f'{icon("home")}Clay Bai 个人主页', False),
                (PROJECT, f'{icon("github")}GitHub 开源仓库', False),
                (home_url, f'{icon("gridstruct")}GridStruct 项目主页', False),
            )),
        )
        rendered_cols = []
        for heading, items in cols:
            links = ''.join(
                f'<li><a href="{href}"{f" download{self.download_marker}" if dl else ""}>{label}</a></li>'
                for href, label, dl in items
            )
            rendered_cols.append(f'<div class="footer-col"><h4>{heading}</h4><ul>{links}</ul></div>')
        return f'''<footer class="site-footer">
<div class="container">
<div class="footer-grid">
<div class="footer-brand">
<a class="brand" href="#top"><span aria-hidden="true">{self.mark}</span>GridStruct</a>
<p>面向日常办公与财审工作流的本地离线提数、核验与翻译工具。自有代码采用 MIT 开源许可。</p>
</div>
<div class="footer-cols">{''.join(rendered_cols)}</div>
</div>
<div class="footer-bottom">
<span>© 2027 Clay · GridStruct-V2 · 本地离线工具</span>
<a href="#top">{icon("arrow-right")}回到顶部</a>
</div>{WEB_STATS_NOTE if self.web_stats else ""}
</div>
</footer>'''

    def document(self, page, title, nav_links, target_href, main, theme='dark', extra_css=''):
        nav = nav_links if isinstance(nav_links, str) else ''.join(
            f'<a href="{href}">{label}</a>' for href, label in nav_links
        )
        scheme = 'dark light' if theme == 'dark' else 'light'
        body = f'''<div id="page-shell" class="page-shell" data-theme="{theme}">
<header class="site-header">
<div class="header-inner">
<span class="lineage"><a class="brand" href="#top"><span aria-hidden="true">{self.mark}</span>GridStruct</a></span>
<button class="menu-btn" type="button" aria-expanded="false" aria-controls="main-nav">目录</button>
<nav id="main-nav" class="header-nav" aria-label="主导航">{nav}</nav>
<div class="header-actions">
<a class="header-gh" href="{PROJECT}">{icon("github")}GitHub</a>
<a class="header-cta" href="#download">{icon("download")}下载</a>
</div>
</div>
</header>
<main>{main}</main>
{self.footer(page, target_href)}
</div>'''
        parts = [(ASSETS / f'{name}.js').read_text(encoding='utf-8') for name in ('common', 'stages', page)]
        script = "(function() {\n'use strict';\n" + '\n'.join(parts) + "\n})();"
        return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="{scheme}">
<title>{title}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{self.favicon}">
<style>{stylesheet(page, body, extra_css)}</style>
</head>
<body id="top" data-theme="{theme}">
{body}
<script>{script}</script>{WEB_STATS_SCRIPT if self.web_stats else ""}
</body>
</html>
'''
