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
    header_cta = page.find('.//header//a[@class="header-cta"]')
    assert header_cta is not None and header_cta.get('href') == '#download' and text(header_cta) == '下载'
    links = [a for a in page.iter('a') if 'download' in a.attrib or '.zip' in a.get('href')
             or '/download' in a.get('href')]
    expected = [INSTALLER, DOWNLOAD] * count
    assert [a.get('href') for a in links] == expected
    assert all('download' in link.attrib for link in links)
    for i in range(0, len(links), 2):
        installer, portable = links[i], links[i + 1]
        assert text(installer) == '下载安装包（免管理员）'
        assert text(portable) == '下载便携版（ZIP）'
    box = page.find('.//*[@id="download"]')
    assert list(box.iter('a'))[:2] == links[:2]
    assert '推荐' not in text(box) and '优先选' not in text(box)
    assert box.find('details') is None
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
        assert text(page.find('.//footer//div[@class="footer-bottom"]/span')) == '© 2027 Clay · GridStruct-V2 · 本地离线工具'
        assert '当前提供 Windows 10 / 11' not in html
        cols = [text(h4) for h4 in page.findall('.//footer//div[@class="footer-cols"]//h4')]
        assert cols == ['功能导览', '文档与获取', '项目与作者']
    # 主页首屏品牌锁组（SVG 图标 + 字标）、丝绸光场与矢量长虹层只用于主页首屏，不出现在说明页。
    home_html = (first / 'index.html').read_text(encoding='utf-8')
    guide_html = (first / 'guide.html').read_text(encoding='utf-8')
    assert 'data:image/webp;base64,' in home_html
    assert 'data:image/webp;base64,' not in guide_html
    assert 'class="hero-flutes"' in home_html
    assert 'class="hero-flutes"' not in guide_html
    home_doc = parse(home_html)
    hero_brand = home_doc.find('.//h1[@class="hero-brand"]')
    assert hero_brand is not None and text(hero_brand) == 'GridStruct'
    assert len(hero_brand.findall('.//svg//rect')) == 13
    assert text(home_doc.find('.//p[@class="hero-tagline"]')) == '本地离线的截图、识字与表格提取工具。'
    assert text(home_doc.find('.//div[@class="hero-footnote"]')) == '全本机离线 · 代码签名与隐私政策'
    # guide/ CSS 零手写十六进制色值，全部从 styles/tokens.py 注入。
    for css_file in sorted((ROOT / 'tools/guide').glob('*.css')):
        assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css_file.read_text(encoding='utf-8')), css_file.name


def test_web_stats_route2_without_consent_bar(tmp_path):
    from tools.guide.common import WEB_STATS_NOTE, WEB_STATS_SCRIPT

    settings = dict(version='0.5.4', home_href='/', guide_href='/guide')
    disabled, enabled, local, custom = (tmp_path / name for name in ('disabled', 'enabled', 'local', 'custom'))
    build_site(disabled, web_stats=False, **settings)
    build_site(enabled, **settings)
    build_site(local, version='0.5.4')
    build_site(custom, base_url='https://updates.example.org/stable', **settings)
    for name, expected_dl in (('index.html', 6), ('guide.html', 4)):
        before = (disabled / name).read_text(encoding='utf-8')
        after = (enabled / name).read_text(encoding='utf-8')
        for untracked in (before, (local / name).read_text(encoding='utf-8'),
                          (custom / name).read_text(encoding='utf-8')):
            assert '/_claystats/' not in untracked
            assert 'data-clay-download' not in untracked
            assert 'data-clay-stats-' not in untracked
            assert WEB_STATS_NOTE not in untracked
            assert '尊重 GPC 和 DNT' not in untracked
        assert after.count(WEB_STATS_SCRIPT) == 1
        assert after.count(WEB_STATS_NOTE) == 1
        assert '尊重 GPC 和 DNT' in after
        assert 'data-clay-stats-controls' not in after
        assert 'data-clay-stats-opt-in' not in after
        assert 'data-clay-stats-opt-out' not in after
        assert 'data-clay-stats-status' not in after
        assert '网站访问统计（自愿）' not in after
        doc = parse(after)
        marked = [node for node in doc.iter() if 'data-clay-download' in node.attrib]
        downloads = [link for link in doc.iter('a') if 'download' in link.attrib]
        assert marked == downloads and len(marked) == expected_dl
        assert len([link for link in marked if link.get('href') == INSTALLER]) == expected_dl // 2
        assert len([link for link in marked if link.get('href') == DOWNLOAD]) == expected_dl // 2
    cli_default, cli_disabled = tmp_path / 'cli-default', tmp_path / 'cli-disabled'
    options = ['--version', '0.5.4', '--home-href', '/', '--guide-href', '/guide']
    for target, flag, expected in ((cli_default, [], enabled), (cli_disabled, ['--no-web-stats'], disabled)):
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


