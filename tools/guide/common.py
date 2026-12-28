"""官网和手册共用的页面骨架。构建时嵌入所需资源，不依赖 Qt、网络或当前目录。"""

from base64 import b64encode
from html import escape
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
VERSION_RE = re.compile(r"(?:[0-9]+(?:\.[0-9]+){0,2}|[0-9]+\.[0-9]+\.[0-9]+-(?:beta|rc)\.[0-9]+)")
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
    return f'{base}/GridStruct-V2-v{version}-portable.zip'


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
        svg = (ROOT / 'assets/icons' / f'{name}.svg').read_text(encoding='utf-8')
        data = b64encode(svg.encode()).decode()
        rules.append(f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data}) }}')
    rules.extend((ASSETS / f'{name}.css').read_text(encoding='utf-8') for name in ('common', page))
    return '\n'.join(rules)


class Edition:
    def __init__(self, version, base_url):
        self.version = default_version() if version is None else version
        self.url = escape(portable_url(self.version, base_url))
        self.mark = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
        # 标签栏不一定跟随网页配色，沿用 Windows EXE 的深浅通用色。
        self.favicon = quote(self.mark.replace('currentColor', TOKENS['APP_EXE_ICON_COLOR']))

    def primary(self):
        return (f'<a href="{self.url}" class="primary" download><i class="icon download"></i>'
                f'下载 Windows 便携包（v{self.version}）</a>')

    def download(self):
        return f'''<div id="download">{self.primary()}
<details class="resume"><summary>公司网络下载中断？使用断点续传命令<i class="icon chevron-down"></i></summary>
<div class="command"><code id="resume-cmd">curl.exe -C - -L -O {self.url}</code>
<button id="copy-resume" type="button" aria-live="polite">复制命令</button></div>
<p>在下载目录打开 PowerShell，粘贴命令并按回车。中断后重跑同一句即可接着下，不会重头下载。</p></details>
</div>
<a class="policy" href="{POLICY}">代码签名、隐私与卸载政策 <i class="icon arrow-up-right"></i></a>'''

    def document(self, page, brand, links, footer_link, main, geometry=''):
        nav = ''.join(f'<a href="{href}">{label}</a>' for href, label in links)
        href, label = footer_link
        body = f'''<header><div>
<a class="brand" href="#top"><span aria-hidden="true">{self.mark}</span>{brand}</a>
<button class="menu" aria-expanded="false" aria-controls="navigation" hidden>目录</button>
<nav id="navigation" aria-label="主导航">{nav}</nav>
<a href="{PROJECT}">GitHub<i class="icon arrow-up-right"></i></a>
<a href="#download">下载<i class="icon download"></i></a>
</div></header>
<main>{main}</main>
<footer><div><span>GridStruct　v{self.version}</span><a href="{href}">{label}</a>
<a href="https://clayclay.cc/">Clay Bai</a><a href="{PROJECT}">GitHub</a><a href="#top">回到顶部 ↑</a></div></footer>'''
        script = '\n'.join((ASSETS / f'{name}.js').read_text(encoding='utf-8') for name in ('common', page))
        return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{brand} · v{self.version}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{self.favicon}">
<style>{stylesheet(page, body, geometry)}</style>
</head>
<body id="top">
{body}
<script>{script}</script>
</body>
</html>
'''
