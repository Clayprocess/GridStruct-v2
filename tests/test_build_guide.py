"""从生成的 DOM 核对固定下载、分场景键位和发布资产；不访问线上服务。"""

import ast
from base64 import b64encode
from html.parser import HTMLParser
import json
import re
import subprocess
import sys
from urllib.parse import unquote
from xml.etree.ElementTree import TreeBuilder, fromstring

import pytest

from tools.build_guide import BASE_URL, ROOT, build_guide, default_version, portable_url
from tools.build_site import build_site

DOWNLOAD = "https://gridstruct.clayclay.cc/download"
INSTALLER = DOWNLOAD + "/installer"
PROJECT = "https://github.com/Clayprocess/GridStruct-v2"
POLICY = f"{PROJECT}/blob/master/docs/CODE_SIGNING_POLICY.md"


class GuideParser(HTMLParser):
    """只处理指南产物用到的 HTML 子集，保留标签层级、属性和可见文字。"""

    def __init__(self):
        super().__init__()
        self.tree = TreeBuilder()

    def handle_starttag(self, tag, attrs):
        self.tree.start(tag, dict(attrs))
        if tag in ("meta", "input", "br", "link"):
            self.tree.end(tag)

    def handle_endtag(self, tag):
        self.tree.end(tag)

    def handle_data(self, data):
        self.tree.data(data)


def parse(html):
    parser = GuideParser()
    parser.feed(html)
    parser.close()
    return parser.tree.close()


def text(node):
    return ''.join(node.itertext()).strip()


def actions(page, scope):
    nodes = page.findall(f'.//*[@data-scope="{scope}"]')
    result = {node.attrib["data-action"]: node for node in nodes}
    assert len(result) == len(nodes), f"{scope} 存在重名动作"
    return result


def bindings(page, scope):
    return {action: tuple(map(text, row)) for action, row in actions(page, scope).items()}


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    output = tmp_path_factory.mktemp("guide") / "guide.html"
    build_guide(output)
    html = output.read_text(encoding="utf-8")
    assert "innerHTML" not in html
    assert all(word in html for word in ("Alt+1", "Alt+2", "Alt+4", "Alt+T", "离线翻译", "增量更新", "识别文档", "卸载"))
    return parse(html)


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    output = tmp_path_factory.mktemp('site')
    build_site(output)
    return tuple(parse((output / name).read_text(encoding='utf-8')) for name in ('index.html', 'guide.html'))


def assert_download(page, count=1):
    links = [a for a in page.iter("a") if "download" in a.attrib or ".zip" in a.get("href")
             or "/download" in a.get("href") or text(a).startswith("下载")]
    assert [a.get("href") for a in links] == [DOWNLOAD, *([DOWNLOAD, INSTALLER] * count)]
    assert all("download" in link.attrib for link in links)
    assert links[0] in page.find("body/header").iter("a") and text(links[0]) == "下载"
    for i in range(1, len(links), 2):
        portable, installer = links[i], links[i + 1]
        assert text(portable) == "下载便携版（ZIP）" and portable.get('class') == 'primary'
        assert text(installer) == "下载安装包（免管理员）" and installer.get('class') == 'primary'
    box = page.find('.//*[@id="download"]')
    assert list(box.iter("a"))[:2] == links[1:3]
    assert all(word in text(box) for word in ("便携版（ZIP）", "免管理员", "OneDrive", "开始菜单"))
    assert "推荐" not in text(box) and "优先选" not in text(box)
    assert box.find("details") is None
    assert page.find('.//*[@id="download-cmd"]') is None
    assert page.find('.//*[@id="copy-command"]') is None


def test_unversioned_site(tmp_path):
    first, second = tmp_path / 'a', tmp_path / 'b'
    build_site(first, '0.5.4')
    build_site(second, '9.9.9-preview.1.2')
    for name in ('index.html', 'guide.html', '_worker.js', '_routes.json', 'favicon.ico'):
        assert (first / name).read_bytes() == (second / name).read_bytes()
    for name, title in [('index.html', 'GridStruct'), ('guide.html', 'GridStruct 使用说明')]:
        html = (first / name).read_text(encoding='utf-8')
        assert not re.search(r'(?<![\d.])v?\d+\.\d+\.\d+(?![\d.])', html)
        assert not any(word in html for word in ('\u5b98\u7f51', 'GridStruct-V2-v', 'innerHTML', '-C -'))
        page = parse(html)
        assert text(page.find('head/title')) == title
        assert text(page.find('.//*[@class="platform"]')) == 'Windows 10 / 11 · 本地离线识别'
        assert text(page.find('.//footer/div/span')) == 'GridStruct-V2 · Windows'