ALLOWED_EXTERNAL_ICONS = {
    PROJECT: 'github',
    POLICY: 'lock',
    DOWNLOAD: 'download',
    INSTALLER: 'download',
    'https://clayclay.cc/': 'home',
}


def assert_link_icons_and_origins(doc, cross, is_home):
    css = text(doc.find('head/style'))
    seen = []
    for link in doc.iter('a'):
        href = link.get('href')
        assert href, '链接缺少 href 属性'
        path = href.partition('#')[0]
        if link.get('class') == 'brand':
            assert href == '#top' and not link.text
            assert link[0].get('aria-hidden') == 'true' and link[0].find('svg') is not None
            continue
        if path:
            assert path in ALLOWED_EXTERNAL_ICONS or path == cross, f'发现未授权外链或跨页地址：{href!r}'
        else:
            assert href.startswith('#'), f'非锚点链接路径为空：{href!r}'
        icons = [child for child in link if child.tag == 'i' and (child.get('class') or '').startswith('icon ')]
        if not icons:
            # 顶栏节内导航与页脚功能导览文字链无前置图标，且只能指向本页锚点。
            assert not path and href.startswith('#'), f'无图标链接不得指向外链或跨页：{href!r}'
            continue
        assert len(icons) == 1 and not link.text and text(link)
        icon_node = icons[0]
        assert icon_node.get('aria-hidden') == 'true' and not text(icon_node) and not len(icon_node)
        name = icon_node.get('class').removeprefix('icon ')
        if path in ALLOWED_EXTERNAL_ICONS:
            assert name == ALLOWED_EXTERNAL_ICONS[path], f'外链 {href!r} 图标不匹配：{name!r}'
        elif path == cross:
            assert name in (('description', 'keyboard') if is_home else ('gridstruct',)), f'跨页链接 {href!r} 图标不匹配：{name!r}'
        elif href == '#top':
            assert name in ('arrow-right', 'gridstruct')
        seen.append(name)
        folder = 'app' if name == 'gridstruct' else 'icons'
        svg = (ROOT / f'assets/{folder}/{name}.svg').read_text(encoding='utf-8')
        data = b64encode(svg.encode()).decode()
        assert f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data});' in css
    assert seen.count('github') == 2
    assert seen.count('home') == (1 if is_home else 2)
    assert seen.count('arrow-right') == 1 and '.footer-bottom .arrow-right { rotate: -90deg }' in css
    assert seen.count('download') == (7 if is_home else 5)
    assert seen.count('gridstruct') == (1 if is_home else 2)


def test_link_icons_and_origins(page, site):
    for doc, cross, is_home in [(page, 'https://gridstruct.clayclay.cc/', False),
                                (site[0], './guide.html', True),
                                (site[1], './index.html', False)]:
        assert_link_icons_and_origins(doc, cross, is_home)


def test_unknown_external_link_rejected(tmp_path):
    build_site(tmp_path)
    home_html = (tmp_path / 'index.html').read_text(encoding='utf-8')
    guide_html = (tmp_path / 'guide.html').read_text(encoding='utf-8')
    # 替换为未知外链主机时，白名单门禁必须立即失败，不能静默放行。
    tampered_home = home_html.replace(f'href="{PROJECT}"', 'href="https://unexpected.example.org/"', 1)
    with pytest.raises(AssertionError, match='未授权外链'):
        assert_link_icons_and_origins(parse(tampered_home), './guide.html', True)
    with pytest.raises(AssertionError, match='未授权外链'):
        assert_home_to_guide_links(parse(tampered_home), parse(guide_html), './guide.html')
    tampered_guide = guide_html.replace('href="#start"', 'href="https://unexpected.example.org/"', 1)
    with pytest.raises(AssertionError, match='未授权外链'):
        assert_link_icons_and_origins(parse(tampered_guide), './index.html', False)


