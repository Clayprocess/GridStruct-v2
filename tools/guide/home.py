"""项目主页只讲产品与演示，操作细节从对应章节进入手册。"""

from xml.etree import ElementTree

from .common import BADGE, CHAPTER_ICONS, icon, page_href
from .stages import stage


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


def hero(edition, tiles, guide):
    return f'''<section class="hero" aria-label="GridStruct">
<div class="intro">
<div class="aperture" aria-hidden="true"><div class="matrix">{tiles}</div></div>
<h1>GridStruct</h1><span class="platform">{BADGE}</span>
<p>专为 Windows 办公与财审工作流打造的端侧工具——随手截图、贴图核数、离线识字译表，把复杂的 PDF 与扫描件逐格校平后安全送进 Excel。所有识别与翻译都在本机完成，文档一行不离手。</p>
{edition.download()}</div>
<nav class="directory" aria-label="按场景阅读">
<a href="#capture">{icon(CHAPTER_ICONS['capture'])}极速层<span>截图、贴图与划词</span></a>
<a href="#workbench">{icon(CHAPTER_ICONS['workbench'])}专业工作台<span>PDF、核验与导出</span></a>
<a href="{guide}">{icon("description")}完整使用说明<span>快捷键、设置与卸载</span></a>
</nav></section>'''


def feature(name, title, caption):
    return f'<div class="feature">{stage(name)}<h3>{title}</h3><p>{caption}</p></div>'


def capture():
    return stage('capture', '随手唤起，即刻就绪',
                 '在便携目录双击 GridStruct-V2.exe，或从开始菜单打开 GridStruct V2。程序常驻系统托盘，单击托盘图标或按下快捷键就能开始。')


def desktop():
    pin = feature('pin', '贴在桌面，拖选即求和',
                  '截图按 <kbd>P</kbd>，或按 <kbd>Alt+2</kbd> 把剪贴板里的图表钉在手边。按住 Shift 拖选金额即可实时汇总，点击求和直接复制；混选百分数时只做计数，绝不误加。')
    words = feature('words', '快捷识字，就地查词与划词翻译',
                    '框选后按 <kbd>O</kbd> 即可离线提取文字，悬停财税术语 350 毫秒浮现释义与量级换算；在其他软件里选中文字，按 <kbd>Alt+T</kbd> 就能离线查词或整句互译。')
    return f'''<div class="heading"><h2>核数、查词，不用切出当前窗口。</h2>
<p>日常零碎核对不必打开重型软件——把数字贴在桌面上直接拖选求和，遇到外文科目随手识字查词，注意力始终留在手头的工作里。</p></div>
<div class="pair">{pin}{words}</div>'''


def workbench():
    grid = feature('grid', '对着原图，亲手校准每一根网格线',
                   '按 <kbd>R</kbd> 圈出目标表格，H / V 补线、D 删线；按 Ctrl 加方向键选中内线，即可按 1 像素微调对齐，改动即刻沿已有文字重分格。')
    freeze = feature('freeze', '冻结表头，多页报表从容收口',
                     '拖动左上角分界柄锁住首行首列，导出 Excel 后依然保持冻结；金额可先预览再统一清洗，单页偶发失败只需重试那一页，也可以先导出已完成部分。')
    return f'''<div class="heading"><h2>进入工作台，逐格对照原件核平。</h2>
<p>面对几十页对账单或歪斜盖章的扫描表，按 <kbd>T</kbd> 或从托盘打开「识别文档…」。用 <kbd>Ctrl+Tab</kbd> 切换文档与表格，让原图、结果与参考译文并排联动。</p></div>
{stage('workbench')}
<div class="pair" id="adjust">{grid}{freeze}</div>'''


def excel():
    return stage('excel', '送进 Excel，守住每一处数值诚实',
                 '在表格档按 <kbd>Ctrl+S</kbd> 导出工作簿，或按 <kbd>Ctrl+Shift+C</kbd> 复制整表直接粘贴。下面三件事，决定了导出来的表能不能直接进底稿。')


def settings():
    memory = feature('memory', '翻译包按需加载，闲置 5 分钟自动释放内存',
                     '在「设置 → 离线翻译」一键下载或导入本地中英翻译包，双入口共享本机 127.0.0.1 推理服务，空闲 5 分钟自动释放内存，不常驻拖慢电脑。')
    update = feature('update', '分层增量更新，只下有改动的部分',
                     '点击托盘「检查更新」即可预览变化层与体积——只下载有改动的程序、模型或运行时，全程核对 SHA-256，稳妥保留你的个人配置与离线翻译包。')
    return f'''<div class="heading"><h2>轻装离线，按需生长。</h2>
<p>主程序开箱自带离线识字、识表与本地词典；可选的大模型翻译包与后续版本更新都只在你主动点击时发生，不打扰日常工作。</p></div>
<div class="pair">{memory}{update}</div>'''


def closing(edition, guide):
    return f'''<section class="closing"><div>
<h2>轻如 Snipaste，深如 DataSnipper。</h2>
<p>零授权费、零云端。GridStruct 是独立的「入 Excel 前」提数与核验工具。</p>
<div class="facts">
<div><h3>全在本机</h3><p>截图识字、表格识别和翻译在本机完成，装好所需翻译包即可断网使用。</p></div>
<div><h3>两种获取方式，同样免管理员</h3><p>便携版解压即用，安装包自动建开始菜单；原地更新保留个人数据，换目录或改用安装版时一并带上 <code>user-data/</code>。</p></div>
<div><h3>逐格复核，保留原值</h3><p>对照原图改字，导出时保住长账号和负号。原件合计不符，工作簿里仍有批注。</p></div>
<div><h3>自有代码 MIT 开源</h3><p>可以查阅、修改和分发自有代码。第三方模型与运行库按各自许可使用。</p></div>
</div>
<div class="actions"><div class="packages">{edition.buttons()}</div><a href="{guide}">{icon("description")}阅读完整使用说明 →</a></div>
</div></section>'''


def render_home(edition, guide_href):
    guide = page_href(guide_href)
    manual = (guide, icon('description') + '使用说明')
    links = (('capture', '极速层'), ('workbench', '工作台'), ('excel', '数值诚实'), ('settings', '离线与更新'))
    nav = [(f'#{key}', icon(CHAPTER_ICONS[key]) + label) for key, label in links] + [manual]
    tiles, geometry = matrix(edition.mark)
    chapters = (
        ('capture', capture, '查看截图全部操作与快捷键'),
        ('desktop', desktop, '查看贴图与划词完整说明'),
        ('workbench', workbench, '查看工作台完整指南'),
        ('excel', excel, '查看导出精度与公式防护'),
        ('settings', settings, '查看设置与增量更新细节'),
    )
    sections = []
    for key, render, label in chapters:
        more = f'<a class="more" href="{guide}#{key}">{icon("description")}{label} →</a>'
        sections.append(f'<section id="{key}">{render()}{more}</section>')
        if key == 'excel':
            sections.append('<p class="statement">该算的数，导出就能直接求和；<span>该留的痕迹，绝不替原件掩饰。</span></p>')
    main = f'{hero(edition, tiles, guide)}<article>{"".join(sections)}</article>{closing(edition, guide)}'
    return edition.document('home', 'GridStruct', nav, manual, main, geometry)
