"""独立生成 GridStruct 使用说明，默认回链项目主页，供安装版和便携版共用。"""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.guide import reference
from tools.guide.common import BADGE, BASE_URL, CHAPTER_ICONS, HOME_URL, PROJECT, Edition, icon, page_href
from tools.guide.common import default_version as default_version, portable_url as portable_url


def render_manual_nav(home):
    items = [f'<a href="{home}">{icon("gridstruct")}返回项目主页</a>']
    for group_id, group_label, columns in reference.NAV_GROUPS:
        chapter_keys = ' '.join(ch for ch, _, _ in columns)
        cols_html = []
        for ch_key, ch_title, sub_ids in columns:
            sub_links = ''.join(
                f'<li><a href="#{sub_id}">{reference.SUBHEADS[sub_id][1]}</a></li>'
                for sub_id in sub_ids
            )
            cols_html.append(
                f'<div class="nav-col">'
                f'<a class="nav-chapter" href="#{ch_key}">{icon(CHAPTER_ICONS[ch_key])}{ch_title}</a>'
                f'<ul class="nav-sublist">{sub_links}</ul></div>'
            )
        col_cls = ' nav-panel--wide' if len(columns) >= 3 else ''
        items.append(
            f'<div class="nav-group" data-group="{group_id}" data-chapters="{chapter_keys}">'
            f'<button type="button" class="nav-trigger" aria-expanded="false" '
            f'aria-controls="nav-panel-{group_id}">{group_label}{icon("chevron-down")}</button>'
            f'<div id="nav-panel-{group_id}" class="nav-panel{col_cls}" role="region" '
            f'aria-label="{group_label}目录" inert>{"".join(cols_html)}</div></div>'
        )
    items.append('<a href="#shortcuts">快捷键</a>')
    return ''.join(items)


def render_manual(edition, home_href):
    home = page_href(home_href)
    chapters = (
        ('start', '上手', '安装与三套入口', reference.start()),
        ('capture', '截图', '截图、标注与录屏', reference.capture()),
        ('desktop', '贴图与划词', '贴图、识字与划词', reference.pin() + reference.recognition()),
        ('workbench', '工作台', '工作台与表格复核', reference.workbench() + reference.grid() + reference.editing()),
        ('excel', '导出', '导出到 Excel', reference.excel()),
        ('settings', '设置与更新', '设置、离线翻译与更新',
         reference.settings() + reference.offline() + reference.update(BASE_URL, PROJECT)),
        ('privacy', '隐私与卸载', '隐私与卸载', reference.privacy()),
        ('shortcuts', '快捷键', '快捷键全景速查', reference.shortcuts()),
    )
    nav = render_manual_nav(home)
    toc = ''.join(f'<a href="#{key}">{icon(CHAPTER_ICONS[key])}{title}</a>' for key, _, title, _ in chapters)
    sections = [
        f'<section id="{key}"><div class="heading"><h2>{title}</h2></div>\n{content}</section>'
        for key, _, title, content in chapters
    ]
    main = f'''<div class="container">
<div class="intro">
<div class="intro-copy">
<span class="platform">{BADGE}</span>
<h1>GridStruct 使用说明</h1>
<p>从第一张截图到核对整份报表，按手头的任务查找操作，各章节已直接内嵌可交互演示。按 <kbd>Ctrl+F</kbd> 搜全文，或直接查<a href="#shortcuts">{icon('keyboard')}快捷键全景速查</a>。</p>
</div>
{edition.manual_download()}
</div>
<div class="manual">
<nav id="chapters" aria-label="使用说明目录">{toc}</nav>
<article>{''.join(sections)}</article>
</div>
</div>'''
    return edition.document('guide', 'GridStruct 使用说明', nav, home, main, theme='light')


def render_guide(version, base_url=BASE_URL, home_href=HOME_URL):
    return render_manual(Edition(version, base_url), home_href)


def build_guide(output, version=None, base_url=BASE_URL, home_href=HOME_URL):
    output.write_text(render_guide(version, base_url, home_href), encoding='utf-8', newline='\n')


def add_options(parser, home_href):
    parser.add_argument('--version', help='校验发布版本号，默认读取 settings/dialog.py 的 _VERSION，页面不显示版本')
    parser.add_argument('--base-url', default=BASE_URL, help='校验发布源地址，页面下载入口固定指向稳定版')
    parser.add_argument('--home-href', default=home_href, help='项目主页地址（默认 %(default)s）')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    add_options(parser, HOME_URL)
    args = parser.parse_args(argv)
    build_guide(args.output, args.version, args.base_url, args.home_href)


if __name__ == '__main__':
    main()