def test_version_download_and_help(page):
    from settings.dialog import _VERSION

    assert default_version() == _VERSION
    assert (ROOT / f"docs/releases/v{_VERSION}.md").is_file()
    assert_download(page, count=2)
    assert text(page.find('.//header//a[@href="https://gridstruct.clayclay.cc/"]')) == '返回项目主页'
    assert not any(a.get('href').startswith('./index.html') for a in page.iter('a'))
    # 说明页正文不再外跳项目主页看动图，所有演示直接内嵌在章节中。
    assert not any('gridstruct.clayclay.cc/#' in a.get('href') for a in page.findall('.//article//a'))
    chapters = [section.get('id') for section in page.findall('.//article/section')]
    assert len(chapters) == 8
    assert [a.get('href') for a in page.findall('.//*[@id="chapters"]/a')] == [f'#{key}' for key in chapters]
    tree = ast.parse((ROOT / 'settings/dialog.py').read_text(encoding='utf-8'))
    help_urls = [node.elts[1].value for node in ast.walk(tree) if isinstance(node, ast.Tuple)
                 and len(node.elts) == 2 and isinstance(node.elts[0], ast.Constant) and node.elts[0].value == 'help']
    assert help_urls == ['https://gridstruct.clayclay.cc/guide']
    assert_shell(page, is_home=False)


def assert_shell(page, *, is_home=False):
    assert page.find('body').get('id') == 'top'
    shell = page.find('.//*[@id="page-shell"]')
    assert shell is not None and shell.get('data-theme') == ('dark' if is_home else 'light')
    css = text(page.find('head/style'))
    assert '--m-nav-wide: min(94vw, 1760px)' in css
    assert '@import' not in css
    assert not re.search(r'''(?:^|[\s:])url\((?!["']?data:)''', css)
    assert len(page.findall(".//script")) == 1
    assert not any(key.startswith("on") for node in page.iter() for key in node.attrib)
    script = text(page.find('body/script'))
    assert 'innerHTML' not in script and 'copy-command' not in script and 'download-cmd' not in script
    assert page.find(f'.//a[@href="{POLICY}"]') is not None
    expected_scheme = "dark light" if is_home else "light"
    assert page.find('.//meta[@name="color-scheme"]').get("content") == expected_scheme
    assert "prefers-color-scheme" not in css
    mark = parse((ROOT / 'assets/app/gridstruct.svg').read_text(encoding='utf-8'))
    expected_rects = [cell.attrib for cell in mark.iter('rect')]
    assert [cell.attrib for cell in page.findall('.//header//rect')] == expected_rects
    assert [cell.attrib for cell in page.findall('.//footer//rect')] == expected_rects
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


EXPECTED_STAGES = {
    'capture': ('crop', 'redact', 'roll'), 'pin': ('pin',), 'words': ('ocr', 'selection'),
    'workbench': ('review', 'join', 'scan'), 'grid': ('grid',), 'freeze': ('freeze',),
    'excel': ('negative', 'account', 'notes'), 'memory': ('memory',), 'update': ('update',),
}


def assert_stages(doc, root_xpath='.//main', order=tuple(EXPECTED_STAGES)):
    stages = doc.findall(f'{root_xpath}//div[@class="stage"]')
    assert [stage.get('data-stage') for stage in stages] == list(order)
    for stage, key in zip(stages, order):
        names = EXPECTED_STAGES[key]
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
    workbench = doc.find(f'{root_xpath}//div[@data-stage="workbench"]')
    wb_buttons = [text(b) for b in workbench.findall('.//div[@class="modes"]//button')]
    assert wb_buttons == ['F8 / Ctrl+Enter 逐格核对', '跨页续表与对照译表', '去红蓝章与纠偏']


def test_readable_manual(page):
    assert [node.get('class') for node in page.iter('details')] == ['processes']
    processes = page.find('.//article//details')
    assert 'windowsterminal' in text(processes) and 'gridstruct*' in text(processes)
    assert not processes.findall('.//*[@data-action]')
    # 说明页直接内嵌全部 9 组共享交互舞台，无外跳主页看动图链接。
    assert len(page.findall('.//article//figure[@class="guide-demo"]')) == 9
    assert_stages(page, './/article')
    assert '看动图演示' not in text(page.find('body'))
    assert '查看项目主页动态演示' not in text(page.find('body'))
    assert '显存' not in text(page.find('body')) and 'Alt+3' not in text(page.find('body'))