def test_web_stats_are_pages_only_and_preserve_downloads(tmp_path):
    from tools.guide.common import WEB_STATS_FOOTER, WEB_STATS_SCRIPT, WEB_STATS_STYLE

    settings = dict(version='0.5.4', home_href='/', guide_href='/guide')
    original, enabled, local, custom = (tmp_path / name for name in ('original', 'stats', 'local', 'custom'))
    build_site(original, web_stats=False, **settings)
    # 真实站点部署命令默认保留已生效的统计；普通本地预览和其他源不会引入脚本。
    build_site(enabled, **settings)
    build_site(local, version='0.5.4')
    build_site(custom, base_url='https://updates.example.org/stable', **settings)
    for name in ('index.html', 'guide.html'):
        before = (original / name).read_text(encoding='utf-8')
        after = (enabled / name).read_text(encoding='utf-8')
        for untracked in (before, (local / name).read_text(encoding='utf-8'),
                          (custom / name).read_text(encoding='utf-8')):
            assert 'data-clay-stats-' not in untracked and '/_claystats/' not in untracked
            assert 'data-clay-download' not in untracked
        for fragment in (WEB_STATS_FOOTER, WEB_STATS_SCRIPT, WEB_STATS_STYLE):
            assert after.count(fragment) == 1
        page_with_stats = parse(after)
        controls, = [node for node in page_with_stats.iter() if 'data-clay-stats-controls' in node.attrib]
        assert 'hidden' in controls.attrib
        for action in ('opt-in', 'opt-out'):
            button, = [node for node in controls.iter() if f'data-clay-stats-{action}' in node.attrib]
            assert button.tag == 'button' and button.get('type') == 'button'
        status, = [node for node in controls.iter() if 'data-clay-stats-status' in node.attrib]
        assert status.get('aria-live') == 'polite'
        marked = [node for node in page_with_stats.iter() if 'data-clay-download' in node.attrib]
        downloads = [link for link in page_with_stats.iter('a') if 'download' in link.attrib]
        assert marked == downloads and len(marked) == (5 if name == 'index.html' else 3)
        assert len([link for link in marked if link.get('href') == DOWNLOAD + '/installer']) == (
            2 if name == 'index.html' else 1)
        assert all(link.get('class') == 'primary'
                   for link in marked if link.get('href') == DOWNLOAD + '/installer')
        assert all(link.get('href') in (DOWNLOAD, DOWNLOAD + '/installer')
                   for link in marked)
        assert all('download' in node.attrib for node in marked)
        assert after.replace(WEB_STATS_FOOTER, '').replace(WEB_STATS_SCRIPT, '').replace(
            WEB_STATS_STYLE, '').replace(' data-clay-download', '') == before
    for name in ('favicon.ico', '_routes.json', '_worker.js'):
        assert (enabled / name).read_bytes() == (original / name).read_bytes()
    r2_guide = tmp_path / 'r2-guide.html'
    build_guide(r2_guide, version='0.5.4')
    assert all(marker not in r2_guide.read_text(encoding='utf-8')
               for marker in ('/_claystats/', 'data-clay-stats-', 'data-clay-download'))
    options = ['--version', '0.5.4', '--home-href', '/', '--guide-href', '/guide']
    for suffix, flag, expected in [('default', [], enabled), ('rollback', ['--no-web-stats'], original),
                                   ('explicit', ['--web-stats'], enabled)]:
        target = tmp_path / suffix
        subprocess.run([sys.executable, '-I', '-S', ROOT / 'tools/build_site.py', target, *options, *flag],
                       cwd=tmp_path, check=True)
        for name in ('index.html', 'guide.html', 'favicon.ico', '_routes.json', '_worker.js'):
            assert (target / name).read_bytes() == (expected / name).read_bytes()


