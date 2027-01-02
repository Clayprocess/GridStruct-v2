"""构建项目主页与使用说明。正式 Pages 构建命令（不部署）：

python -I -S tools/build_site.py dist/site --home-href / --guide-href /guide
使用默认正式更新源时注入第一方无感统计脚本与下载计数标记（无页脚手动同意条）；回退可加 --no-web-stats。
本地互点构建默认不注入统计脚本，R2 独立说明仍由 build_guide.py 生成。
"""

import argparse
from pathlib import Path
from shutil import copyfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_guide import add_options, render_manual
from tools.guide.common import ASSETS, BASE_URL, ROOT, Edition
from tools.guide.home import render_home


def build_site(output, version=None, base_url=BASE_URL, home_href='./index.html', guide_href='./guide.html', *,
               web_stats=None):
    # 正式站点的既有构建命令默认启用第一方无感统计与下载标记；离线预览和自定义源默认关闭。
    if web_stats is None:
        web_stats = (home_href, guide_href) == ('/', '/guide') and base_url in (BASE_URL, BASE_URL + '/')
    edition = Edition(version, base_url, web_stats=web_stats)
    home = render_home(edition, guide_href)
    manual = render_manual(edition, home_href)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'index.html').write_text(home, encoding='utf-8', newline='\n')
    (output / 'guide.html').write_text(manual, encoding='utf-8', newline='\n')
    copyfile(ASSETS / '_worker.js', output / '_worker.js')
    (output / '_routes.json').write_text(
        '{"version":1,"include":["/download","/download/*"],"exclude":[]}', encoding='utf-8')
    # 仅为会自动探测站点根目录的浏览器兜底，离线手册不引用额外文件。
    copyfile(ROOT / 'assets/app/gridstruct.ico', output / 'favicon.ico')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    add_options(parser, './index.html')
    parser.add_argument('--guide-href', default='./guide.html', help='使用说明地址（默认 %(default)s）')
    parser.add_argument('--web-stats', action=argparse.BooleanOptionalAction, default=None,
                        help='注入第一方无感统计与下载标记（仅正式站点构建默认开启；可用 --no-web-stats 回退）')
    build_site(**vars(parser.parse_args(argv)))


if __name__ == '__main__':
    main()