def test_offline_demos(site):
    page, guide = site
    assert_shell(page, is_home=True)
    assert_download(page, count=3)
    assert not page.findall('.//details')
    assert not page.findall('.//*[@data-scope]') and not page.findall('.//*[@class="sheet keys"]')
    assert 'shortcuts()' not in text(page.find('body/script'))
    assert '显存' not in text(page.find('body')) and 'Alt+3' not in text(page.find('body'))
    assert len(page.findall('.//*[@aria-label="核心工程指标"]/div')) == 4
    finale_text = text(page.find('.//*[@class="act-finale"]'))
    assert "原地升级" in finale_text and "user-data/" in finale_text
    assert "推荐" not in finale_text and "优先选" not in finale_text
    assert page.find('.//canvas[@class="waves"]') is None
    home_order = ('capture', 'pin', 'words', 'grid', 'freeze', 'workbench', 'excel', 'memory', 'update')
    assert_stages(page, './/main', home_order)
    assert_stages(guide, './/article')
    css = text(page.find('head/style'))
    assert all(token in css for token in ('aspect-ratio: 16 / 9', 'stroke-dashoffset', 'prefers-reduced-motion'))
    assert 'feTurbulence' not in css


def assert_home_to_guide_links(home, guide, guide_href):
    ids = {node.get('id') for node in guide.findall('.//*[@id]')}
    fragments = set()
    for anchor in home.iter('a'):
        href = anchor.get('href')
        path, _, fragment = href.partition('#')
        if not path or (path in ALLOWED_EXTERNAL_ICONS and not fragment):
            continue
        assert path == guide_href, f'发现未授权外链或非预期跨页地址：{href!r}'
        if fragment:
            assert fragment in ids
        fragments.add(fragment)
    assert fragments == {'', 'capture', 'desktop', 'workbench', 'excel', 'settings', 'shortcuts'}


def assert_guide_to_home_links(guide, home_href):
    cross = [anchor.get('href') for anchor in guide.iter('a')
             if anchor.get('href').partition('#')[0] == home_href]
    assert cross == [home_href, home_href]
    assert not any(anchor.get('href').startswith(home_href + '#') for anchor in guide.iter('a'))


def test_local_site_links(site):
    home, guide = site
    assert_shell(guide, is_home=False)
    assert_download(guide, count=2)
    assert_home_to_guide_links(home, guide, './guide.html')
    assert_guide_to_home_links(guide, './index.html')
    assert [text(a) for a in home.findall('.//header//nav/a')] == ['极速层', '核心能力', '工作台', '数值诚实', '离线安全', '使用说明']
    assert [text(a) for a in guide.findall('.//header//nav/a')] == ['返回项目主页', '快捷键']
    triggers = guide.findall('.//header//nav//button[@class="nav-trigger"]')
    assert [text(btn) for btn in triggers] == ['入门与截图', '贴图与工作台', '导出与设置']
    assert all(btn.get('aria-expanded') == 'false' for btn in triggers)
    ids = {node.get('id') for node in guide.findall('.//*[@id]')}
    for btn in triggers:
        panel_id = btn.get('aria-controls')
        assert panel_id in ids
        panel = guide.find(f'.//*[@id="{panel_id}"]')
        assert 'inert' in panel.attrib
        panel_links = [a.get('href') for a in panel.findall('.//a')]
        assert len(panel_links) >= 4
        assert all(href.startswith('#') and href[1:] in ids for href in panel_links)


def test_manual_dropdown_navigation_matches_reference(page):
    from tools.guide import reference

    ids = {node.get('id') for node in page.findall('.//article//*[@id]')}
    h3_ids = {node.get('id') for node in page.findall('.//article//h3[@id]')}
    assert set(reference.SUBHEADS) == h3_ids
    groups = page.findall('.//header//div[@class="nav-group"]')
    assert [g.get('data-group') for g in groups] == [gid for gid, _, _ in reference.NAV_GROUPS]
    for group_node, (_, _, columns) in zip(groups, reference.NAV_GROUPS):
        expected_hrefs = []
        for ch_key, _, sub_ids in columns:
            expected_hrefs.append(f'#{ch_key}')
            expected_hrefs.extend(f'#{sub_id}' for sub_id in sub_ids)
        actual_hrefs = [a.get('href') for a in group_node.findall('.//a')]
        assert actual_hrefs == expected_hrefs
        assert all(href[1:] in ids for href in actual_hrefs)
    script = text(page.find('body/script'))
    assert "addEventListener('focusout'" in script
    assert '!group.contains(e.relatedTarget)' in script
    assert 'opened.contains(document.activeElement)' in script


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
    assert_download(home, count=3)
    assert_download(guide, count=2)
    assert_home_to_guide_links(home, guide, '/guide')
    assert_guide_to_home_links(guide, '/')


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
    assert_download(parse(html), count=2)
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
