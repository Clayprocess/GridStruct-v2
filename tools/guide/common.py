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


class Edition:
    def __init__(self, version, base_url):
        self.portable = portable_url(default_version() if version is None else version, base_url)
        self.mark = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
        # 标签栏不一定跟随网页配色，沿用 Windows EXE 的深浅通用色。
        self.favicon = quote(self.mark.replace('currentColor', TOKENS['APP_EXE_ICON_COLOR']))

    def primary(self):
        return f'<a href="{DOWNLOAD_URL}" class="primary" download>{icon("download")}下载 Windows 安装版（推荐）</a>'

    def download(self):
        return f'''<div id="download">
<div class="packages">{self.primary()}
<a href="{self.portable}" download>{icon("folder-open")}便携免安装版（ZIP）</a></div>
<small>无需管理员权限，一键安装到本机目录，避开 OneDrive 同步。<br>若要放在 U 盘或自选目录，请下载 ZIP。</small>
<details class="cli"><summary>命令行直下最新便携包{icon("chevron-down")}</summary>
<div class="command"><code id="download-cmd">curl.exe -L -o GridStruct-V2-portable.zip {self.portable}</code>
<button id="copy-command" type="button" aria-live="polite">复制命令</button></div>
<p>在下载目录打开 PowerShell，粘贴命令并按回车。重新运行会覆盖同名文件。</p>
<p>若公司网络的安全代理（如 Zscaler）审查 <code>.exe</code>，命令行下载可能一直停在 0 字节，浏览器通常仍可完成。请改用浏览器下载安装包，或联系 IT 放行下载站点；不要在受影响的电脑上反复用 curl 短超时重试。</p></details>
<a class="policy" href="{POLICY}">{icon("github")}代码签名、隐私与卸载政策</a></div>'''

    def document(self, page, brand, links, footer_link, main, geometry=''):
        nav = ''.join(f'<a href="{href}">{label}</a>' for href, label in links)
        href, label = footer_link
        body = f'''<header><div>
<a class="brand" href="#top"><span aria-hidden="true">{self.mark}</span>{brand}</a>
<button class="menu" aria-expanded="false" aria-controls="navigation" hidden>目录</button>
<nav id="navigation" aria-label="主导航">{nav}</nav>
<a href="{PROJECT}">{icon("github")}GitHub</a>
<a href="{DOWNLOAD_URL}" download>{icon("download")}下载</a>
</div></header>
<main>{main}</main>
<footer><div><span>GridStruct-V2 · Windows</span><a href="{href}">{label}</a>
<a href="https://clayclay.cc/">{icon("home")}Clay Bai</a><a href="{PROJECT}">{icon("github")}GitHub</a>
<a href="#top">{icon("arrow-right")}回到顶部</a></div></footer>'''
        script = '\n'.join((ASSETS / f'{name}.js').read_text(encoding='utf-8') for name in ('common', page))
        return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{brand}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{self.favicon}">
<style>{stylesheet(page, body, geometry)}</style>
</head>
<body id="top">
{body}
<script>{script}</script>
</body>
</html>
'''