def test_download_worker(tmp_path):
    build_site(tmp_path)
    routes = json.loads((tmp_path / '_routes.json').read_bytes())
    assert routes == {'version': 1, 'include': ['/download', '/download/*'], 'exclude': []}
    # 让尚未自动识别 ES Module 的 Node 也按 Pages 的加载方式解析 .js。
    (tmp_path / 'package.json').write_text('{"type":"module"}', encoding='utf-8')
    subprocess.run(['node', ROOT / 'tests/check_download_worker.mjs', tmp_path / '_worker.js'], check=True)


def test_link_icons_and_origins(page, site):
    for doc, cross, glyph, count in [(page, 'https://gridstruct.clayclay.cc/', 'gridstruct', 8),
                                     (site[0], './guide.html', 'description', 9),
                                     (site[1], './index.html', 'gridstruct', 8)]:
        expected = {PROJECT: 'github', POLICY: 'github', DOWNLOAD: 'download', INSTALLER: 'download',
                    'https://clayclay.cc/': 'home', cross: glyph}
        css = text(doc.find('head/style'))
        seen = []
        for link in doc.iter('a'):
            path = link.get('href').partition('#')[0]
            if link.get('class') == 'brand':
                assert link.get('href') == '#top' and not link.text
                assert link[0].get('aria-hidden') == 'true' and link[0].find('svg') is not None
                continue
            if path:
                name = expected[path]
            elif link.get('href') == '#top':
                name = 'arrow-right'
            else:
                name = link[0].get('class').removeprefix('icon ')
            seen.append(name)
            assert not link.text and text(link)
            assert link[0].tag == 'i' and link[0].get('aria-hidden') == 'true'
            assert link[0].get('class') == f'icon {name}'
            assert not text(link[0]) and not len(link[0])
            folder = 'app' if name == 'gridstruct' else 'icons'
            svg = (ROOT / f'assets/{folder}/{name}.svg').read_text(encoding='utf-8')
            data = b64encode(svg.encode()).decode()
            assert f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data}) }}' in css
        assert seen.count(glyph) == count and seen.count('github') == 3
        assert seen.count('home') == (1 if glyph == 'description' else 2)
        assert seen.count('arrow-right') == 1 and 'footer .arrow-right { rotate: -90deg }' in css
        assert [text(a) for a in doc.findall('.//footer//a')][1:] == ['Clay Bai', 'GitHub', '回到顶部']


def test_version_download_and_help(page):
    from settings.dialog import _VERSION

    assert default_version() == _VERSION
    assert (ROOT / f"docs/releases/v{_VERSION}.md").is_file()
    assert_download(page)
    assert text(page.find('.//header//a[@href="https://gridstruct.clayclay.cc/"]')) == '返回项目主页'
    assert not any(a.get('href').startswith('./index.html') for a in page.iter('a'))
    assert {a.get('href') for a in page.findall('.//article//a') if '#' in a.get('href')} == {
        f'https://gridstruct.clayclay.cc/#{key}' for key in ('capture', 'desktop', 'workbench', 'excel', 'settings')
    }
    chapters = [section.get('id') for section in page.findall('.//article/section')]
    assert len(chapters) == 8
    assert [a.get('href') for a in page.findall('.//*[@id="chapters"]/a')] == [f'#{key}' for key in chapters]
    tree = ast.parse((ROOT / 'settings/dialog.py').read_text(encoding='utf-8'))
    help_urls = [node.elts[1].value for node in ast.walk(tree) if isinstance(node, ast.Tuple)
                 and len(node.elts) == 2 and isinstance(node.elts[0], ast.Constant) and node.elts[0].value == 'help']
    assert help_urls == ['https://gridstruct.clayclay.cc/guide']
    assert_shell(page)


