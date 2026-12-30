"""生成可本地互点的项目主页与使用说明。站点根目录部署时用 --home-href / --guide-href /guide。"""

import argparse
from pathlib import Path
from shutil import copyfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_guide import add_options, render_manual
from tools.guide.common import ASSETS, BASE_URL, ROOT, Edition
from tools.guide.home import render_home


def build_site(output, version=None, base_url=BASE_URL, home_href='./index.html', guide_href='./guide.html'):
    edition = Edition(version, base_url)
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
    build_site(**vars(parser.parse_args(argv)))


if __name__ == '__main__':
    main()