def assert_shell(page):
    assert page.find('body').get('id') == 'top'
    css = text(page.find('head/style'))
    assert '--nav-width: min(92vw, 1560px)' in css
    assert 'header > div, footer > div { width: var(--nav-width)' in css
    assert '--header-width' not in css and 'backdrop-filter' not in css
    assert '@import' not in css
    assert not re.search(r'''(?:^|[\s:])url\((?!["']?data:)''', css)
    assert len(page.findall(".//script")) == 1
    assert not any(key.startswith("on") for node in page.iter() for key in node.attrib)
    script = text(page.find('body/script'))
    assert 'innerHTML' not in script and 'copy-command' not in script and 'download-cmd' not in script
    assert page.find(f'.//a[@href="{POLICY}"]') is not None
    assert page.find('.//meta[@name="color-scheme"]').get("content") == "light"
    assert "prefers-color-scheme" not in text(page.find("head/style"))
    assert len(page.findall(".//svg//rect")) == 13
    mark = parse((ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8'))
    assert [cell.attrib for cell in page.findall('.//header//rect')] == [cell.attrib for cell in mark.iter('rect')]
    assert not any(page.findall(f".//{tag}[@src]") for tag in ("script", "img", "iframe"))
    assert page.findall('.//link') == page.findall('head/link[@rel="icon"]')
    assert all(link.get('href').startswith('data:image/svg+xml,') for link in page.iter('link'))
    assert all("open" not in node.attrib for node in page.iter("details"))
    ids = [node.attrib['id'] for node in page.iter() if 'id' in node.attrib]
    assert len(ids) == len(set(ids))
    assert all(a.get("href")[1:] in ids for a in page.iter("a") if a.get("href").startswith("#"))


def test_official_favicon(page, site):
    from styles import tokens as T

    source = (ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8').strip()
    cells = fromstring(source).findall('.//{*}rect')
    assert len(cells) == 13
    for document in (page, *site):
        link, = document.findall('head/link[@rel="icon"]')
        assert link.get('type') == 'image/svg+xml'
        media, data = link.get('href').split(',', 1)
        assert media == 'data:image/svg+xml'
        svg = unquote(data)
        icon = fromstring(svg)
        assert icon.find('{*}g').get('fill') == T.APP_EXE_ICON_COLOR
        assert svg == source.replace('currentColor', T.APP_EXE_ICON_COLOR)
        assert [r.attrib for r in icon.findall('.//{*}rect')] == [r.attrib for r in cells]
        assert not icon.findall('.//{*}image') and not re.search(r'href=|url\(|@import', svg)

    # 浏览器标签栏背景独立于网页主题，按非文本图形的 3:1 下限校验。
    def luminance(rgb):
        def linear(c):
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        return sum(w * linear(c / 255) for w, c in zip((0.2126, 0.7152, 0.0722), rgb))

    mark = luminance(bytes.fromhex(T.APP_EXE_ICON_COLOR.removeprefix('#')))
    for background in ((222, 225, 230), (255, 255, 255), (32, 33, 36), (30, 30, 30)):
        low, high = sorted((mark, luminance(background)))
        assert (high + 0.05) / (low + 0.05) >= 3


def test_readable_manual(page):
    assert [node.get('class') for node in page.iter('details')] == ['processes']
    processes = page.find('.//article//details')
    assert 'windowsterminal' in text(processes) and 'gridstruct*' in text(processes)
    assert not processes.findall('.//*[@data-action]')
    assert not page.findall('.//*[@data-stage]')
    assert all(token not in text(page.find('head/style')) for token in ('.cinema', '.matrix', 'feTurbulence', '@keyframes'))
    assert all(token not in text(page.find('body/script')) for token in ('bindStage', 'timeline', 'animate('))
    assert '显存' not in text(page.find('body')) and 'Alt+3' not in text(page.find('body'))


def test_offline_demos(site):
    page, _ = site
    assert_shell(page)
    assert_download(page, count=2)
    assert not page.findall('.//details')
    assert not page.findall('.//*[@data-scope]') and not page.findall('.//*[@class="sheet keys"]')
    assert 'shortcuts()' not in text(page.find('body/script'))
    assert '显存' not in text(page.find('body')) and 'Alt+3' not in text(page.find('body'))
    assert len(page.findall('.//*[@class="facts"]/div')) == 4
    closing_text = text(page.find('.//*[@class="closing"]'))
    assert "原地更新保留个人数据" in closing_text and "user-data/" in closing_text
    assert "推荐" not in closing_text and "优先选" not in closing_text
    assert page.find('.//canvas[@class="waves"]') is None
    tiles = page.findall('.//*[@class="aperture"]/*[@class="matrix"]/i')
    assert [tile.get('style') for tile in tiles] == [
        f'--x:{x};--y:{y};--depth:{x+y}' for y, count in enumerate((4, 4, 3, 2)) for x in range(count)
    ]
    # 最后一组为并排的隐私与更新，两侧各有独立时钟。
    expected = {
        'capture': ('crop', 'redact', 'roll'), 'pin': ('pin',), 'words': ('ocr', 'selection'),
        'workbench': ('scan', 'review', 'join'), 'grid': ('grid',), 'freeze': ('freeze',),
        'excel': ('negative', 'account', 'notes'), 'memory': ('memory',), 'update': ('update',),
    }
    stages = page.findall('.//article//div[@class="stage"]')
    assert [stage.get('data-stage') for stage in stages] == list(expected)
    for stage, names in zip(stages, expected.values()):
        modes = stage.findall('.//div[@class="modes"]//button')
        scenes = stage.findall('.//div[@data-mode]')
        assert tuple(scene.get('data-mode') for scene in scenes) == names
        assert [button.get('aria-controls') for button in modes] == (
            [scene.get('id') for scene in scenes] if len(names) > 1 else []
        )
        for i, button in enumerate(modes):
            assert button.get('aria-pressed') == ('true' if i == 0 else 'false')
        assert [scene for scene in scenes if 'hidden' not in scene.attrib] == scenes[:1]
        assert all(scene.get('aria-label') and 0 < int(scene.get('data-poster')) < 10000 for scene in scenes)
        assert stage.find('.//*[@class="depth"]') is not None
        controls = stage.findall('.//div[@class="playback"]/button')
        assert [button.get('aria-label') for button in controls] == ['暂停', '重播']
        assert controls[0].find('svg[@class="ring"]/circle').get('pathlength') == '100'
    css = text(page.find('head/style'))
    assert all(token in css for token in ('feTurbulence', 'filter: blur(', 'stroke-dashoffset', 'prefers-reduced-motion'))


def assert_cross_links(source, target, href):
    ids = {node.get('id') for node in target.findall('.//*[@id]')}
    fragments = set()
    for anchor in source.iter('a'):
        path, _, fragment = anchor.get('href').partition('#')
        if not path or (path.startswith('https://') and not fragment):
            continue
        assert path == href
        if fragment:
            assert fragment in ids
        fragments.add(fragment)
    assert fragments == {'', 'capture', 'desktop', 'workbench', 'excel', 'settings'}


def test_local_site_links(site):
    home, guide = site
    assert_shell(guide)
    assert_download(guide)
    assert_cross_links(home, guide, './guide.html')
    assert_cross_links(guide, home, './index.html')
    assert [text(a) for a in home.findall('.//header//nav/a')] == ['极速层', '工作台', '数值诚实', '离线与更新', '使用说明']
    assert [text(a) for a in guide.findall('.//header//nav/a')] == [
        '返回项目主页', '上手', '截图', '贴图与划词', '工作台', '导出', '设置与更新', '快捷键',
    ]


def test_isolated_site_cli(tmp_path):
    output = tmp_path / 'site'
    base = 'https://updates.example.org/stable'
    options = ['--version', '1.2.3', '--base-url', base, '--home-href', '/']
    subprocess.run([sys.executable, '-I', '-S', ROOT / 'tools/build_site.py', output, *options, '--guide-href', '/guide'],
                   cwd=tmp_path, check=True)
    single = tmp_path / 'guide.html'
    subprocess.run([sys.executable, '-I', '-S', ROOT / 'tools/build_guide.py', single, *options], cwd=tmp_path, check=True)
    assert (output / 'guide.html').read_bytes() == single.read_bytes()
    assert (output / 'favicon.ico').read_bytes() == (ROOT / 'assets/app/gridstruct.ico').read_bytes()
    assert not (tmp_path / 'favicon.ico').exists()
    home = parse((output / 'index.html').read_text(encoding='utf-8'))
    guide = parse(single.read_text(encoding='utf-8'))
    assert_download(home, count=2)
    assert_download(guide)
    assert_cross_links(home, guide, '/guide')
    assert_cross_links(guide, home, '/')


@pytest.mark.parametrize('href', ['javascript:alert(1)', '//example.org', '/a#b', './bad"href', ''])
def test_invalid_page_link(tmp_path, href):
    with pytest.raises(ValueError, match='无效页面地址'):
        build_site(tmp_path, guide_href=href)
    with pytest.raises(ValueError, match='无效页面地址'):
        build_guide(tmp_path / 'guide.html', home_href=href)


def test_build_guide_cli_with_explicit_version_and_base_url(tmp_path):
    output = tmp_path / "guide.html"
    base = "https://updates.example.org/stable"
    # 正式发布的 R2 作业只安装 Python，不能依赖开发机的 Qt 或当前工作目录。
    subprocess.run([sys.executable, "-I", "-S", ROOT / "tools/build_guide.py", output,
                    "--version", "1.2.3", "--base-url", f"{base}/"], cwd=tmp_path, check=True)
    html = output.read_text(encoding="utf-8")
    assert_download(parse(html))
    assert base not in html and "1.2.3" not in html
    assert "download-cmd" not in html and "curl.exe" not in html


@pytest.mark.parametrize("version", ["1-alpha", "1.2-alpha.1", "1.2.3-preview.1.2", "1.2.3-beta.1", "1.2.3-rc.2"])
def test_prerelease_portable_url(version):
    assert portable_url(version) == portable_url("1.2.3")


@pytest.mark.parametrize("bad_version", ["", "v0.4.0", "0.4.0-rc1", "0.4.0;whoami", "1.2.3.4", "０.５.２", "1\n"])
def test_portable_url_rejects_invalid_version(bad_version):
    with pytest.raises(ValueError, match="无效版本号"):
        portable_url(bad_version)


@pytest.mark.parametrize("bad_url", [
    "http://downloads.clayclay.cc/stable", "https://downloads.clayclay.cc/stable?a=1",
    'https://downloads.clayclay.cc/stable" onclick="x', "https://downloads.clayclay.cc/stable;calc",
    "https://example.org:443/stable", "https://user@example.org", "https://example.org/stable#",
    "https://example.org/?", "https://example.org/$env:PATH", "https://example.org/{a,b}",
    "https://example.org/../secret", "https://example.org/a\nb", "https://example.org/|calc",
    "https://-invalid.example.org", "https://invalid-.example.org", None,
])
def test_portable_url_rejects_invalid_base_url(bad_url):
    with pytest.raises(ValueError, match="无效下载地址前缀"):
        portable_url("0.4.0", bad_url)


def test_scoped_actions(page):
    from tools.guide.shortcuts import SHORTCUTS

    nodes = page.findall('.//*[@data-scope]')
    assert len({(node.get('data-scope'), node.attrib['data-action']) for node in nodes}) == len(nodes) == 145
    assert list(actions(page, 'settings')) == ['general', 'capture', 'save', 'ocr', 'keys', 'translation', 'about']
    assert all(node.tag == 'tr' and text(node.find('td')) for node in actions(page, 'settings').values())
    keys = page.find('.//*[@class="sheet keys"]')
    assert len(keys.findall('.//tr')) == 91
    for scope, (title, rows) in SHORTCUTS.items():
        assert bindings(keys, scope) == {action: (title, key or '未设置', label) for action, key, label in rows}
    assert {key: row[1] for key, row in bindings(keys, 'pin').items()} == {
        'move': '方向键 / Alt+拖动', 'top': 'T', 'lock': 'L', 'rotate': '1 / 2', 'zoom': 'Ctrl++ / Ctrl+= / Ctrl+-',
        'reset': 'Ctrl+0', 'opacity': 'Ctrl+滚轮', 'thumbnail': 'Shift+双击 / Shift+滚轮', 'annotate': 'Space',
        'cells': 'Shift+拖选 / Ctrl+单击', 'all': 'Ctrl+A', 'copy': 'Ctrl+C', 'save': 'Ctrl+S', 'close': 'Esc',
    }
    assert {key: row[1] for key, row in bindings(keys, 'selection').items()} == {
        'copy': 'Ctrl+C', 'close': 'Esc', 'search': 'Ctrl+F', 'cancel': 'Esc',
    }


def test_tray_and_global_defaults(page):
    from tray.hotkey import HOTKEY_DEFAULTS
    from tray.tray import _MENU_GROUPS

    menu = [item for group in _MENU_GROUPS for item in group]
    assert [(key, text(node)) for key, node in actions(page, "tray").items()] == menu
    assert bindings(page, "global") == {
        key: ("全局", value or "未设置", dict(menu)[key]) for key, value in HOTKEY_DEFAULTS.items()
    }
    assert "Alt+3" not in text(page)
    assert len(page.findall('.//*[@class="filters"]/button')) == 6


def test_capture_groups_and_shortcuts(page):
    from annotate.toolbar import ACTIONS, TOOL_GROUPS, UNDO_ACTION, _END_BUTTONS, _SHORTCUTS

    capture = bindings(page, "capture")
    groups = actions(page, "tool-group")
    assert list(groups) == [group for group, _ in TOOL_GROUPS]
    assert list(actions(page, "tool")) == [key for _, items in TOOL_GROUPS for key, _, _ in items]
    for n, (group, items) in enumerate(TOOL_GROUPS, 1):
        assert groups[group].find("th/kbd").text == str(n)
        assert {key: text(node) for key, node in actions(groups[group], "tool").items()} == {
            key: name for key, name, _ in items
        }
        cycle = '、'.join(name for key, name, _ in items if key in _SHORTCUTS)
        assert capture[group] == ("截图与录制", str(n), cycle)
    assert capture["mosaic"][1:] == ("4", "手动马赛克、同类打码")
    assert "智能脱敏" not in text(page.find('.//*[@class="sheet keys"]'))
    assert "不参与数字循环" in text(groups["mosaic"])
    toolbar = [UNDO_ACTION, *ACTIONS, *_END_BUTTONS]
    for key, name, _ in toolbar:
        assert capture[key][1:] == (_SHORTCUTS[key], name)
    other = set(capture) - set(groups) - {key for key, *_ in toolbar}
    assert {key: capture[key][1] for key in other} == {
        'reuse': 'R', 'history': ', / .', 'screen': 'Ctrl+A', 'move': 'WASD / 方向键',
        'shrink': 'Shift+WASD / Shift+方向键', 'expand': 'Alt+WASD / Ctrl+方向键',
        'square': 'Shift+拖动', 'free': 'Alt+拖动', 'color': 'Shift / C', 'redo': 'Ctrl+Y / Ctrl+Shift+Z',
        'all': 'Ctrl+A', 'delete': 'Delete / Backspace', 'next': 'F8', 'typing': 'Ctrl+Enter', 'pause': 'Space',
        'finish': 'Enter / Esc', 'preview': 'Ctrl+C / Ctrl+S / Esc',
    }


def test_workbench_actions(page, qapp):
    from PySide6.QtGui import QShortcut
    from table.dialog import TOOLS
    from table.validation import Kind
    from tools.check_recognition_workbench import close, ready_dialog

    rows = bindings(page, "workbench")
    assert list(actions(page, "finding")) == [kind.name for kind in Kind]
    # 动作锚点用于逐版核对，用户看到的只能是中文提示。
    article = text(page.find('.//article'))
    assert all(kind.name not in article for kind in Kind)
    for key, label, _, binding in TOOLS:
        assert rows[key][1:] == (binding, label.split("（")[0])

    # 用两页合成表打开实际工作台，既核对注册集合，也按按钮对照键位，防止两个动作对调。
    dialog = ready_dialog(qapp, pages=2)
    try:
        def key(shortcut):
            return shortcut.key().toString().replace("Left", "←").replace("Right", "→").replace("Return", "Enter")

        shortcuts = {key(s) for s in dialog.findChildren(QShortcut)}
        for action in ("left", "right", "deskew"):
            button = getattr(dialog.space.image_tools, action)
            assert key(button.findChild(QShortcut)) == rows[action][1]
        buttons = {
            "mode": dialog._mode_bar.button("table"), "previous_page": dialog._previous_page,
            "next_page": dialog._next_page, "regions": dialog._regions_button,
            "merge": dialog._merge, "split": dialog._split, "undo": dialog._undo_button,
            "redo": dialog._redo_button, "confirm": dialog._confirm_button, "next": dialog._next,
            "export": dialog._export, "copy_button": dialog._copy_button,
        }
        buttons.update({name: dialog.space.switches.button(name) for name in dialog.space.panes})
        for action, button in buttons.items():
            assert f"({rows[action][1]})" in button.toolTip()
    finally:
        close(qapp, dialog)
    # M/U、编辑和缩放等由事件分发，不属于 QShortcut 注册表。
    registered = {key for key, *_ in TOOLS} | {
        "open", "source", "result", "reference", "previous_page", "next_page", "mode", "reset", "left", "right",
        "deskew", "undo", "redo", "confirm", "export", "copy_button", "cancel", "next", "regions",
    }
    assert {rows[action][1] for action in registered} == shortcuts
    # 不只核对快捷键集合：交换两个动作或漏掉备用键也必须失败。
    assert {action: row[1] for action, row in rows.items()} == {
        **{key: binding for key, _, _, binding in TOOLS},
        "open": "Ctrl+O", "mode": "Ctrl+Tab", "source": "Ctrl+1", "result": "Ctrl+2", "reference": "Ctrl+3",
        "previous_page": "Alt+←", "next_page": "Alt+→", "left": "Ctrl+Alt+←", "right": "Ctrl+Alt+→",
        "deskew": "Ctrl+Alt+D", "zoom": "Ctrl++ / Ctrl+= / Ctrl+-", "reset": "Ctrl+0", "regions": "R",
        "merge": "M", "split": "U", "line": "Ctrl+方向键", "extend": "Shift+方向键", "tab": "Tab / Shift+Tab",
        "edit": "Enter / Alt+Enter", "copy": "Ctrl+C", "paste": "Ctrl+V", "clear": "Delete / Backspace",
        "fill": "Ctrl+D", "undo": "Ctrl+Z", "redo": "Ctrl+Y", "next": "F8", "confirm": "Ctrl+Enter",
        "copy_button": "Ctrl+Shift+C", "export": "Ctrl+S", "cancel": "Esc",
    }
    chapter = text(page.find('.//*[@id="workbench"]'))
    for wrong in ("Ctrl+\\", "Ctrl+Shift+T", "Ctrl+PageUp", "Ctrl+PageDown", "Ctrl+Shift+Z"):
        assert wrong not in chapter and all(wrong not in text(row) for row in actions(page, "workbench").values())


def test_update_sources_and_distribution(page, monkeypatch):
    from update import EXES, LAYERS, manifest_url

    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    sources = actions(page, "update")
    assert text(sources["default"].find("td")) == manifest_url() == f"{BASE_URL}/manifest.json"
    assert text(sources["cleared"].find("td")) == manifest_url(cleared=True)
    assert tuple(text(row.find("th")) for row in actions(page, "layer").values()) == LAYERS
    assert tuple(text(row.find("th")) for row in actions(page, "entry").values()) == EXES
    updates = text(page.find('.//*[@id="settings"]'))
    assert "GitHub Release 提供安装包、对应的 SHA-256 校验文件和便携整包，不含增量清单或三层 ZIP" in updates
    start = text(page.find('.//*[@id="start"]'))
    assert "%LOCALAPPDATA%\\GridStruct-V2\\" in start and "原地升级保留 user-data/" in start
    assert "避开 OneDrive" in start and "完整解压到可写目录" in start
    assert "保留 user-data/" in text(page.find('.//*[@id="privacy"]'))
    assert "无法从 GitHub 增量更新，也不会自动改下整包" in updates
    assert "translation-pack-v2" in updates
    assert "设置 → 关于 → 更新通道" in updates
    assert "可选稳定版、测试版或自定义" in updates
    assert "任意合法的 https:// 子路径" in updates
    assert re.search(r"≥12 位整数保留为文本.*12–15 位整数仍可.*超过 15 个数字字符", text(page.find('.//*[@id="excel"]')), re.S)
    assert page.find('.//*[@id="privacy"]//a[.="Clay Bai"]').get("href") == "https://clayclay.cc/"
